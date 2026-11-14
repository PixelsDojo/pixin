#!/usr/bin/env python3
"""Pixin model probe: a Python port of the pixelsdojo site's llmProbe/llmProviders, built to be gentle with
free quotas (the website shares the same keys).

For every provider whose key variable is set and well-formed:
  1. ask the provider which models it has (/models),
  2. keep plausible chat models (same filters as the site, plus the agent's 64K minimum window),
  3. give each a small canary job made of INVENTED names and numbers (so no model can answer from memory),
  4. test tool calling (Pixin uses tools),
  5. rank, and pick one primary model plus fallbacks spread across providers.
No model name is typed anywhere.

Quota rules (all of them are tested):
  - at most PIXIN_PROBE_DAILY_CALLS (default 15) calls per provider per UTC day, counted in a ledger on the
    volume that is written after every call;
  - a provider that says it is out of quota or throttled is left alone for at least 6 hours (until the daily
    reset when it says "per day");  a provider is never probed more than once per 6 hours;
  - a rejected key gets one fresh try after each container start (you changed the variable and Railway
    redeployed), still inside the daily budget;
  - running out of budget or being backed off keeps the model chain that already exists.

Privacy: a key only ever goes into a request header. Messages from providers are shown with anything key-like
removed. Only the documented public prefix of a key (like gsk_) and its length are ever logged.
Standard library only (runs on the agent's own Python).
"""
import fcntl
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
PROBE_VERSION = 5          # bump when the probe logic changes: an older models.json then counts as stale
REPROBE_SECONDS = 6 * 3600
MIN_BACKOFF = 6 * 3600     # never probe the same provider more than once in this time after a problem
DAILY_CALLS_DEFAULT = 15
NOT_SERVED_TTL = 7 * 24 * 3600   # a model the provider does not serve is not tried again for a week
HARD_CHECKS = 6
MIN_HARD_SCORE = 5
MAX_FALLBACKS = 4
MIN_CONTEXT = 64000        # Hermes Agent v0.22.5 refuses any model with a smaller window (agent/model_metadata.py)
TIER_NAMES = {0: "strong", 1: "good", 2: "last-resort", 3: "last-resort (invents tool names)"}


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


def utc(ts):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


def today_utc(now=None):
    return time.strftime("%Y-%m-%d", time.gmtime(now or time.time()))


def next_utc_midnight(now=None):
    now = now or time.time()
    return (int(now) // 86400 + 1) * 86400


def boot_id():
    """Changes every time the container starts (written by 005-pixin-seed into /run, which is a fresh tmpfs)."""
    v = os.environ.get("PIXIN_BOOT_ID")
    if v:
        return v
    try:
        with open("/run/pixin-boot-id", "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Errors, messages from providers, key hygiene
# ---------------------------------------------------------------------------

class CallError(Exception):
    def __init__(self, cls, detail=None, code=None):
        Exception.__init__(self, cls)
        self.cls = cls
        self.detail = detail
        self.code = code


def sanitize_detail(text, key=None):
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if key and len(key) >= 4:
        t = t.replace(key, "***")
    t = re.sub(r"\b(?:sk|gsk|nvapi|AIza|or|pk|rk)[-_][A-Za-z0-9_-]{8,}", "***", t)
    t = re.sub(r"[A-Za-z0-9_-]{28,}", "***", t)
    t = re.sub(r"([?&](?:key|api_key|apikey|token|access_token)=)[^&\s\"']*", r"\1***", t, flags=re.I)
    return t if len(t) <= 220 else t[:217] + "..."


def extract_detail(raw, key):
    """The provider's own reason, whatever shape it comes in: {"error":{"message":..}}, {"error":".."},
    {"message":..}, problem+json {"title":..,"detail":..} (NVIDIA), or a plain-text body."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    msg = None
    if isinstance(j, dict):
        e = j.get("error")
        if isinstance(e, str) and e:
            msg = e
        elif isinstance(e, dict):
            for k in ("message", "detail", "title", "code"):
                if isinstance(e.get(k), str) and e[k]:
                    msg = e[k]
                    break
        if not msg:
            for k in ("detail", "message", "title", "error_description"):
                v = j.get(k)
                if isinstance(v, str) and v:
                    msg = v
                    break
                if isinstance(v, (list, dict)) and v:
                    msg = json.dumps(v)[:300]
                    break
    if not msg and text.strip():
        msg = text.strip()[:300]
    return sanitize_detail(msg, key) if msg else None


CLOUDFLARE_RE = re.compile(r"error code:?\s*(10\d\d)\b", re.I)


def cloudflare_block(code, raw):
    """Cloudflare's own refusal (error 1010 = browser signature banned, 1006-1009/1012/1015/1020 = other rules).
    It is a plain-text page, sent BEFORE the provider looks at the key, so it says nothing about the key."""
    if code not in (403, 429, 503):
        return None
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    if "<html" not in text.lower() and not CLOUDFLARE_RE.search(text):
        return None
    m = CLOUDFLARE_RE.search(text)
    if m or "cloudflare" in text.lower():
        num_ = m.group(1) if m else "?"
        return "blocked by Cloudflare (error %s): the request's client signature was refused before the key was " \
               "even checked, so this says nothing about the key" % num_
    return None


def status_class(status):
    if status == 429:
        return "http-429"
    if status in (401, 403):
        return "http-auth"
    if status >= 500:
        return "http-5xx"
    return "http-4xx"


def key_notes(raw, prefix=None):
    """Things that look unusual about a key. NOTES ONLY: a key is never refused because of how it looks. The provider's
    real answer decides (some providers change their key format without warning)."""
    notes = []
    if raw != raw.strip():
        notes.append("has a space or line break at the start or end")
    s = raw.strip()
    if len(s) >= 2 and s[0] in "\"'" and s[-1] == s[0]:
        notes.append("is wrapped in quote marks")
    if s.lower().startswith("bearer "):
        notes.append("starts with the word 'Bearer '")
    if re.search(r"\s", s):
        notes.append("contains a space or line break inside it")
    if not s.isascii():
        notes.append("contains characters that are not plain ASCII")
    if prefix and not s.strip("\"'").startswith(prefix):
        notes.append("does not start with the usual %s" % prefix)
    if len(s) < 20:
        notes.append("is only %d characters long" % len(s))
    return notes


def key_info(p):
    """What we know about the key variable WITHOUT any network call. state: ok | missing | unsendable.
    'ok' only means 'there is a value we can send'; the provider decides whether it is a good key. The raw value is used
    exactly as the agent will use it."""
    var = None
    raw = None
    for name in (p.get("keyEnv"), p.get("altKeyEnv")):
        if name and os.environ.get(name):
            var, raw = name, os.environ[name]
            break
    if raw is None or raw == "":
        return {"state": "missing", "var": p.get("keyEnv"), "key": None, "notes": [],
                "msg": "%s is not set (or is empty)" % p.get("keyEnv")}
    notes = key_notes(raw, p.get("keyPrefix"))
    try:
        ("Bearer " + raw).encode("latin-1")
        if "\r" in raw or "\n" in raw or "\x00" in raw:
            raise ValueError("control character")
    except (UnicodeEncodeError, ValueError):
        return {"state": "unsendable", "var": var, "key": None, "notes": notes,
                "msg": "%s contains a line break or a character that cannot be sent in an HTTP header, so no provider "
                       "could receive it; re-paste it without the extra line break or special character" % var}
    msg = "%s is set (%d characters)" % (var, len(raw))
    if notes:
        msg += "; note: it " + "; it ".join(notes) + ". It will still be tried: the provider's answer decides"
    return {"state": "ok", "var": var, "key": raw, "notes": notes, "msg": msg}


def provider_key(p):
    return key_info(p)["key"]


def host_of(p):
    m = re.match(r"https?://([^/]+)", p.get("baseUrl", ""))
    return m.group(1) if m else "?"


def client_headers():
    """The same client signature as Node's fetch, which is what the pixelsdojo website sends to these providers.
    Python's own default ("Python-urllib/3.x") is refused by Cloudflare in front of some providers (Groq answers
    HTTP 403 "error code: 1010" before it even looks at the key)."""
    return {"User-Agent": os.environ.get("PIXIN_PROBE_USER_AGENT") or "node", "Accept": "*/*",
            "Accept-Language": "*", "Sec-Fetch-Mode": "cors"}


def auth_headers(p, key):
    h = client_headers()
    h["Content-Type"] = "application/json"
    if p["kind"] == "gemini":
        h["x-goog-api-key"] = key
    else:
        h["Authorization"] = "Bearer " + key
    return h


def http_json(url, headers, body, key):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s()) as resp:
            raw = resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as err:
        detail = None
        raw_err = b""
        try:
            raw_err = err.read(8192)
        except Exception:
            raw_err = b""
        blocked = cloudflare_block(err.code, raw_err)
        if blocked:
            raise CallError("http-blocked", blocked, err.code)
        if 400 <= err.code < 500:
            try:
                detail = extract_detail(raw_err, key)
            except Exception:
                detail = None
        raise CallError(status_class(err.code), detail or None, err.code)
    except (UnicodeEncodeError, ValueError) as err:
        raise CallError("unsendable", "the key cannot be put into an HTTP header (%s)" % type(err).__name__)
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


# What a 429 / 4xx message means
NO_FREE_TIER_RE = re.compile(r"\blimit:\s*0\b", re.I)                   # THIS model has no free quota at all
DAILY_RE = re.compile(r"per[- ]day|daily|free-models-per-day|current quota|billing", re.I)
NOT_SERVED_RE = re.compile(
    r"only available|not available|unavailable|agentic|harness|not served|not supported|no endpoints|deprecated|"
    r"gated|function .*not found|not found for account|unknown model|does not exist|model.?not.?found|"
    r"requires? (an? )?(upgrade|subscription|access)|no access|not enabled", re.I)


def model_level_429(err):
    """Only "limit: 0" says that this one model has no free tier. Any other 429 (throttled, daily quota used
    up, free models per day...) means the provider is done for now."""
    return bool(err is not None and err.cls == "http-429" and err.detail and NO_FREE_TIER_RE.search(err.detail))


def backoff_until(now, detail=None):
    """When to ask this provider again after it said 'no': never sooner than 6 hours, and for a daily quota
    not before the next UTC reset."""
    until = now + MIN_BACKOFF
    if detail and DAILY_RE.search(detail):
        until = max(until, next_utc_midnight(now) + 600)
    return int(until)


def not_served(err):
    """The provider refuses THIS model (not the key): 'only available on agentic harnesses', 'function not found
    for account', 404..."""
    if err is None or err.cls not in ("http-4xx", "http-auth"):
        return False
    if err.code in (404, 410):
        return True
    return bool(err.detail and NOT_SERVED_RE.search(err.detail))


# ---------------------------------------------------------------------------
# Daily call ledger (on the volume; written after EVERY call so a killed probe cannot forget it)
# ---------------------------------------------------------------------------

def ledger_path():
    return os.path.join(DATA_DIR, "probe_usage.json")


def _ledger_update(fn, now=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(ledger_path() + ".lock", "a+") as lockfh:
        fcntl.flock(lockfh, fcntl.LOCK_EX)
        try:
            try:
                with open(ledger_path(), "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            day = today_utc(now)
            if data.get("day") != day:
                data = {"day": day, "calls": {}}
            data.setdefault("calls", {})
            out = fn(data)
            tmp = ledger_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, ledger_path())
            return out
        finally:
            fcntl.flock(lockfh, fcntl.LOCK_UN)


def ledger_add(name, now=None):
    def add(data):
        data["calls"][name] = data["calls"].get(name, 0) + 1
        return data["calls"][name]
    return _ledger_update(add, now)


def ledger_used(name, now=None):
    return _ledger_update(lambda d: d["calls"].get(name, 0), now)


def ledger_snapshot(now=None):
    return _ledger_update(lambda d: dict(d["calls"]), now)


def daily_budget(p):
    try:
        return max(1, int(p.get("dailyCalls") or env_int("PIXIN_PROBE_DAILY_CALLS", DAILY_CALLS_DEFAULT)))
    except (TypeError, ValueError):
        return DAILY_CALLS_DEFAULT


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


def pick_candidates(p, models, max_default, skip_ids=()):
    inc, exc = compile_all(p.get("include")), compile_all(p.get("exclude"))
    skip = set(skip_ids)
    lst = [m for m in models if not NOT_CHAT_RE.search(m["id"]) and m["id"] not in skip]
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
# The tool test uses Pixin's REAL wiki tools (the same names and schemas the chat offers), and asks for a tool with no
# arguments, the case where some models invent a name ("list_no_drafts", "listoprav"). A model that calls a tool that was not
# offered (or whose provider answers HTTP 400 "tool call validation failed ... not in request.tools") is ranked last.
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import pixin_mcp  # noqa: E402  (stdlib only; the tool definitions are the single source of truth)

TOOLS = [{"type": "function", "function": {"name": d["name"], "description": d["description"], "parameters": d["inputSchema"]}}
         for d in pixin_mcp.tool_definitions()]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
EXPECTED_TOOL = "list_my_drafts"
TOOL_PROMPT = "What pages have I written so far, and are they published? Use the right tool to look."
BAD_TOOL_RE = re.compile(r"tool call validation failed|not in request\.tools|tool_use_failed|attempted to call tool", re.I)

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

def empty_result(provider, kind, model, now=None):
    return {"provider": provider, "kind": kind, "model": model, "easyOk": False, "easyMs": 0, "hardTested": False,
            "hardScore": 0, "hardOk": False, "hardFull": False, "hardMs": 0, "toolTested": False,
            "toolOk": False, "tier": None, "at": int(now or time.time())}


def timed(fn):
    t0 = time.time()
    try:
        return fn(), int((time.time() - t0) * 1000), None
    except CallError as err:
        return None, int((time.time() - t0) * 1000), err


def is_key_error(status):
    """A problem that the owner can fix by changing a variable or that a code fix removes: it gets one fresh try after
    each container start (a deploy restarts the container), not a timer."""
    return (status.get("error") in ("http-auth", "model list: http-auth", "model list: http-blocked", "http-blocked")
            or status.get("keyState") in ("rejected", "blocked", "unsendable"))


def carried_status(p, previous, now, **extra):
    """A provider we are NOT asking this time: keep what we knew about it (so the model chain survives)."""
    st = {"name": p["name"], "kind": p["kind"], "host": host_of(p), "configured": True, "listed": 0, "tested": 0,
          "calls": 0, "results": [dict(r, carried=True) for r in (previous or {}).get("results", [])]}
    for k in ("listed", "error", "detail", "retryAt", "boot", "keyState", "keyMsg", "keyNotes"):
        if previous and k in previous:
            st[k] = previous[k]
    st.update(extra)
    return st


def probe_provider(p, previous, now=None, boot=None, ledger=True):
    """Test one provider. Never raises. Gentle by construction: key check first (no calls for a bad key), backoff
    respected, daily call budget enforced and recorded after every call."""
    now = now or time.time()
    boot = boot if boot is not None else boot_id()
    ki = key_info(p)
    status = {"name": p["name"], "kind": p["kind"], "host": host_of(p), "configured": ki["state"] != "missing",
              "listed": 0, "tested": 0, "calls": 0, "results": [], "keyState": ki["state"], "keyMsg": ki["msg"],
              "keyNotes": ki["notes"], "boot": boot}
    if ki["state"] != "ok":
        return status   # missing, or physically impossible to send: no call can be made, and the log says why

    # 1. backing off? (a key error gets one fresh try per container start instead)
    retry_at = (previous or {}).get("retryAt") or 0
    key_retry = bool(previous) and is_key_error(previous) and previous.get("boot") != boot
    if retry_at > now and not key_retry:
        return carried_status(p, previous, now, note="backing off until %s" % utc(retry_at), skipped=True)
    # 2. daily budget
    budget = daily_budget(p)
    used = ledger_used(p["name"], now) if ledger else 0
    if used >= budget:
        until = backoff_until(now, "daily")
        return carried_status(p, previous, now, retryAt=until, calls_today=used,
                              note="daily probe budget of %d calls is used up; next try %s" % (budget, utc(until)))

    prev_by_model = {r["model"]: r for r in (previous or {}).get("results", [])}
    run_budget = int(p.get("maxTestCalls") or 10 ** 9)
    deadline = time.time() + provider_deadline_s()
    unfinished = None
    consecutive_auth = 0

    def spend():
        nonlocal used
        if status["calls"] >= run_budget:
            return "call limit of %d for one run reached" % run_budget
        if used >= budget:
            return "daily probe budget of %d calls used up" % budget
        used = ledger_add(p["name"], now) if ledger else used + 1
        status["calls"] += 1
        return None

    def stop_provider(err, why):
        status["error"] = why
        if err is not None and err.detail:
            status.setdefault("detail", err.detail)
        status["retryAt"] = backoff_until(now, err.detail if err is not None else None)

    # 3. model list. A failure here is the only place that can say "your KEY is bad".
    why = spend()
    if why:
        return carried_status(p, previous, now, note=why)
    try:
        models = list_models(p, ki["key"])
    except CallError as err:
        status["error"] = "model list: " + err.cls
        if err.detail:
            status["detail"] = err.detail
        if err.cls == "http-auth":
            status["keyState"] = "rejected"
            status["keyMsg"] = ("%s was rejected by %s (HTTP %s)%s%s" % (
                ki["var"], host_of(p), err.code or "401/403",
                ": " + err.detail if err.detail else "",
                ". Check that the key is active and was made for this provider" +
                ((" (note: it " + "; it ".join(ki["notes"]) + ")") if ki["notes"] else "")))
            status["retryAt"] = 0   # a key error is retried once per container start, not on a timer
        elif err.cls == "http-blocked":
            status["keyState"] = "blocked"
            status["keyMsg"] = "%s: %s" % (host_of(p), err.detail)
            status["retryAt"] = 0   # fresh try after each container start (a code fix redeploys)
        elif err.cls == "unsendable":
            status["keyState"] = "unsendable"
            status["keyMsg"] = err.detail
            status["retryAt"] = 0
        else:
            status["retryAt"] = backoff_until(now, err.detail)
        status["calls_today"] = used
        status["results"] = [dict(r, carried=True) for r in (previous or {}).get("results", [])]
        return status
    status["listed"] = len(models)

    skip = {r["model"] for r in prev_by_model.values()
            if r.get("error") == "not-served" and now - r.get("at", 0) < NOT_SERVED_TTL}
    candidates = pick_candidates(p, models, env_int("PIXIN_PROBE_MAX_PER_PROVIDER", 8), skip_ids=skip)
    # never-tested models first; ones that answered 429 last time LAST
    fresh = [m for m in candidates if m["id"] not in prev_by_model]
    limited = [m for m in candidates if prev_by_model.get(m["id"], {}).get("error") == "http-429"]
    seen = [m for m in candidates if m not in fresh and m not in limited]
    candidates = fresh + seen + limited
    candidate_ids = {m["id"] for m in candidates}

    for m in candidates:
        if time.time() > deadline:
            unfinished = "time limit of %ds for this provider reached" % provider_deadline_s()
            break
        r = empty_result(p["name"], p["kind"], m["id"], now)
        why = spend()
        if why:
            unfinished = why
            break
        val, ms, err = timed(lambda: chat(p, ki["key"], m["id"], EASY_PROMPT, 512))
        r["easyMs"] = ms
        stop = False
        if err is None:
            consecutive_auth = 0
            r["easyOk"] = score_easy(val)
            if not r["easyOk"]:
                r["error"] = "wrong-answer"
        else:
            r["error"] = "not-served" if not_served(err) else err.cls
            if err.detail:
                r["detail"] = err.detail
            if err.cls in ("http-blocked", "unsendable"):
                stop_provider(err, err.cls)             # every call would be refused the same way
                status["keyState"] = "blocked" if err.cls == "http-blocked" else "unsendable"
                status["keyMsg"] = "%s: %s" % (host_of(p), err.detail)
                status["retryAt"] = 0
                stop = True
            elif err.cls == "http-429" and not model_level_429(err):
                stop_provider(err, "http-429")          # throttled or out of quota: the provider is done for now
                stop = True
            elif err.cls == "http-auth" and r["error"] != "not-served":
                consecutive_auth += 1                    # the list worked, so the key is fine: this model refuses
                if consecutive_auth >= 3:
                    stop_provider(err, "http-auth")
                    stop = True
            else:
                consecutive_auth = 0
        if err is not None or not r["easyOk"]:
            status["results"].append(r)
            status["tested"] += 1
            if stop:
                break
            continue

        why = spend()
        if why:
            unfinished = why
            status["results"].append(r)
            status["tested"] += 1
            break
        val, ms, err = timed(lambda: chat(p, ki["key"], m["id"], HARD_PROMPT, 768))
        r["hardMs"] = ms
        if err is None:
            r["hardTested"] = True
            r["hardScore"] = score_hard(val)
            r["hardOk"] = r["hardScore"] >= MIN_HARD_SCORE
            r["hardFull"] = r["hardScore"] >= HARD_CHECKS
            if not r["hardOk"]:
                r["error"] = "weak-answer"
        else:
            r["error"] = "not-served" if not_served(err) else err.cls
            if err.detail:
                r["detail"] = err.detail
            if err.cls == "http-429" and not model_level_429(err):
                stop_provider(err, "http-429")
                stop = True

        # Pixin uses tools, so an openai-style model must show it can call one of HIS tools by its exact name (a weak hard-test
        # score is still worth knowing: the model may serve as a last resort)
        if not stop and p["kind"] == "openai" and err is None and not spend():
            val, _, terr = timed(lambda: chat(p, ki["key"], m["id"], TOOL_PROMPT, 512, tools=TOOLS))
            if terr is None:
                names = val["tool_calls"]
                r["toolTested"] = True
                r["toolOk"] = EXPECTED_TOOL in names or any(n.endswith(EXPECTED_TOOL) for n in names)
                if any(n not in TOOL_NAMES and not n.endswith(EXPECTED_TOOL) for n in names):
                    r["toolInvented"] = True
                    r["toolOk"] = False
                    r["detail"] = "invented tool name(s): " + ", ".join(sorted(set(names))[:3])
                    r["error"] = "invents-tool-names"
            elif terr.cls == "http-429" and not model_level_429(terr):
                stop_provider(terr, "http-429")
                stop = True
            elif terr.cls == "http-4xx" and BAD_TOOL_RE.search(terr.detail or ""):
                r["toolTested"] = True                         # the provider itself rejected an invented tool name
                r["toolOk"] = False
                r["toolInvented"] = True
                r["detail"] = terr.detail
                r["error"] = "invents-tool-names"
        status["results"].append(r)
        status["tested"] += 1
        if stop:
            break

    done = {r["model"] for r in status["results"]}
    for mid, old in prev_by_model.items():
        if mid not in done and old.get("error") != "http-429" and (mid in candidate_ids or status.get("error") == "http-429"
                                                                   or old.get("error") == "not-served"):
            status["results"].append(dict(old, carried=True))
    if unfinished and "error" not in status:
        status["note"] = unfinished + "; the rest is tested on a later pass"
        status["retryAt"] = backoff_until(now, "daily" if "daily" in unfinished else None)
    status["calls_today"] = used
    for r in status["results"]:
        r["tier"] = tier_of(r)
    return status


def tool_ok(r):
    # a Gemini model is accepted without the tool test: its tool path is the agent's own
    return bool(r.get("toolOk")) or r.get("kind") == "gemini"


def tier_of(r):
    """0 strong (6/6 on the hard canary + tools), 1 good (5/6 + tools), 2 last resort (easy canary + tools),
    3 last of all (it answers but invents tool names: ranked below every model that calls tools correctly)."""
    if not r.get("easyOk"):
        return None
    if r.get("toolInvented"):
        return 3            # it answers, but it invents tool names: only ever the very last resort
    if not tool_ok(r):
        return None
    if r.get("hardFull"):
        return 0
    if r.get("hardOk"):
        return 1
    return 2


def sort_key(r):
    # quality first, speed only as the tie-break (Pixin is not an interactive website)
    return (r["tier"], -r.get("hardScore", 0), r.get("hardMs") or r.get("easyMs") or 0)


def _spread(per_provider, max_fallbacks):
    """One primary and fallbacks that spread across providers (see choose). per_provider: {name: [results, best first]}."""
    ranked = sorted(per_provider.items(), key=lambda kv: sort_key(kv[1][0]))
    primary = ranked[0][1][0]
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
    return primary, fallbacks


def choose(statuses, max_fallbacks=MAX_FALLBACKS):
    """One primary and fallbacks that spread across providers: the best model of every OTHER provider first,
    then the next best of each, up to max_fallbacks. Models that invent tool names (tier 3) are used only when there are
    not enough models that do not: after all of those, never before. Returns None when nothing is usable."""
    per_provider, invented = {}, []
    for st in statuses:
        usable = sorted([r for r in st["results"] if r.get("tier") is not None], key=sort_key)
        good = [r for r in usable if r["tier"] != 3]
        if good:
            per_provider[st["name"]] = good
        invented += [r for r in usable if r["tier"] == 3]
    brief = lambda r: {"provider": r["provider"], "model": r["model"], "tier": TIER_NAMES[r["tier"]]}
    invented.sort(key=sort_key)
    if not per_provider:
        if not invented:
            return None
        return {"primary": brief(invented[0]), "fallbacks": [brief(r) for r in invented[1:1 + max_fallbacks]]}
    primary, fallbacks = _spread(per_provider, max_fallbacks)
    used = {primary["provider"]} | {f["provider"] for f in fallbacks}
    for r in sorted(invented, key=lambda r: (r["provider"] in used, sort_key(r))):
        if len(fallbacks) >= max_fallbacks:
            break
        fallbacks.append(r)
    return {"primary": brief(primary), "fallbacks": [brief(r) for r in fallbacks]}


# ---------------------------------------------------------------------------
# What happened, in words (this is what the owner reads in the Railway logs)
# ---------------------------------------------------------------------------

def examples(st, limit=2):
    seen, out = set(), []
    for r in st.get("results", []):
        d = r.get("detail")
        if d and d not in seen and not r.get("carried"):
            seen.add(d)
            out.append("%s: %s" % (r["model"], d if len(d) <= 110 else d[:107] + "..."))
        if len(out) >= limit:
            break
    return out


def provider_line(st, now=None):
    if st.get("keyState") == "missing" or not st.get("configured", True):
        return "%s: no key set (%s)" % (st["name"], st.get("keyMsg") or "variable is empty")
    if st.get("keyState") == "unsendable":
        return "%s: KEY PROBLEM, no call possible: %s" % (st["name"], st["keyMsg"])
    res = st.get("results", [])
    passed = sum(1 for r in res if r.get("easyOk"))
    toolok = sum(1 for r in res if tool_ok(r) and r.get("easyOk"))
    usable = sum(1 for r in res if r.get("tier") is not None)
    invented = sum(1 for r in res if r.get("toolInvented"))
    errs = {}
    for r in res:
        if r.get("error") and not r.get("carried"):
            errs[r["error"]] = errs.get(r["error"], 0) + 1
    parts = ["%s: listed=%d tested=%d passed=%d tool_ok=%d usable=%d calls_this_run=%d" % (
        st["name"], st.get("listed", 0), st.get("tested", 0), passed, toolok, usable, st.get("calls", 0))]
    if invented:
        parts.append("invents_tool_names=%d (ranked last)" % invented)
    if errs:
        parts.append("failures: " + ", ".join("%s x%d" % (k, v) for k, v in sorted(errs.items())))
    ex = examples(st)
    if ex:
        parts.append("e.g. " + " | ".join(ex))
    if st.get("keyState") == "rejected":
        parts.append("KEY REJECTED BY THE PROVIDER: " + st["keyMsg"])
    elif st.get("keyState") == "blocked":
        parts.append("BLOCKED BEFORE THE KEY WAS CHECKED (not a key problem): " + st["keyMsg"])
    elif st.get("error"):
        parts.append("stopped: " + st["error"])
    if st.get("note"):
        parts.append(st["note"])
    if st.get("detail") and not ex and st.get("keyState") != "rejected":
        parts.append("provider said: " + st["detail"])
    if st.get("retryAt") and st["retryAt"] > (now or time.time()):
        parts.append("next try not before " + utc(st["retryAt"]))
    return " | ".join(parts)


def exclusion_reason(st):
    if st.get("keyState") in ("missing", "unsendable", "rejected", "blocked"):
        return st.get("keyMsg") or "key problem"
    if not st.get("configured", True):
        return "no key set"
    if st.get("note", "").startswith("backing off"):
        return st["note"] + " and no usable model was found before that"
    if st.get("error", "").startswith("model list"):
        return "could not list models (%s)%s" % (st["error"].split(": ", 1)[1],
                                                 ": " + st["detail"] if st.get("detail") else "")
    if st.get("listed", 0) == 0:
        return "listed no models"
    inv = sorted({r["model"] for r in st.get("results", []) if r.get("toolInvented")})
    if inv and not any(r.get("tier") in (0, 1, 2) for r in st.get("results", [])):
        return ("every model that answered invents tool names (%s): they rank below all others and are used only when nothing better exists"
                % ", ".join(inv[:3]))
    if not st.get("results"):
        return "no model could be tested%s" % (" (" + st["error"] + ")" if st.get("error") else "")
    errs = {}
    for r in st["results"]:
        k = r.get("error") or ("no tool call" if r.get("easyOk") and not tool_ok(r) else "unknown")
        errs[k] = errs.get(k, 0) + 1
    return "no model passed (" + ", ".join("%s x%d" % kv for kv in sorted(errs.items())) + ")"


def report(result, now=None, ledger_calls=None, budgets=None):
    """Log lines for one finished probe. Returns the list of lines (also printed)."""
    lines = []
    for st in result["providers"]:
        lines.append("[pixin-probe] " + provider_line(st, now))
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
    if ledger_calls is not None:
        names = [st["name"] for st in result["providers"]]
        lines.append("[pixin-probe] probe calls today (UTC %s): %s" % (
            today_utc(now), ", ".join("%s %d/%d" % (n, ledger_calls.get(n, 0), (budgets or {}).get(n, DAILY_CALLS_DEFAULT))
                                      for n in names) or "none"))
    lines.append("[pixin-probe] paid-model guard: OpenRouter candidates must end in :free and be priced at zero")
    for line in lines:
        print(line, flush=True)
    return lines


def key_report(providers):
    """Boot-time key check: no network, no calls. Says for every provider whether its variable is present and anything
    that looks unusual. It never says a key is bad: only the provider can say that."""
    lines = []
    for p in providers:
        ki = key_info(p)
        tag = {"ok": "present", "missing": "MISSING", "unsendable": "CANNOT BE SENT"}[ki["state"]]
        lines.append("[pixin-keys] %s: %s: %s" % (p["name"], tag, ki["msg"]))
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


def has_any_key(providers):
    return any(key_info(p)["state"] != "missing" for p in providers)


def stale_plan(providers, previous, now=None, boot=None):
    """What to do: ("full", why), ("partial", [provider names]) or None when nothing is due. A full probe still
    skips every provider that is backing off (see probe_provider)."""
    now = now or time.time()
    boot = boot if boot is not None else boot_id()
    if not previous:
        return ("full", "no models.json yet")
    if previous.get("probe_version") != PROBE_VERSION:
        return ("full", "probe logic changed (v%s -> v%d)" % (previous.get("probe_version"), PROBE_VERSION))
    if now - previous.get("probed_at", 0) >= REPROBE_SECONDS:
        return ("full", "older than 6 hours")
    configured = sorted(p["name"] for p in providers if key_info(p)["state"] != "missing")
    if configured != sorted(previous.get("configured", [])):
        return ("full", "the set of keys changed")
    due = []
    for st in previous.get("providers", []):
        if st["name"] not in configured:
            continue
        if st.get("retryAt") and st["retryAt"] <= now:
            due.append(st["name"])
        elif is_key_error(st) and st.get("boot") != boot:
            due.append(st["name"])          # a key error gets one fresh try after each container start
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
        "configured": sorted(p["name"] for p in providers if key_info(p)["state"] != "missing"),
        "providers": statuses,
        "selection": choose(statuses),
    }


def write_result(result):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = models_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    os.replace(tmp, models_path())


def retry_missing(providers, previous):
    """PIXIN_RUN_ONCE=probe: test again the configured providers that are NOT in the model chain, now, ignoring their backoff
    timers (the daily call budget and the key checks still apply). Everything else stays as it is."""
    if not previous or not previous.get("selection"):
        print("[pixin-probe] retry-missing: no model chain yet; running a full probe instead", flush=True)
        result = run_probe()
    else:
        sel = previous["selection"]
        in_chain = {sel["primary"]["provider"]} | {f["provider"] for f in sel["fallbacks"]}
        configured = {p["name"] for p in providers if key_info(p)["state"] != "missing"}
        missing = sorted(configured - in_chain)
        if not missing:
            print("[pixin-probe] retry-missing: every provider that has a key is already in the chain (%s); nothing to retry" % ", ".join(sorted(in_chain)), flush=True)
            return 0
        print("[pixin-probe] retry-missing: testing again the providers that are not in the chain: %s (backoff timers ignored; daily budgets still apply)"
              % ", ".join(missing), flush=True)
        prev = dict(previous)
        prev["providers"] = [dict(st, retryAt=0, skipped=False) if st["name"] in missing else st for st in previous.get("providers", [])]
        result = run_probe(only=missing, previous=prev)
    write_result(result)
    report(result, ledger_calls=ledger_snapshot(), budgets={p["name"]: daily_budget(p) for p in providers})
    print_chain(providers)
    return 0


def print_chain(providers):
    """The in/out report with the reasons (chain_report.py), after every real probe."""
    try:
        import chain_report
        for line in chain_report.lines(read_previous(), providers, ledger=ledger_snapshot(), budgets={p["name"]: daily_budget(p) for p in providers}):
            print(line, flush=True)
    except Exception as err:  # a report must never break the probe
        print("[pixin-chain] chain report failed: %s" % type(err).__name__, flush=True)


def main(argv):
    providers = load_providers()
    if "--check-keys" in argv:
        key_report(providers)
        return 0
    force = "--force" in argv
    previous = read_previous()
    if "--retry-missing" in argv:
        return retry_missing(providers, previous)
    plan = ("full", "forced") if force else stale_plan(providers, previous)
    if plan is None:
        return 0            # nothing due: stay silent (this runs every minute)
    if not has_any_key(providers):
        print("[pixin-probe] no provider key is set; Pixin has no model until one is added", flush=True)
        write_result({"probe_version": PROBE_VERSION, "probed_at": int(time.time()), "configured": [],
                      "providers": [], "selection": None})
        return 0
    if plan[0] == "full":
        print("[pixin-probe] probing all providers (%s); providers that are backing off are skipped" % plan[1], flush=True)
        result = run_probe()
    else:
        print("[pixin-probe] probing %s (retry time reached, or a rejected key gets a fresh try after a restart)"
              % ", ".join(plan[1]), flush=True)
        result = run_probe(only=plan[1], previous=previous)
    write_result(result)
    report(result, ledger_calls=ledger_snapshot(), budgets={p["name"]: daily_budget(p) for p in providers})
    print_chain(providers)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
