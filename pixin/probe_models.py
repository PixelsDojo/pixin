#!/usr/bin/env python3
"""Pixin model probe: a Python port of the pixelsdojo site's llmProbe/llmProviders.

For every provider whose key variable is set:
  1. ask the provider which models it has (/models),
  2. keep plausible chat models (same filters as the site),
  3. give each a small canary job made of INVENTED names and numbers (so no model can answer from
     memory) and check the answer with code,
  4. test tool calling on the best ones (Pixin uses tools),
  5. rank, and pick one primary model plus a fallback list.
No model name is typed anywhere: the names are whatever the providers offer today.

Privacy: a key only ever goes into a request header. Errors are reduced to a short class
("timeout", "http-429" ...) plus a sanitised provider message; the output file never holds a key.
Standard library only (runs on the agent's own Python).
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("PIXIN_DATA_DIR", "/opt/data/pixin")
REPROBE_SECONDS = 6 * 3600
TIER_SIZE = 6
HARD_CHECKS = 6
MIN_HARD_SCORE = 5


def env_int(name, default, minimum=1):
    try:
        n = int(os.environ.get(name, ""))
        return n if n >= minimum else default
    except ValueError:
        return default


def timeout_s():
    return env_int("PIXIN_PROBE_TIMEOUT_MS", 15000, 100) / 1000.0


# ---------------------------------------------------------------------------
# Errors and key hygiene
# ---------------------------------------------------------------------------

class CallError(Exception):
    def __init__(self, cls, detail=None):
        Exception.__init__(self, cls)
        self.cls = cls
        self.detail = detail


def sanitize_detail(text, key=None):
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if key and len(key) >= 4:
        t = t.replace(key, "***")
    t = re.sub(r"\b(?:sk|gsk|nvapi|AIza|or|pk|rk)[-_][A-Za-z0-9_-]{8,}", "***", t)
    t = re.sub(r"[A-Za-z0-9_-]{28,}", "***", t)
    t = re.sub(r"([?&](?:key|api_key|apikey|token|access_token)=)[^&\s\"']*", r"\1***", t, flags=re.I)
    return t if len(t) <= 220 else t[:217] + "..."


def status_class(status):
    if status == 429:
        return "http-429"
    if status in (401, 403):
        return "http-auth"
    if status >= 500:
        return "http-5xx"
    return "http-4xx"


def provider_key(p):
    for var in (p.get("keyEnv"), p.get("altKeyEnv")):
        if var:
            v = (os.environ.get(var) or "").strip()
            if v:
                return v
    return None


def host_of(p):
    m = re.match(r"https?://([^/]+)", p.get("baseUrl", ""))
    return m.group(1) if m else "?"


def auth_headers(p, key):
    if p["kind"] == "gemini":
        return {"x-goog-api-key": key, "Content-Type": "application/json"}
    return {"Authorization": "Bearer " + key, "Content-Type": "application/json"}


def http_json(url, headers, body, key):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s()) as resp:
            raw = resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as err:
        detail = None
        if 400 <= err.code < 500:
            try:
                j = json.loads(err.read(8192).decode("utf-8", "replace"))
                e = j.get("error") if isinstance(j, dict) else None
                msg = e if isinstance(e, str) else (e.get("message") if isinstance(e, dict) else None)
                msg = msg or (j.get("message") if isinstance(j, dict) else None)
                detail = sanitize_detail(msg, key) if isinstance(msg, str) else None
            except Exception:
                detail = None
        raise CallError(status_class(err.code), detail or None)
    except TimeoutError:
        raise CallError("timeout")
    except urllib.error.URLError as err:
        raise CallError("timeout" if "timed out" in str(err.reason) else "network")
    except OSError:
        raise CallError("network")
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise CallError("bad-json")


# ---------------------------------------------------------------------------
# Model list and candidate filters (same rules as llmProviders.ts)
# ---------------------------------------------------------------------------

def num(v):
    try:
        n = float(v)
        return n if n == n and n not in (float("inf"), float("-inf")) else None
    except (TypeError, ValueError):
        return None


def list_models(p, key):
    base = p["baseUrl"].rstrip("/")
    url = base + ("/models?pageSize=200" if p["kind"] == "gemini" else "/models")
    body = http_json(url, auth_headers(p, key), None, key)
    out = []
    if p["kind"] == "gemini":
        for m in body.get("models", []) if isinstance(body, dict) else []:
            name = m.get("name") if isinstance(m, dict) else ""
            methods = m.get("supportedGenerationMethods") or []
            if not name or "generateContent" not in methods:
                continue
            out.append({"id": re.sub(r"^models/", "", name), "contextLen": num(m.get("inputTokenLimit"))})
        return out
    for m in body.get("data", []) if isinstance(body, dict) else []:
        mid = m.get("id") if isinstance(m, dict) else ""
        if not isinstance(mid, str) or not mid:
            continue
        priced = free_ok = False
        pricing = m.get("pricing")
        if isinstance(pricing, dict):
            pp, pc = num(pricing.get("prompt")), num(pricing.get("completion"))
            if pp is not None and pc is not None:
                priced, free_ok = True, (pp == 0 and pc == 0)
        text_only = None
        arch = m.get("architecture")
        if isinstance(arch, dict) and isinstance(arch.get("output_modalities"), list):
            outm = arch["output_modalities"]
            inm = arch.get("input_modalities") if isinstance(arch.get("input_modalities"), list) else None
            text_only = len(outm) > 0 and all(x == "text" for x in outm) and (inm is None or "text" in inm)
        ctx = num(m.get("context_length"))
        if ctx is None:
            ctx = num(m.get("context_window"))
        if ctx is None:
            ctx = num(m.get("max_model_len"))
        out.append({"id": mid, "created": num(m.get("created")), "priced": priced, "freeOk": free_ok,
                    "textOnly": text_only, "contextLen": ctx})
    return out


NOT_CHAT_RE = re.compile("|".join([
    "embed", "rerank", "retriev", "bge-", "e5-", "gliner", "siglip", "clip",
    "whisper", "tts", "speech", "audio", "voice", "orpheus", "bark", "kokoro", "playai", "xtts", "parakeet",
    "canary-", r"\briva", r"\basr\b", "transcri", "lyria", "music",
    "imagen", "image", "diffusion", "flux", "sdxl", "dall", "video", "veo", "maxine", "cosmos",
    "vision", "fuyu", "llava", "paligemma", "pixtral", "kosmos", "florence", "ocr", r"-vl\b", r"\bvl-", "multimodal",
    "starcoder", "coder", "codestral", "codegen", r"code-?(?:llama|gemma)", r"-code\b", r"\bcode-",
    "guard", "shield", "safety", "moderation", "classif", "reward", "aqa",
    "translate", "nllb", "opus-mt",
    "robotics", "computer-use", "-live", "^live", "protein", "molecul", "genmol", "diffdock", "boltz", "alphafold", "evo2",
]), re.I)


def size_billions(mid):
    best = 0.0
    for m in re.finditer(r"(?:(\d+)x)?(\d+(?:\.\d+)?)b(?![a-z])", mid.lower()):
        v = (int(m.group(1)) if m.group(1) else 1) * float(m.group(2))
        best = max(best, v)
    return best


def id_version(mid):
    m = re.search(r"(?:^|[-_/v])(\d{1,2}(?:\.\d{1,2})?)(?![\d.]*[bmk](?![a-z]))(?=$|[-_/.:a-z])", mid.lower())
    return float(m.group(1)) if m else 0.0


MONTH_S = 30 * 24 * 3600


def rank_candidates(models, free_only):
    def key(item):
        i, m = item
        created = m.get("created") or 0
        month = int(created // MONTH_S) if created else 0
        ver = 0.0 if created else id_version(m["id"])
        size = size_billions(m["id"])
        ctx = m.get("contextLen") or 0
        if free_only:
            return (-created, -ver, -size, i)
        return (-month, -ver, -size, -ctx, -created, i)
    return [m for _, m in sorted(enumerate(models), key=key)]


def compile_all(patterns):
    out = []
    for s in patterns or []:
        try:
            out.append(re.compile(s, re.I))
        except re.error:
            pass
    return out


def pick_candidates(p, models, max_default):
    inc, exc = compile_all(p.get("include")), compile_all(p.get("exclude"))
    lst = [m for m in models if not NOT_CHAT_RE.search(m["id"])]
    lst = [m for m in lst if m.get("textOnly") is not False]
    lst = [m for m in lst if m.get("contextLen") is None or m["contextLen"] >= 4000]
    if p.get("freeOnly"):
        lst = [m for m in lst if m["id"].endswith(":free") and (not m.get("priced") or m.get("freeOk"))]
    if inc:
        lst = [m for m in lst if any(r.search(m["id"]) for r in inc)]
    if exc:
        lst = [m for m in lst if not any(r.search(m["id"]) for r in exc)]
    return rank_candidates(lst, bool(p.get("freeOnly")))[: int(p.get("maxCandidates") or max_default)]


# ---------------------------------------------------------------------------
# One chat call
# ---------------------------------------------------------------------------

def strip_thinking(s):
    s = re.sub(r"<think>[\s\S]*?</think>", "", s, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def chat(p, key, model, prompt, max_tokens, tools=None):
    """Returns text, or for a tools request a dict {"text":..., "tool_calls":[names]}."""
    base = p["baseUrl"].rstrip("/")
    if p["kind"] == "gemini":
        url = base + "/models/" + urllib.request.quote(model, safe="") + ":generateContent"
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max(max_tokens, 1024), "temperature": 0}}
        data = http_json(url, auth_headers(p, key), body, key)
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []) if isinstance(data, dict) else []
        text = strip_thinking("".join(x.get("text", "") for x in parts if isinstance(x, dict)))
        if not text:
            raise CallError("empty")
        return text

    def send(token_param):
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0,
                token_param: max_tokens}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        return http_json(base + "/chat/completions", auth_headers(p, key), body, key)

    try:
        data = send("max_tokens")
    except CallError as err:
        # some newer models only accept max_completion_tokens: retry once
        if err.cls == "http-4xx" and err.detail and re.search(r"max_completion_tokens|max_tokens", err.detail):
            data = send("max_completion_tokens")
        else:
            raise
    msg = ((data.get("choices") or [{}])[0].get("message") or {}) if isinstance(data, dict) else {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
    text = strip_thinking(content) if isinstance(content, str) else ""
    if tools:
        calls = [((c.get("function") or {}).get("name")) for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
        return {"text": text, "tool_calls": [c for c in calls if c]}
    if not text:
        raise CallError("empty")
    return text


# ---------------------------------------------------------------------------
# Canary jobs (all names and numbers are invented)
# ---------------------------------------------------------------------------

EASY_PROMPT = (
    "You are a helper for a video game. Rephrase the facts below as one or two short sentences in plain text. "
    "Use only these facts. No lists and no markdown.\n"
    "Facts: Zorblax Pot is crafted at the Fizzwick Table. It needs 3 Quibble Stones and 2 Mazz Nuts. It requires level 7."
)
HARD_PROMPT = (
    "You are a helper for a video game. Answer the question using only the facts. "
    "Reply in at most three short sentences of plain text (no lists, no markdown) and do not use any number that is not in the facts.\n"
    "Facts: The Wibble Axe costs 120 coins, has 40 durability and needs level 5. "
    "The Grommet Axe costs 300 coins, has 90 durability and needs level 12. New players are between level 3 and level 6.\n"
    "Question: Which axe should a new player buy first, and why?"
)
TOOL_PROMPT = "Save a note that says: Quibble Stones are blue. You must use the save_note tool."
TOOLS = [{"type": "function", "function": {
    "name": "save_note", "description": "Save a short note.",
    "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}]

FACT_EASY = {"3", "2", "7"}
FACT_HARD = {"120", "40", "5", "300", "90", "12", "3", "6"}


def numbers_in(s):
    return re.findall(r"\d+", s)


def has_markdown(s):
    return bool(re.search(r"[*#`]|^\s*[-•]\s", s, re.M))


def sentence_count(s):
    return len([x for x in re.split(r"(?<=[.!?])\s+", s) if x.strip()])


def score_easy(reply):
    low = reply.lower()
    if "zorblax pot" not in low or "fizzwick table" not in low:
        return False
    if "quibble" not in low or "mazz" not in low:
        return False
    nums = numbers_in(reply)
    if any(n not in nums for n in FACT_EASY) or any(n not in FACT_EASY for n in nums):
        return False
    return not has_markdown(reply) and len(reply) <= 400


def score_hard(reply):
    low = reply.lower()
    nums = numbers_in(reply)
    no_invented = all(n in FACT_HARD for n in nums)
    score = 0
    score += "wibble" in low
    score += any(n in ("5", "120") for n in nums)
    score += "grommet" in low
    score += no_invented
    score += sentence_count(reply) <= 3 and len(reply) <= 500
    score += not has_markdown(reply)
    return score if no_invented else min(score, MIN_HARD_SCORE - 1)


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------

def empty_result(provider, model):
    return {"provider": provider, "model": model, "easyOk": False, "easyMs": 0, "hardTested": False,
            "hardScore": 0, "hardOk": False, "hardFull": False, "hardMs": 0, "toolTested": False,
            "toolOk": False, "fast": False, "strong": False}


def timed(fn):
    t0 = time.time()
    try:
        return fn(), int((time.time() - t0) * 1000), None
    except CallError as err:
        return None, int((time.time() - t0) * 1000), err


def probe_provider(p, previous):
    key = provider_key(p)
    status = {"name": p["name"], "host": host_of(p), "configured": bool(key), "listed": 0, "tested": 0,
              "calls": 0, "results": []}
    if not key:
        return status
    prev_by_model = {r["model"]: r for r in (previous or {}).get("results", [])}
    try:
        models = list_models(p, key)
    except CallError as err:
        status["error"] = "model list: " + err.cls
        if err.detail:
            status["detail"] = err.detail
        status["results"] = [dict(r, carried=True) for r in (previous or {}).get("results", [])]
        return status
    status["listed"] = len(models)
    candidates = pick_candidates(p, models, env_int("PIXIN_PROBE_MAX_PER_PROVIDER", 6))
    budget = int(p.get("maxTestCalls") or 10 ** 9)
    if budget != 10 ** 9:
        fresh = [m for m in candidates if m["id"] not in prev_by_model]
        seen = [m for m in candidates if m["id"] in prev_by_model]
        candidates = fresh + seen
    candidate_ids = {m["id"] for m in candidates}
    stopped_early = False

    def spend():
        nonlocal stopped_early
        if status["calls"] >= budget:
            stopped_early = True
            return False
        status["calls"] += 1
        return True

    for m in candidates:
        if stopped_early:
            break
        r = empty_result(p["name"], m["id"])
        if not spend():
            break
        val, ms, err = timed(lambda: chat(p, key, m["id"], EASY_PROMPT, 200))
        r["easyMs"] = ms
        if err:
            if err.cls == "http-429":
                status["error"] = err.cls
                if err.detail:
                    status["detail"] = err.detail
                break
            r["error"] = err.cls
            if err.detail:
                r["detail"] = err.detail
            status["results"].append(r)
            status["tested"] += 1
            if err.cls == "http-auth":
                status["error"] = err.cls
                break
            continue
        r["easyOk"] = score_easy(val)
        if not r["easyOk"]:
            r["error"] = "wrong-answer"
            status["results"].append(r)
            status["tested"] += 1
            continue
        if not spend():
            status["results"].append(r)
            status["tested"] += 1
            break
        val, ms, err = timed(lambda: chat(p, key, m["id"], HARD_PROMPT, 300))
        r["hardMs"] = ms
        if err:
            if err.cls == "http-429":
                status["error"] = err.cls
                status["results"].append(r)
                status["tested"] += 1
                break
            r["error"] = err.cls
            status["results"].append(r)
            status["tested"] += 1
            continue
        r["hardTested"] = True
        r["hardScore"] = score_hard(val)
        r["hardOk"] = r["hardScore"] >= MIN_HARD_SCORE
        r["hardFull"] = r["hardScore"] >= HARD_CHECKS
        if not r["hardOk"]:
            r["error"] = "weak-answer"
        elif p["kind"] == "openai":
            # Pixin uses tools, so an openai-style model must be able to call one
            if spend():
                val, _, err = timed(lambda: chat(p, key, m["id"], TOOL_PROMPT, 200, tools=TOOLS))
                r["toolTested"] = err is None
                r["toolOk"] = bool(val and "save_note" in val["tool_calls"])
                if err and err.cls == "http-429":
                    status["error"] = err.cls
        status["results"].append(r)
        status["tested"] += 1
        if status.get("error") == "http-429":
            break
    done = {r["model"] for r in status["results"]}
    for mid, old in prev_by_model.items():
        if mid not in done and (mid in candidate_ids or status.get("error") == "http-429"):
            status["results"].append(dict(old, carried=True))
    if stopped_early and "error" not in status:
        status["note"] = "call limit of %d reached; the rest is tested next time" % budget
    return status


def rank(providers):
    allr = [r for p in providers for r in p["results"]]
    fast_max = env_int("PIXIN_FAST_MAX_MS", 6000, 100)
    strong_max = env_int("PIXIN_STRONG_MAX_MS", 8000, 100)
    fast = sorted([r for r in allr if r["easyOk"] and (not r["hardTested"] or r["hardOk"]) and r["easyMs"] <= fast_max],
                  key=lambda r: r["easyMs"])[:TIER_SIZE]
    strong = sorted([r for r in allr if r["hardTested"] and r["hardFull"] and r["hardMs"] <= strong_max],
                    key=lambda r: r["hardMs"])[:TIER_SIZE]
    for r in allr:
        r["fast"] = any(f is r for f in fast)
        r["strong"] = any(s is r for s in strong)
    brief = lambda lst, k: [{"provider": r["provider"], "model": r["model"], "ms": r[k]} for r in lst]
    return brief(fast, "easyMs"), brief(strong, "hardMs"), allr


def choose(strong, fast, all_results, max_fallbacks=4):
    """One primary and a short fallback list. Strong (6/6) first, then fast. An openai-style model must
    have passed the tool-calling test; a Gemini model is accepted without it (its tool path is the agent's own)."""
    by_key = {(r["provider"], r["model"]): r for r in all_results}

    def usable(entry):
        r = by_key[(entry["provider"], entry["model"])]
        return bool(r["toolOk"]) or r["provider"] == "gemini"

    ordered, seen = [], set()
    for entry in list(strong) + list(fast):
        k = (entry["provider"], entry["model"])
        if k in seen:
            continue
        seen.add(k)
        if usable(entry):
            ordered.append({"provider": entry["provider"], "model": entry["model"]})
    if not ordered:
        return None
    return {"primary": ordered[0], "fallbacks": ordered[1: 1 + max_fallbacks]}


def load_providers():
    path = os.environ.get("PIXIN_PROVIDERS_FILE") or os.path.join(HERE, "providers.json")
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    only = [s.strip().lower() for s in (os.environ.get("PIXIN_PROVIDERS") or "auto").split(",") if s.strip()]
    out = []
    for p in raw.get("providers", []):
        if not all(isinstance(p.get(k), str) and p.get(k) for k in ("name", "kind", "baseUrl", "keyEnv")):
            continue
        if p["kind"] not in ("openai", "gemini") or not re.match(r"https?://", p["baseUrl"], re.I):
            continue
        if only != ["auto"] and p["name"].lower() not in only:
            continue
        out.append(p)
    return out


def models_path():
    return os.path.join(DATA_DIR, "models.json")


def read_previous():
    try:
        with open(models_path(), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def is_stale(providers, previous, now=None):
    now = now or time.time()
    if not previous or not previous.get("selection"):
        return True
    if now - previous.get("probed_at", 0) >= REPROBE_SECONDS:
        return True
    configured = sorted(p["name"] for p in providers if provider_key(p))
    return configured != sorted(previous.get("configured", []))


def run_probe():
    providers = load_providers()
    previous = read_previous()
    prev_by_name = {p["name"]: p for p in (previous or {}).get("providers", [])}
    with ThreadPoolExecutor(max_workers=max(1, len(providers))) as ex:
        statuses = list(ex.map(lambda p: probe_provider(p, prev_by_name.get(p["name"])), providers))
    fast, strong, allr = rank(statuses)
    selection = choose(strong, fast, allr)
    return {
        "probed_at": int(time.time()),
        "configured": sorted(p["name"] for p in providers if provider_key(p)),
        "providers": statuses, "fast": fast, "strong": strong, "selection": selection,
    }


def write_result(result):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = models_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    os.replace(tmp, models_path())


def main(argv):
    force = "--force" in argv
    providers = load_providers()
    previous = read_previous()
    if not force and not is_stale(providers, previous):
        print("[pixin-probe] models.json is fresh; nothing to do")
        return 0
    if not any(provider_key(p) for p in providers):
        print("[pixin-probe] no provider key is set; Pixin has no model until one is added")
        write_result({"probed_at": int(time.time()), "configured": [], "providers": [], "fast": [], "strong": [],
                      "selection": None})
        return 0
    result = run_probe()
    write_result(result)
    sel = result["selection"]
    print("[pixin-probe] done: primary=%s fallbacks=%d" % (
        "%s/%s" % (sel["primary"]["provider"], sel["primary"]["model"]) if sel else "NONE",
        len(sel["fallbacks"]) if sel else 0))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
