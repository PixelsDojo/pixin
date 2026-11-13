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
PROBE_VERSION = 2          # bump when the probe logic changes: an older models.json then counts as stale
REPROBE_SECONDS = 6 * 3600
RETRY_SECONDS = 15 * 60    # a rate-limited / unfinished provider is probed again after this
HARD_CHECKS = 6
MIN_HARD_SCORE = 5
MAX_FALLBACKS = 4
MIN_CONTEXT = 64000        # Hermes Agent v0.22.5 refuses any model with a smaller window (agent/model_metadata.py)
TIER_NAMES = {0: "strong", 1: "good", 2: "last-resort"}


def env_int(name, default, minimum=1):
    try:
        n = int(os.environ.get(name, ""))
        return n if n >= minimum else default
    except ValueError:
        return default


def timeout_s():
    # Pixin is not an interactive website: a slow answer is fine, a hung one is not
    return env_int("PIXIN_PROBE_TIMEOUT_MS", 25000, 100) / 1000.0


def provider_deadline_s():
    return env_int("PIXIN_PROBE_PROVIDER_DEADLINE_S", 150, 5)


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
    lst = [m for m in lst if m.get("contextLen") is None or m["contextLen"] >= MIN_CONTEXT]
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

def empty_result(provider, kind, model):
    return {"provider": provider, "kind": kind, "model": model, "easyOk": False, "easyMs": 0, "hardTested": False,
            "hardScore": 0, "hardOk": False, "hardFull": False, "hardMs": 0, "toolTested": False,
            "toolOk": False, "tier": None}


def timed(fn):
    t0 = time.time()
    try:
        return fn(), int((time.time() - t0) * 1000), None
    except CallError as err:
        return None, int((time.time() - t0) * 1000), err


NO_QUOTA_RE = re.compile(r"limit:\s*0|no quota|exceeded your current quota|quota exceeded", re.I)


def no_quota(err):
    """A 429 that says THIS model has no quota (a free tier with nothing for its newest or biggest models) is that
    model's failure. Only a plain throttle ("rate limit reached, try again") says the whole provider is busy."""
    return bool(err is not None and err.cls == "http-429" and err.detail and NO_QUOTA_RE.search(err.detail))


def probe_provider(p, previous, now=None):
    """Test one provider. Never raises. A rate-limit answer skips that model (a free tier often has no quota
    for its newest model) and only two in a row stop the provider, which is then re-probed after RETRY_SECONDS."""
    now = now or time.time()
    key = provider_key(p)
    status = {"name": p["name"], "kind": p["kind"], "host": host_of(p), "configured": bool(key), "listed": 0,
              "tested": 0, "calls": 0, "results": []}
    if not key:
        return status
    prev_by_model = {r["model"]: r for r in (previous or {}).get("results", [])}
    try:
        models = list_models(p, key)
    except CallError as err:
        status["error"] = "model list: " + err.cls
        if err.detail:
            status["detail"] = err.detail
        if err.cls in ("http-429", "http-auth", "timeout", "network", "http-5xx"):
            status["retryAt"] = int(now + RETRY_SECONDS)   # a transient problem, or a key fixed since
        status["results"] = [dict(r, carried=True) for r in (previous or {}).get("results", [])]
        return status
    status["listed"] = len(models)
    candidates = pick_candidates(p, models, env_int("PIXIN_PROBE_MAX_PER_PROVIDER", 8))
    budget = int(p.get("maxTestCalls") or 10 ** 9)
    # Never-tested models go first so repeated runs finish the list; models that answered 429 last time go LAST,
    # so two stubborn ones (a free tier's newest models) can never again stop the run before a working one.
    fresh = [m for m in candidates if m["id"] not in prev_by_model]
    limited = [m for m in candidates if prev_by_model.get(m["id"], {}).get("error") == "http-429"]
    seen = [m for m in candidates if m not in fresh and m not in limited]
    candidates = fresh + seen + limited
    candidate_ids = {m["id"] for m in candidates}
    deadline = time.time() + provider_deadline_s()
    unfinished = None
    c429 = 0

    def spend():
        if status["calls"] >= budget:
            return False
        status["calls"] += 1
        return True

    def first_detail(err):
        if err.detail and "detail" not in status:
            status["detail"] = err.detail

    for m in candidates:
        if time.time() > deadline:
            unfinished = "time limit of %ds for this provider reached" % provider_deadline_s()
            break
        r = empty_result(p["name"], p["kind"], m["id"])
        if not spend():
            unfinished = "call limit of %d reached" % budget
            break
        val, ms, err = timed(lambda: chat(p, key, m["id"], EASY_PROMPT, 512))
        r["easyMs"] = ms
        if err is None:
            c429 = 0
            r["easyOk"] = score_easy(val)
            if not r["easyOk"]:
                r["error"] = "wrong-answer"
        else:
            r["error"] = err.cls
            if err.detail:
                r["detail"] = err.detail
            first_detail(err)
            if err.cls == "http-429" and not no_quota(err):
                c429 += 1
            if err.cls == "http-auth":
                status["error"] = err.cls
                status["retryAt"] = int(now + RETRY_SECONDS)
                status["results"].append(r)
                status["tested"] += 1
                break
        if err is not None and err.cls == "http-429":
            status["results"].append(r)
            status["tested"] += 1
            if c429 >= 2:
                status["error"] = "http-429"
                status["retryAt"] = int(now + RETRY_SECONDS)
                break
            continue
        if not r["easyOk"]:
            status["results"].append(r)
            status["tested"] += 1
            continue

        if not spend():
            unfinished = "call limit of %d reached" % budget
            status["results"].append(r)
            status["tested"] += 1
            break
        val, ms, err = timed(lambda: chat(p, key, m["id"], HARD_PROMPT, 768))
        r["hardMs"] = ms
        if err is None:
            c429 = 0
            r["hardTested"] = True
            r["hardScore"] = score_hard(val)
            r["hardOk"] = r["hardScore"] >= MIN_HARD_SCORE
            r["hardFull"] = r["hardScore"] >= HARD_CHECKS
            if not r["hardOk"]:
                r["error"] = "weak-answer"
        else:
            r["error"] = err.cls
            first_detail(err)
            if err.cls == "http-429" and not no_quota(err):
                c429 += 1
                if c429 >= 2:
                    status["error"] = "http-429"
                    status["retryAt"] = int(now + RETRY_SECONDS)

        # Pixin uses tools, so an openai-style model must show it can call one (a weak hard-test score is
        # still worth knowing: the model may serve as a last resort)
        if p["kind"] == "openai" and (err is None or err.cls != "http-429") and spend():
            val, _, terr = timed(lambda: chat(p, key, m["id"], TOOL_PROMPT, 512, tools=TOOLS))
            if terr is None:
                r["toolTested"] = True
                r["toolOk"] = "save_note" in val["tool_calls"]
            elif terr.cls == "http-429" and not no_quota(terr):
                c429 += 1
        status["results"].append(r)
        status["tested"] += 1
        if status.get("error") == "http-429":
            break

    done = {r["model"] for r in status["results"]}
    for mid, old in prev_by_model.items():
        if mid not in done and old.get("error") != "http-429" and (mid in candidate_ids or status.get("error") == "http-429"):
            status["results"].append(dict(old, carried=True))
    if unfinished and "error" not in status:
        status["note"] = unfinished + "; the rest is tested on the next pass"
        status["retryAt"] = int(now + RETRY_SECONDS)
    for r in status["results"]:
        r["tier"] = tier_of(r)
    return status


def tool_ok(r):
    # a Gemini model is accepted without the tool test: its tool path is the agent's own
    return bool(r.get("toolOk")) or r.get("kind") == "gemini"


def tier_of(r):
    """0 strong (6/6 on the hard canary + tools), 1 good (5/6 + tools), 2 last resort (easy canary + tools)."""
    if not r.get("easyOk") or not tool_ok(r):
        return None
    if r.get("hardFull"):
        return 0
    if r.get("hardOk"):
        return 1
    return 2


def sort_key(r):
    # quality first, speed only as the tie-break (Pixin is not an interactive website)
    return (r["tier"], -r.get("hardScore", 0), r.get("hardMs") or r.get("easyMs") or 0)


def choose(statuses, max_fallbacks=MAX_FALLBACKS):
    """One primary and fallbacks that spread across providers: the best model of every OTHER provider first,
    then the next best of each, up to max_fallbacks. Returns None when nothing is usable."""
    per_provider = {}
    for st in statuses:
        usable = sorted([r for r in st["results"] if r.get("tier") is not None], key=sort_key)
        if usable:
            per_provider[st["name"]] = usable
    if not per_provider:
        return None
    ranked = sorted(per_provider.items(), key=lambda kv: sort_key(kv[1][0]))
    primary_provider, primary_list = ranked[0]
    primary = primary_list[0]
    fallbacks = []
    queues = [(name, list(lst)) for name, lst in ranked]
    queues[0][1].pop(0)  # the primary itself
    # round 1: the best model of every OTHER provider. Later rounds fill up, again other providers first.
    order = queues[1:] + queues[:1]
    while len(fallbacks) < max_fallbacks and any(q for _, q in order):
        for name, q in order:
            if len(fallbacks) >= max_fallbacks:
                break
            if q:
                fallbacks.append(q.pop(0))
    brief = lambda r: {"provider": r["provider"], "model": r["model"], "tier": TIER_NAMES[r["tier"]]}
    return {"primary": brief(primary), "fallbacks": [brief(r) for r in fallbacks]}


# ---------------------------------------------------------------------------
# What happened, in words (this is the line the owner reads in the Railway logs)
# ---------------------------------------------------------------------------

def provider_line(st):
    if not st.get("configured"):
        return "%s: no key set" % st["name"]
    res = st.get("results", [])
    passed = sum(1 for r in res if r.get("easyOk"))
    toolok = sum(1 for r in res if tool_ok(r) and r.get("easyOk"))
    usable = sum(1 for r in res if r.get("tier") is not None)
    errs = {}
    for r in res:
        if r.get("error"):
            errs[r["error"]] = errs.get(r["error"], 0) + 1
    parts = ["%s: listed=%d tested=%d passed=%d tool_ok=%d usable=%d calls=%d" % (
        st["name"], st.get("listed", 0), st.get("tested", 0), passed, toolok, usable, st.get("calls", 0))]
    if errs:
        parts.append("failures: " + ", ".join("%s x%d" % (k, v) for k, v in sorted(errs.items())))
    if st.get("error"):
        parts.append("stopped: " + st["error"])
    if st.get("note"):
        parts.append(st["note"])
    if st.get("detail"):
        parts.append("provider said: " + st["detail"])
    return " | ".join(parts)


def exclusion_reason(st):
    if not st.get("configured"):
        return "no key set"
    if st.get("error", "").startswith("model list"):
        return "could not list models (%s)%s" % (st["error"].split(": ", 1)[1],
                                                 ": " + st["detail"] if st.get("detail") else "")
    if st.get("listed", 0) == 0:
        return "listed no models"
    if not st.get("results"):
        return "no model could be tested%s" % (" (" + st["error"] + ")" if st.get("error") else "")
    errs = {}
    for r in st["results"]:
        k = r.get("error") or ("no tool call" if r.get("easyOk") and not tool_ok(r) else "unknown")
        errs[k] = errs.get(k, 0) + 1
    return "no model passed (" + ", ".join("%s x%d" % kv for kv in sorted(errs.items())) + ")"


def report(result):
    """Log lines for one finished probe. Returns the list of lines (also printed)."""
    lines = []
    for st in result["providers"]:
        lines.append("[pixin-probe] " + provider_line(st))
    sel = result.get("selection")
    if sel:
        chain = [sel["primary"]] + sel["fallbacks"]
        lines.append("[pixin-probe] done: primary=%s/%s (%s) fallbacks=%d providers_in_chain=%s" % (
            sel["primary"]["provider"], sel["primary"]["model"], sel["primary"]["tier"], len(sel["fallbacks"]),
            ",".join(sorted({c["provider"] for c in chain}))))
        used = {c["provider"] for c in chain}
        other = {f["provider"] for f in sel["fallbacks"]} - {sel["primary"]["provider"]}
        if len(other) < 2:
            lines.append("[pixin-probe] WARNING: fewer than 2 fallback providers besides the primary.")
        for st in result["providers"]:
            if st["name"] not in used:
                lines.append("[pixin-probe] WARNING: %s is not in the chain: %s" % (st["name"], exclusion_reason(st)))
    else:
        lines.append("[pixin-probe] done: primary=NONE fallbacks=0")
        for st in result["providers"]:
            lines.append("[pixin-probe] WARNING: %s is not usable: %s" % (st["name"], exclusion_reason(st)))
    lines.append("[pixin-probe] paid-model guard: OpenRouter candidates must end in :free and be priced at zero")
    for line in lines:
        print(line, flush=True)
    return lines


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


def stale_plan(providers, previous, now=None):
    """What to do: ("full", why), ("partial", [provider names]) or None when models.json is fresh."""
    now = now or time.time()
    if not previous:
        return ("full", "no models.json yet")
    if previous.get("probe_version") != PROBE_VERSION:
        return ("full", "probe logic changed (v%s -> v%d)" % (previous.get("probe_version"), PROBE_VERSION))
    if now - previous.get("probed_at", 0) >= REPROBE_SECONDS:
        return ("full", "older than 6 hours")
    configured = sorted(p["name"] for p in providers if provider_key(p))
    if configured != sorted(previous.get("configured", [])):
        return ("full", "the set of keys changed")
    due = [st["name"] for st in previous.get("providers", [])
           if st.get("retryAt") and st["retryAt"] <= now and st["name"] in configured]
    if due:
        return ("partial", due)
    return None


def run_probe(only=None, previous=None, now=None):
    now = now or time.time()
    providers = load_providers()
    if previous is None:
        previous = read_previous()
    prev_by_name = {p["name"]: p for p in (previous or {}).get("providers", [])}
    todo = [p for p in providers if only is None or p["name"] in only]
    with ThreadPoolExecutor(max_workers=max(1, len(todo))) as ex:
        fresh = list(ex.map(lambda p: probe_provider(p, prev_by_name.get(p["name"]), now), todo))
    by_name = {st["name"]: st for st in fresh}
    statuses = []
    for p in providers:
        if p["name"] in by_name:
            statuses.append(by_name[p["name"]])
        elif p["name"] in prev_by_name:
            statuses.append(prev_by_name[p["name"]])
    for st in statuses:
        for r in st.get("results", []):
            r["tier"] = tier_of(r)
    return {
        "probe_version": PROBE_VERSION,
        "probed_at": int(now) if only is None else int((previous or {}).get("probed_at", now)),
        "configured": sorted(p["name"] for p in providers if provider_key(p)),
        "providers": statuses,
        "selection": choose(statuses),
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
    plan = ("full", "forced") if force else stale_plan(providers, previous)
    if plan is None:
        print("[pixin-probe] models.json is fresh; nothing to do", flush=True)
        return 0
    if not any(provider_key(p) for p in providers):
        print("[pixin-probe] no provider key is set; Pixin has no model until one is added", flush=True)
        write_result({"probe_version": PROBE_VERSION, "probed_at": int(time.time()), "configured": [],
                      "providers": [], "selection": None})
        return 0
    if plan[0] == "full":
        print("[pixin-probe] probing all providers (%s)" % plan[1], flush=True)
        result = run_probe()
    else:
        print("[pixin-probe] re-probing %s (rate limit or unfinished last time)" % ", ".join(plan[1]), flush=True)
        result = run_probe(only=plan[1], previous=previous)
    write_result(result)
    report(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
