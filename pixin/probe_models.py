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
import hashlib
import hmac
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
PROBE_VERSION = 6          # bump when the probe logic changes: an older models.json then counts as stale
REPROBE_SECONDS = 6 * 3600
MIN_BACKOFF = 6 * 3600     # never probe the same provider more than once in this time after a problem
DAILY_CALLS_DEFAULT = 15
NOT_SERVED_TTL = 7 * 24 * 3600   # a model the provider does not serve is not tried again for a week (the skip list)
CARRY_TTL = 3 * 24 * 3600        # a model that worked is kept in the chain for 3 days even if a pass cannot re-test it
FULL_RETEST_S = 24 * 3600        # a known-good model is re-checked with ONE call per pass; its full test is repeated daily
SITE_MAX_AGE_S = 8 * 3600        # the website's probe result is used when it is younger than this
SKIP_ERRORS = ("not-served", "wrong-api", "refused", "plan-gated")   # remembered failures: rechecked weekly, not every pass
PUBLISHER_REFUSALS = 2           # this many refused (plan-gated) models of one publisher: all that publisher's models are skipped for a week
ENOUGH_DEFAULT = 2               # usable models per provider after which new ones are not explored (budget)
SKIP_STREAK = 4                  # this many remembered failures in a row stop the exploring for this pass
EXPLORE_DAYS_DEFAULT = 7         # new candidates are tried at most once a week per provider; every pass only confirms the known-good list
CHAIN_MAX_DEFAULT = 8            # models in the chain (primary + fallbacks)
HARD_CHECKS = 6
MIN_HARD_SCORE = 5
MAX_FALLBACKS = 7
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
        errs = j.get("errors")
        if not msg and isinstance(errs, list) and errs and isinstance(errs[0], dict):     # Cloudflare: {"errors":[{"code":5035,"message":"..."}]}
            m0 = errs[0].get("message")
            if isinstance(m0, str) and m0:
                msg = ("%s: %s" % (errs[0]["code"], m0)) if errs[0].get("code") else m0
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


def key_fingerprint(raw):
    """The SHORT fingerprint printed in logs: the first 6 hex characters of the key's SHA-256 (the website prints the same one at startup,
    so the two can be compared by eye). It cannot be turned back into the key. Leading/trailing spaces are not part of the key."""
    return hashlib.sha256(str(raw).strip().encode("utf-8")).hexdigest()[:6]


def key_fp_hmac(token, raw):
    """The longer KEYED fingerprint the wiki door reports for the website's key: HMAC-SHA256(door token, key) cut to 12 hex characters.
    Only a holder of the door token can compute or compare it."""
    return hmac.new(str(token).encode("utf-8"), str(raw).strip().encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def key_info(p):
    """What we know about the key variable WITHOUT any network call. state: ok | missing | unsendable.
    'ok' only means 'there is a value we can send'; the provider decides whether it is a good key. The raw value is used
    exactly as the agent will use it."""
    if p.get("missingEnv"):
        return {"state": "missing", "var": p.get("keyEnv"), "key": None, "notes": [],
                "msg": "%s is not set (%s needs it for its address)" % (", ".join(p["missingEnv"]), p.get("name"))}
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
    fp = key_fingerprint(raw)
    msg = "%s is set (%d characters, fingerprint %s)" % (var, len(raw), fp)
    if notes:
        msg += "; note: it " + "; it ".join(notes) + ". It will still be tried: the provider's answer decides"
    return {"state": "ok", "var": var, "key": raw, "notes": notes, "msg": msg, "fp": fp}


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


def http_json(url, headers, body, key, timeout=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout or timeout_s()) as resp:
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


WRONG_API_RE = re.compile(r"interactions api|only support[s]? .{0,40}api|use the .{0,40}api instead|not supported (?:for|in|by) "
                          r"(?:generatecontent|this (?:api|endpoint|method))|unsupported (?:api|endpoint)", re.I)


PLAN_GATED_RE = re.compile(r"\b5035\b|workers (?:free|paid) plan|requires? (?:a )?(?:workers )?paid|(?:free|paid) plan", re.I)


def plan_gated(err):
    """The model exists but this FREE plan may not use it (Cloudflare: HTTP 403, error 5035, "not available on the Workers Free plan")."""
    return bool(err is not None and err.cls in ("http-4xx", "http-auth") and err.detail and PLAN_GATED_RE.search(err.detail))


def publisher_of(mid):
    """'@cf/meta/llama-3.1-8b-instruct' -> 'meta'; 'meta/llama-3' -> 'meta'; a bare id -> None."""
    parts = str(mid).split("/")
    if parts and parts[0].startswith("@") and len(parts) >= 3:
        return parts[1]
    return parts[0] if len(parts) >= 2 else None


def wrong_api(err):
    """The model exists but needs a different API ("only support the Interactions API"): chat completions will never work."""
    return bool(err is not None and err.cls in ("http-4xx", "http-auth") and err.detail and WRONG_API_RE.search(err.detail))


def model_error_class(err, easy=False):
    """The class stored for a failed call on one model. not-served / wrong-api / refused go on the weekly skip list."""
    if plan_gated(err):
        return "plan-gated"
    if not_served(err):
        return "not-served"
    if wrong_api(err):
        return "wrong-api"
    if easy and err.cls == "http-4xx" and err.code in (400, 422):
        return "refused"                      # a plain chat prompt is refused outright: the model cannot be used this way
    return err.cls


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
    url = p.get("modelsUrl") or (base + ("/models?pageSize=200" if p["kind"] == "gemini" else "/models"))
    body = http_json(url, auth_headers(p, key), None, key)
    out = []
    fmt = p.get("modelsFormat")
    if fmt == "cloudflare":        # {"result": [{"name": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", ...}]}
        for m in (body.get("result") if isinstance(body, dict) else None) or []:
            mid = (m.get("name") or m.get("id")) if isinstance(m, dict) else None
            if isinstance(mid, str) and mid:
                out.append({"id": mid, "contextLen": None})
        return out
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
    ranked = rank_candidates(lst, bool(p.get("freeOnly")))
    if p.get("smallFirst"):                       # Cloudflare: the big new models are the ones the free plan refuses; smaller ones first
        ranked.sort(key=lambda m: (size_billions(m["id"]) or 10 ** 6))
    pref = compile_all(p.get("prefer"))
    if pref:                                      # for example Gemini: flash-lite, then flash, then the rest (each group keeps its order)
        def group(m):
            for i, r in enumerate(pref):
                if r.search(m["id"]):
                    return i
            return len(pref)
        ranked.sort(key=group)
    return ranked[: int(p.get("maxCandidates") or max_default)]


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
import chain_roles  # noqa: E402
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


def run_tool_test(p, key, r, stop_provider):
    """One tool-calling test with Pixin's real tools (the caller has already spent the call). Fills r; True = stop the provider."""
    val, _, terr = timed(lambda: chat(p, key, r["model"], TOOL_PROMPT, 512, tools=TOOLS))
    if terr is None:
        names = val["tool_calls"]
        r["toolTested"] = True
        r["toolOk"] = EXPECTED_TOOL in names or any(n.endswith(EXPECTED_TOOL) for n in names)
        if any(n not in TOOL_NAMES and not n.endswith(EXPECTED_TOOL) for n in names):
            r["toolInvented"] = True
            r["toolOk"] = False
            r["detail"] = "invented tool name(s): " + ", ".join(sorted(set(names))[:3])
            r["error"] = "invents-tool-names"
        return False
    if terr.cls == "http-429" and not model_level_429(terr):
        stop_provider(terr, "http-429")
        return True
    if terr.cls == "http-4xx" and BAD_TOOL_RE.search(terr.detail or ""):
        r["toolTested"] = True                         # the provider itself rejected an invented tool name
        r["toolOk"] = False
        r["toolInvented"] = True
        r["detail"] = terr.detail
        r["error"] = "invents-tool-names"
        return False
    cls = model_error_class(terr, easy=True)
    if cls in SKIP_ERRORS:                             # not served / needs another API: remembered for a week
        r["error"] = cls
        if terr.detail:
            r["detail"] = terr.detail
    return False


def site_candidates(site, eligible, prev_by_model, limit, only_known=False):
    """The website's models that passed its canaries and that Pixin may use, best first (models Pixin already knows work first).
    only_known: just the models Pixin already knows are good (a normal pass; new ones only when exploring)."""
    out = [r for r in site.get("results", []) if r.get("easy_ok") and r.get("model") in eligible]
    if only_known:
        out = [r for r in out if (prev_by_model.get(r["model"]) or {}).get("tier") is not None]

    def key(r):
        prev = prev_by_model.get(r["model"])
        known = bool(prev and prev.get("tier") is not None)
        return (not known, not r.get("hard_full"), -(r.get("hard_score") or 0), r.get("hard_ms") or r.get("easy_ms") or 0)
    out.sort(key=key)
    return out[:limit]


def site_result(p, sm, prev_r, now):
    """A Pixin result built from the website's: its canary answers are reused, Pixin's own tool test is added on top."""
    r = empty_result(p["name"], p["kind"], sm["model"], now)
    r.update(easyOk=True, easyMs=int(sm.get("easy_ms") or 0), hardTested=bool(sm.get("hard_tested")), hardScore=int(sm.get("hard_score") or 0),
             hardOk=bool(sm.get("hard_ok")), hardFull=bool(sm.get("hard_full")), hardMs=int(sm.get("hard_ms") or 0), source="site", fullAt=int(now))
    if r["hardTested"] and not r["hardOk"]:
        r["error"] = "weak-answer"
    if prev_r and prev_r.get("toolTested") and now - prev_r.get("toolAt", 0) < FULL_RETEST_S:
        for k in ("toolTested", "toolOk", "toolInvented", "toolAt", "detail"):
            if k in prev_r:
                r[k] = prev_r[k]
        if prev_r.get("error") == "invents-tool-names":
            r["error"] = "invents-tool-names"
    return r


def fetch_site_probe(now=None, client=None, providers=None):
    """The website's own probe result through the wiki door (read-only: names and pass/fail only). Returns
    ({provider name: {"results", "retry_at_s", "finished_at_s"}}, None) or (None, why). A provider's result is used ONLY when the website
    uses the same key as Pixin (the door's keyed fingerprint equals the one computed here from Pixin's own key); a different key, or a site
    that does not report one, means Pixin tests that provider himself. The reasons are in self-describing lines in out["_notes"]."""
    now = now or time.time()
    if os.environ.get("PIXIN_PROBE_USE_SITE", "1").strip() == "0":
        return None, "switched off (PIXIN_PROBE_USE_SITE=0)"
    try:
        if client is None:
            import door_client
            client = door_client.DoorClient(timeout=15)
        if not client.token:
            return None, "PIXIN_WIKI_TOKEN is not set"
        data = client.llm_probe()
    except Exception as err:  # the door being unreachable must never stop Pixin from testing the models himself
        return None, "the wiki door answered: %s" % str(err)[:120]
    if not isinstance(data, dict) or not data.get("available"):
        return None, "the website's probe is not available on the site (%s)" % str((data or {}).get("reason") or "no reason given")[:100]
    age = data.get("age_s")
    if not data.get("finished_at") or not isinstance(age, (int, float)):
        return None, "the website has not finished a probe yet"
    if age > SITE_MAX_AGE_S:
        return None, "the website's probe result is %d hours old (limit %d)" % (age // 3600, SITE_MAX_AGE_S // 3600)
    finished = now - age
    out = {}
    notes = []
    by_name = {x["name"]: x for x in (providers or [])}
    for sp in data.get("providers") or []:
        if not isinstance(sp, dict) or not sp.get("name") or not sp.get("configured"):
            continue
        mine_p = by_name.get(sp["name"])
        if not provider_used(mine_p or {"name": sp["name"]}):
            continue                                    # Gemini is never probed, even from the website's saved result
        mine = key_info(mine_p) if mine_p else None
        if mine is None or mine["state"] != "ok":
            continue                                    # Pixin has no key for this provider: nothing to compare, nothing to test
        theirs = sp.get("key_fp")
        if not theirs:
            notes.append("%s: the website's door does not report which key it uses (an older site): Pixin tests it himself (his key fingerprint %s)" % (sp["name"], mine["fp"]))
            continue
        if not hmac.compare_digest(str(theirs), key_fp_hmac(client.token, mine["key"])):
            notes.append("%s: the website uses a DIFFERENT key from Pixin's (his key fingerprint %s): its probe result does not apply, Pixin tests it himself" % (sp["name"], mine["fp"]))
            continue
        retry = 0
        if sp.get("retry_at"):
            try:
                retry = time.mktime(time.strptime(sp["retry_at"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
            except (ValueError, TypeError):
                retry = 0
        out[sp["name"]] = {"results": [r for r in sp.get("results") or [] if isinstance(r, dict) and r.get("model")],
                           "retry_at_s": retry, "finished_at_s": finished, "error": sp.get("error")}
    out["_notes"] = notes
    return out, None


def probe_provider(p, previous, now=None, boot=None, ledger=True, site=None, explore=False):
    """Test one provider. Never raises. Gentle by construction: key check first (no calls for a bad key), backoff
    respected, daily call budget enforced and recorded after every call. Gemini returns before any network call."""
    if not provider_used(p):
        return unused_status(p)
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

    prev_results = [r for r in (previous or {}).get("results", []) if isinstance(r, dict) and r.get("model")]
    prev_by_model = {r["model"]: r for r in prev_results}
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

    # 2b. the website already tested the same models with the same keys: if it says this provider is rate limited, do not
    #     ask it either (that is how the free quota gets burned)
    if site and site.get("retry_at_s") and site["retry_at_s"] > now and not any(r.get("easy_ok") for r in site.get("results", [])):
        return carried_status(p, previous, now, retryAt=int(site["retry_at_s"]), skipped=True,
                              note="the website's own probe says this provider is rate limited until %s; not asking it either" % utc(site["retry_at_s"]))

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
    listed_ids = {m["id"] for m in models}

    def age(r):
        return now - r.get("at", 0)

    # the skip list: models the provider does not serve for this key / that need a different API / that refused a plain chat
    # prompt, remembered for a week (a week, not a day: one test a day on each is what burned the budget)
    skip = {r["model"] for r in prev_results if r.get("error") in SKIP_ERRORS and age(r) < NOT_SERVED_TTL}
    enough = env_int("PIXIN_PROBE_ENOUGH", ENOUGH_DEFAULT)

    # the known-good list, and whether new candidates may be tried now: only when there is no known-good model at all, when the
    # owner asks (PIXIN_RUN_ONCE=probe), or when the last exploration is a week old. Every other pass only CONFIRMS the known list.
    known = sorted([r for r in prev_results if r.get("tier") is not None and r["model"] in listed_ids and r["model"] not in skip
                    and age(r) < CARRY_TTL], key=sort_key)
    last_explore = (previous or {}).get("exploredAt") or max([r.get("at", 0) for r in prev_results] or [0])
    explore_days = env_int("PIXIN_PROBE_EXPLORE_DAYS", EXPLORE_DAYS_DEFAULT)
    explore_due = bool(explore) or not known or (now - last_explore >= explore_days * 86400)
    status["exploredAt"] = int(now) if explore_due else int(last_explore)
    if not explore_due:
        status["explore"] = "confirming the known-good list only; new models are tried again after %s" % utc(last_explore + explore_days * 86400)

    # ---- the website's result: reuse it, test only what is specific to Pixin (tool calls) ----
    if site and site.get("results"):
        eligible = {m["id"] for m in pick_candidates(p, models, 10 ** 9, skip_ids=skip)}
        chosen = site_candidates(site, eligible, prev_by_model, enough + 2, only_known=not explore_due)
        if chosen:
            status["source"] = "site"
            status["siteAt"] = site.get("finished_at_s")
            for sm in chosen:
                if time.time() > deadline:
                    unfinished = "time limit of %ds for this provider reached" % provider_deadline_s()
                    break
                r = site_result(p, sm, prev_by_model.get(sm["model"]), now)
                stop = False
                if p["kind"] == "openai" and not r.get("toolTested"):
                    why = spend()
                    if why:
                        unfinished = why
                        break
                    stop = run_tool_test(p, ki["key"], r, stop_provider)
                    r["toolAt"] = int(now)
                status["results"].append(r)
                status["tested"] += 1
                if stop:
                    break
            finish_status(p, status, prev_results, set(), now, unfinished, used, skip_carry=True)
            status["note"] = ("results from the website's own probe (finished %s): Pixin tested only tool calls, %d call(s) this run"
                              % (utc(site.get("finished_at_s") or now), status["calls"])) + ((" | " + status["note"]) if status.get("note") else "")
            return status

    candidates = pick_candidates(p, models, env_int("PIXIN_PROBE_MAX_PER_PROVIDER", 8), skip_ids=skip)
    # 1. known-good first: the models that passed most recently are re-checked before anything new is tried
    known_ids = [r["model"] for r in known]
    cand_by_id = {m["id"]: m for m in candidates}
    known_models = [cand_by_id.get(mid) or {"id": mid} for mid in known_ids]
    # 2. then never-tested models; models that failed before come after, and ones that answered 429 last time LAST
    rest = [m for m in candidates if m["id"] not in known_ids]
    fresh = [m for m in rest if m["id"] not in prev_by_model]
    limited = [m for m in rest if prev_by_model.get(m["id"], {}).get("error") == "http-429"]
    seen = [m for m in rest if m not in fresh and m not in limited]
    ordered = known_models + (fresh + seen + limited if explore_due else [])
    candidate_ids = {m["id"] for m in ordered}
    streak = refusals = 0
    # publishers whose models the plan refuses: after PUBLISHER_REFUSALS refused models of one publisher, all of its models are skipped for a week
    pub_hits = {}
    for r in prev_results:
        pub = publisher_of(r["model"])
        if pub and r.get("error") == "plan-gated" and age(r) < NOT_SERVED_TTL:
            pub_hits[pub] = pub_hits.get(pub, 0) + 1
    skip_pubs = {pub for pub, n in pub_hits.items() if n >= PUBLISHER_REFUSALS}
    max_refusals = int(p.get("maxRefusals") or 0)
    quick_done = new_usable = 0                    # one cheap re-check per pass; the other known-good models are carried

    for m in ordered:
        is_known = m["id"] in known_ids
        if not is_known and new_usable >= enough:
            unfinished = None
            status["note"] = ("enough working models (%d new ones found): not trying more today, to save the daily budget" % new_usable)
            break
        if not is_known and publisher_of(m["id"]) in skip_pubs:
            continue                               # that publisher's models were refused twice: not asked again for a week
        if not is_known and max_refusals and refusals >= max_refusals:
            status["note"] = "%d models were refused by the free plan: stopping the search for today (they are remembered and skipped for a week)" % refusals
            break
        if not is_known and streak >= SKIP_STREAK:
            status["note"] = "%d models in a row were refused or not served: stopping the search for today (they are remembered and skipped for a week)" % streak
            break
        if time.time() > deadline:
            unfinished = "time limit of %ds for this provider reached" % provider_deadline_s()
            break
        pr = prev_by_model.get(m["id"])
        quick = bool(is_known and pr and pr.get("hardTested") and pr.get("fullAt", pr.get("at", 0)) and now - pr.get("fullAt", pr.get("at", 0)) < FULL_RETEST_S)
        if quick and quick_done >= 1:
            continue                               # not re-checked this pass: kept as it is (3 days), fully re-tested when its day is up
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
            r["error"] = model_error_class(err, easy=True)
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
            elif err.cls == "http-auth" and r["error"] not in SKIP_ERRORS:
                consecutive_auth += 1                    # the list worked, so the key is fine: this model refuses
                if consecutive_auth >= 3:
                    stop_provider(err, "http-auth")
                    stop = True
            else:
                consecutive_auth = 0
        if r.get("error") in SKIP_ERRORS:
            streak += 1
            refusals += 1
            if r["error"] == "plan-gated":
                pub = publisher_of(m["id"])
                if pub:
                    pub_hits[pub] = pub_hits.get(pub, 0) + 1
                    if pub_hits[pub] >= PUBLISHER_REFUSALS:
                        skip_pubs.add(pub)
        elif err is None:
            streak = 0
        if err is not None or not r["easyOk"]:
            status["results"].append(r)
            status["tested"] += 1
            if stop:
                break
            continue

        if quick:
            # a known-good model that still answers the easy canary: keep its earlier hard and tool results (one call, not three)
            for k in ("hardTested", "hardScore", "hardOk", "hardFull", "hardMs", "toolTested", "toolOk", "toolInvented", "fullAt", "toolAt", "detail"):
                if k in pr:
                    r[k] = pr[k]
            if pr.get("error") == "invents-tool-names":
                r["error"] = "invents-tool-names"
            r["quick"] = True
            quick_done += 1
            r["tier_hint"] = tier_of(r) is not None
            status["results"].append(r)
            status["tested"] += 1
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
            r["error"] = model_error_class(err)
            if err.detail:
                r["detail"] = err.detail
            if err.cls == "http-429" and not model_level_429(err):
                stop_provider(err, "http-429")
                stop = True

        # Pixin uses tools, so an openai-style model must show it can call one of HIS tools by its exact name (a weak hard-test
        # score is still worth knowing: the model may serve as a last resort)
        if not stop and p["kind"] == "openai" and err is None and not spend():
            stop = run_tool_test(p, ki["key"], r, stop_provider)
        r["fullAt"] = int(now)
        r["tier_hint"] = tier_of(r) is not None
        if not is_known and r["tier_hint"]:
            new_usable += 1
        status["results"].append(r)
        status["tested"] += 1
        if stop:
            break

    finish_status(p, status, prev_results, candidate_ids, now, unfinished, used)
    return status


def finish_status(p, status, prev_results, candidate_ids, now, unfinished, used, skip_carry=False):
    """Carry forward what this pass did not re-test, record the budget note, set the tiers."""
    done = {r["model"] for r in status["results"]}
    for old in prev_results:
        mid = old["model"]
        if mid in done or old.get("error") == "http-429":
            continue
        a = now - old.get("at", 0)
        keep = ((old.get("error") in SKIP_ERRORS and a < NOT_SERVED_TTL)                       # the skip list
                or (old.get("tier") is not None and a < CARRY_TTL)                              # a model that worked: kept for 3 days
                or (not skip_carry and (mid in candidate_ids or status.get("error") == "http-429")))
        if keep:
            status["results"].append(dict(old, carried=True))
    if unfinished and "error" not in status:
        status["note"] = unfinished + "; the rest is tested on a later pass"
        status["retryAt"] = backoff_until(now, "daily" if "daily" in unfinished else None)
    status["calls_today"] = used
    for r in status["results"]:
        r["tier"] = tier_of(r)
        r.pop("tier_hint", None)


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
    if r.get("realTested") and r.get("realOk") is False:
        return 2            # it passed the small canaries but did not answer Pixin's REAL request (about 5,900 tokens with the ten tools) in time: not a strong chat model
    if r.get("hardFull"):
        return 0
    if r.get("hardOk"):
        return 1
    return 2


def sort_key(r):
    # quality first, speed only as the tie-break (Pixin is not an interactive website)
    return (r["tier"], -r.get("hardScore", 0), r.get("hardMs") or r.get("easyMs") or 0)


def chain_max():
    return env_int("PIXIN_CHAIN_MAX", CHAIN_MAX_DEFAULT)


def speed_of(r):
    return r.get("hardMs") or r.get("easyMs") or 0


def provider_priority(providers):
    """{provider name: rank}, lowest first: the 'priority' field in providers.json, else the order of the file."""
    out = {}
    for i, p in enumerate(providers):
        pr = p.get("priority")
        out[p["name"]] = pr if isinstance(pr, (int, float)) and not isinstance(pr, bool) else 100 + i
    return out


def _brief(r):
    return {"provider": r["provider"], "model": r["model"], "tier": TIER_NAMES[r["tier"]]}


def real_failed(r):
    """It passed the small canaries but did not answer Pixin's REAL request (an error, no answer in time, invented tool names)."""
    return bool(r.get("realTested")) and r.get("realOk") is False


def _sequence(statuses, rank, exclude=(), prefer=(), max_tier=None, allow_failed=False, max_ms=None):
    """The models in the chain order: first the best usable model of each PREFERRED provider (in the order given; only one that passed: tier strong or good, not failed the real-size test),
    then the STRONG models taking turns across providers in priority order, then the fast ones (tier 1, then 2, quickest first), then the ones that invent tool names. A model that FAILED the
    real-size test is left out (allow_failed=True only when nothing else is usable). Models already tested come before models not tested yet. `exclude`: regexes on the model id (the Llama
    family in chat). `max_tier`: only models of this tier or better. `max_ms`: leave out models whose real-size answer took longer (chat)."""
    strong, fast, invented, best = {}, [], [], {}
    for st in statuses:
        usable = sorted([r for r in st["results"] if r.get("tier") is not None and not chain_roles.excluded(r["model"], exclude)
                         and (max_tier is None or r["tier"] <= max_tier) and (allow_failed or not real_failed(r))
                         and not (max_ms and r.get("realTested") and (r.get("realMs") or 0) > max_ms)],
                        key=lambda r: (0 if r.get("realOk") else 1,) + tuple(sort_key(r)))
        if not usable:
            continue
        best[st["name"]] = [r for r in usable if r["tier"] <= 1 and not real_failed(r)]
        if [r for r in usable if r["tier"] == 0]:
            strong[st["name"]] = [r for r in usable if r["tier"] == 0]
        fast += [r for r in usable if r["tier"] in (1, 2)]
        invented += [r for r in usable if r["tier"] == 3]
    seq = []
    any_real = any(r.get("realTested") for st in statuses for r in st["results"])
    for name in prefer:                                                    # the owner's order: NVIDIA's strongest first, then Gemini's best ... (only a model that PASSED the real-size test; before any test ran, the best)
        passed = [r for r in best.get(name, []) if r.get("realOk") is True or not any_real]
        if passed:
            top = passed[0]
            seq.append(top)
            if strong.get(name) and top in strong[name]:
                strong[name].remove(top)
            fast = [r for r in fast if r is not top]
            invented = [r for r in invented if r is not top]
    names = sorted(strong, key=rank)
    for tested in (True, False):                                           # strong models that passed the real-size test take their turns first, those not tested yet after them
        lists = {n: [r for r in strong[n] if bool(r.get("realOk")) == tested] for n in names}
        while any(lists[n] for n in names):
            for n in names:
                if lists[n]:
                    seq.append(lists[n].pop(0))
    seq += sorted(fast, key=lambda r: (r["tier"], 0 if r.get("realOk") else 1, speed_of(r), rank(r["provider"])))
    seq += sorted(invented, key=lambda r: (rank(r["provider"]), sort_key(r)))
    return seq


def _by_allowance(seq, providers, rank):
    """The sequence grouped by provider, the provider with the biggest free allowance first (providers.json "allowance"); within a provider the order is kept."""
    allow = {p["name"]: float(p.get("allowance") or 0) for p in providers or []}
    order = sorted({r["provider"] for r in seq}, key=lambda n: (-allow.get(n, 0), rank(n)))
    return [r for n in order for r in seq if r["provider"] == n]


REFUSED_ERRORS = ("refused", "plan-gated", "not-served", "wrong-api")


def out_providers(statuses, chat_providers=None):
    """Names of the providers that are OUT right now (what `status` reports as "OUT <name>"): a key problem, nothing usable, backing off with nothing usable, or not in the chat chain
    while it has refused models (Cloudflare's free plan refusing). The writer, checker and reader lists never use them. `chat_providers`: the providers of the chat chain (None = unknown)."""
    out = set()
    for st in statuses or []:
        results = st.get("results") or []
        usable = [r for r in results if r.get("tier") is not None and not real_failed(r)]
        refused = any(r.get("error") in REFUSED_ERRORS for r in results)
        if st.get("name") == "gemini" or st.get("keyState") in ("missing", "unsendable", "rejected", "blocked", "unused") or st.get("configured", True) is False or not usable:
            out.add(st["name"])
        elif chat_providers is not None and st["name"] not in chat_providers and refused:
            out.add(st["name"])
    return out


def provider_used(p):
    """Gemini is never called, even when GEMINI_API_KEY is set. Every other provider is used when its key is set."""
    if not isinstance(p, dict):
        return True
    if p.get("use") is False or p.get("name") == "gemini":
        return False
    return True


def _drop_gemini_entries(entries):
    return [e for e in entries or [] if not (isinstance(e, dict) and e.get("provider") == "gemini")]


def without_gemini(models):
    """A saved models.json with Gemini taken out of every chain and out of the stored probe results.
    -> (cleaned, changed). A file written before Gemini was switched off still lists it until this runs."""
    if not isinstance(models, dict):
        return models, False
    changed = False
    out = dict(models)
    providers = []
    for st in models.get("providers") or []:
        if isinstance(st, dict) and st.get("name") == "gemini":
            if st.get("results") or st.get("keyState") != "unused":
                changed = True
            providers.append({"name": "gemini", "kind": "gemini", "host": st.get("host"), "configured": bool(st.get("configured", True)),
                              "listed": 0, "tested": 0, "calls": 0, "results": [], "keyState": "unused",
                              "keyMsg": "Gemini is off. The key stays set and is never called.", "note": "not used"})
        else:
            providers.append(st)
    out["providers"] = providers
    sel = models.get("selection")
    if isinstance(sel, dict):
        primary = sel.get("primary") if isinstance(sel.get("primary"), dict) else None
        fallbacks = _drop_gemini_entries(sel.get("fallbacks"))
        if primary and primary.get("provider") == "gemini":
            changed = True
            primary = fallbacks.pop(0) if fallbacks else None
        if len(fallbacks) != len(sel.get("fallbacks") or []):
            changed = True
        roles = sel.get("roles") if isinstance(sel.get("roles"), dict) else None
        new_roles = None
        if roles:
            new_roles = {}
            for key, val in roles.items():
                if isinstance(val, list):
                    stripped = _drop_gemini_entries(val)
                    if len(stripped) != len(val):
                        changed = True
                    new_roles[key] = stripped
                else:
                    new_roles[key] = val
        if primary:
            new_sel = dict(sel, primary=primary, fallbacks=fallbacks)
            if new_roles is not None:
                new_sel["roles"] = new_roles
            out["selection"] = new_sel
        elif sel.get("primary") or sel.get("fallbacks") or (roles and any(isinstance(v, list) and v for v in roles.values())):
            changed = True
            out["selection"] = None
    conf = models.get("configured")
    if isinstance(conf, list) and "gemini" in conf:
        out["configured"] = [n for n in conf if n != "gemini"]
        changed = True
    return out, changed


def _prefs(cfg):
    """Preferred providers for a role, NVIDIA first, Gemini never."""
    raw = (cfg or {}).get("prefer")
    names = [n for n in raw if n != "gemini"] if isinstance(raw, list) else []
    return names or ["nvidia"]


def _prefer_then_allowance(seq, providers, rank, prefer):
    """Preferred providers first (NVIDIA), then the rest by free allowance. Gemini is already gone from seq."""
    allow = {p["name"]: float(p.get("allowance") or 0) for p in providers or []}
    seen = []
    for n in prefer:
        if any(r["provider"] == n for r in seq) and n not in seen:
            seen.append(n)
    rest = [n for n in sorted({r["provider"] for r in seq}, key=lambda n: (-allow.get(n, 0), rank(n))) if n not in seen]
    return [r for n in seen + rest for r in seq if r["provider"] == n]


def choose(statuses, max_fallbacks=None, priority=None, roles=None, providers=None):
    """The model chain in a FIXED order, not newest-first:
       1. the STRONG models (tier 0: 6/6 on the hard canary + tools + the real-size request): the best strong model of the first provider in the priority
          order (NVIDIA) is the primary, then the best strong model of every other provider in priority order, then the second
          best of each, and so on;
       2. then the FAST ones (tier 1 'good', then tier 2 'last resort', quickest first), across providers;
       3. models that invent tool names (tier 3) only after all of those.
    The chain is cut at PIXIN_CHAIN_MAX models (default 8). Hermes uses it from the top: on a 429 or a daily limit it moves to the
    next model, and it goes back to the top when the provider's limit resets. Returns None when nothing is usable.
    With `roles` (providers.json "roles") the CHAT chain follows the owner's list (preferred providers first, the Llama family left out) and "roles" in the result holds the lists
    for the night jobs: writer, checker, reader. Without it the result is exactly the chain above."""
    statuses = [st for st in (statuses or []) if st.get("name") != "gemini"]
    limit = (max_fallbacks + 1) if max_fallbacks is not None else chain_max()
    prio = priority or {st["name"]: i for i, st in enumerate(statuses)}
    rank = lambda name: prio.get(name, 10 ** 6)
    roles = roles or {}
    chat_cfg = roles.get("chat") or {}
    chat_prefer = _prefs(chat_cfg) if roles else []   # with no roles, the chain stays the plain priority order (Gemini is still dropped)
    note = None
    seq = _sequence(statuses, rank, exclude=chat_cfg.get("exclude") or (), prefer=chat_prefer, max_ms=chain_roles.chat_max_ms())
    if not seq:
        seq = _sequence(statuses, rank, exclude=chat_cfg.get("exclude") or (), prefer=chat_prefer)            # none is fast enough: the slow ones that passed
        note = "no model answered the real-size request within %d s" % (chain_roles.chat_max_ms() // 1000) if seq else None
    if not seq:
        seq = _sequence(statuses, rank, prefer=chat_prefer, allow_failed=True)                                   # only failed or excluded models are usable: better a slow answer than none
        note = "every usable model failed the real-size test or is of an excluded family; the least bad is used" if seq else None
    if not seq:
        return None
    out = {"primary": _brief(seq[0]), "fallbacks": [_brief(r) for r in seq[1:limit]]}
    if note:
        out["note"] = note
    if roles:
        writer_cfg, checker_cfg, reader_cfg = roles.get("writer") or {}, roles.get("checker") or {}, roles.get("reader") or {}
        gone = out_providers(statuses, {r["provider"] for r in seq})
        live = [st for st in statuses if st["name"] not in gone]
        if live:                                                                                                                    # providers that are OUT are never used by the night roles
            statuses = live
        wpref, cpref, rpref = _prefs(writer_cfg), _prefs(checker_cfg), _prefs(reader_cfg)
        writer = _sequence(statuses, rank, prefer=wpref) or _sequence(statuses, rank, prefer=wpref, allow_failed=True)
        ex = checker_cfg.get("exclude") or ()
        check_ms = chain_roles.chat_max_ms() * 2                                                                                    # a checker answer that takes longer than 30 s would time out in the night job
        checker = _sequence(statuses, rank, exclude=ex, prefer=cpref, max_tier=int(checker_cfg.get("max_tier", 0)), max_ms=check_ms)
        if len({r["provider"] for r in checker}) < 2 or len(checker) < 2:                                                          # at least 2 models on 2 providers: add the best "good" ones
            have = {(r["provider"], r["model"]) for r in checker}
            checker += [r for r in _sequence(statuses, rank, exclude=ex, prefer=cpref, max_tier=1, max_ms=check_ms) if (r["provider"], r["model"]) not in have]
        checker = checker or _sequence(statuses, rank, exclude=ex, prefer=cpref, max_tier=1) or writer
        reader = _prefer_then_allowance(_sequence(statuses, rank, exclude=reader_cfg.get("exclude") or (), prefer=rpref), providers, rank, rpref) or writer
        out["roles"] = {"chat": [_brief(r) for r in seq[:limit]], "writer": [_brief(r) for r in writer[:limit]], "checker": [_brief(r) for r in checker[:limit]],
                        "reader": [_brief(r) for r in reader[:limit + 4]], "reader_spread": int(reader_cfg.get("spread") or 2),
                        "long_exclude": list(writer_cfg.get("long_exclude") or [])}
    return out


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


def unused_status(p):
    """A provider that is recognised but never called (Gemini). No network, no model list."""
    ki = key_info(p)
    present = ki["state"] != "missing"
    return {"name": p["name"], "kind": p.get("kind"), "host": host_of(p), "configured": present, "listed": 0, "tested": 0, "calls": 0,
            "results": [], "keyState": "unused", "keyMsg": "Gemini is off. %s is %s and is never called." % (p.get("keyEnv"), "set" if present else "not set"),
            "note": "not used"}


def key_report(providers):
    """Boot-time key check: no network, no calls. Says for every provider whether its variable is present and anything
    that looks unusual. It never says a key is bad: only the provider can say that. Gemini is reported as not used, and the key value is never printed."""
    lines = []
    for p in providers:
        if not provider_used(p):
            ki = key_info(p)
            lines.append("[pixin-keys] %s: NOT USED (Gemini is off; %s is %s and is never called)" % (p["name"], p.get("keyEnv"), "set" if ki["state"] != "missing" else "not set"))
            continue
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
        out.append(expand_provider(p))
    return out


PLACEHOLDER_RE = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")


def expand_provider(p):
    """A copy of the provider entry with {NAME} in baseUrl/modelsUrl replaced by that environment variable (for example
    Cloudflare's account id). If a variable listed in extraEnv is not set the entry is marked missingEnv and key_info says so:
    the provider is then quietly skipped, like one with no key."""
    q = dict(p)
    missing = [v for v in (p.get("extraEnv") or []) if not (os.environ.get(v) or "").strip()]
    q["missingEnv"] = missing
    if not missing:
        for field in ("baseUrl", "modelsUrl"):
            if isinstance(q.get(field), str):
                q[field] = PLACEHOLDER_RE.sub(lambda m: (os.environ.get(m.group(1)) or "").strip(), q[field])
    return q


def models_path():
    return os.path.join(DATA_DIR, "models.json")


def read_previous():
    """The models.json on the volume. Gemini is removed on load, and the file is rewritten when it still listed Gemini,
    so a probe result from before Gemini was switched off cannot put it back into a chain or a boot log."""
    try:
        with open(models_path(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return None
    cleaned, changed = without_gemini(raw)
    if changed:
        try:
            write_result(cleaned)
        except OSError:
            pass
    return cleaned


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
    configured = sorted(p["name"] for p in providers if provider_used(p) and key_info(p)["state"] != "missing")
    previous_configured = sorted(n for n in (previous.get("configured") or []) if n != "gemini")
    if configured != previous_configured:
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


REAL_VERSION = 1                 # bump when the real-size request changes: every model is tested again
REAL_TTL = 24 * 3600             # a real-size result is used for a day
REAL_PER_PASS = 3                # models per provider tested per pass (the best ones first)
REAL_DAILY = 6                   # real-size requests per provider per UTC day (about 6,000 tokens each), counted as real:<provider>
REAL_FIELDS = ("realTested", "realOk", "realMs", "realAt", "realVersion", "realError")


def load_roles():
    """providers.json "roles": the owner's per-role preferences (chat / writer / checker / reader). {} when the file has none."""
    path = os.environ.get("PIXIN_PROVIDERS_FILE") or os.path.join(HERE, "providers.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            roles = json.load(fh).get("roles")
        return roles if isinstance(roles, dict) else {}
    except (OSError, ValueError):
        return {}


def merge_real(statuses, prev_by_name):
    """A result that was made fresh this pass keeps the real-size result of the same model from the earlier pass (it is repeated daily)."""
    for st in statuses:
        old = {r["model"]: r for r in (prev_by_name.get(st["name"]) or {}).get("results", []) if isinstance(r, dict)}
        for r in st.get("results", []):
            o = old.get(r["model"])
            if o and o.get("realAt") and not r.get("realAt"):
                for f in REAL_FIELDS:
                    if f in o:
                        r[f] = o[f]


def real_stage(providers, statuses, now=None, runner=None, ledger=True, log=print):
    """Test the best usable models of each provider with the REAL-SIZE request (real_test.py), at most REAL_PER_PASS per provider per pass and REAL_DAILY per day. A 429 or a key
    problem says nothing about the model, so it is not recorded. Never raises. -> how many requests were made."""
    now = now or time.time()
    import real_test
    runner = runner or real_test.run
    by_name = {p["name"]: p for p in providers}
    made = [0]

    def one(st):
        p = by_name.get(st["name"])
        if not p or not provider_used(p) or key_info(p)["state"] != "ok":
            return
        key = provider_key(p)
        todo = [r for r in sorted(st.get("results", []), key=lambda r: (r.get("tier") if r.get("tier") is not None else 9, -r.get("hardScore", 0)))
                if r.get("tier") in (0, 1, 2) and not r.get("toolInvented")
                and (not r.get("realAt") or r.get("realVersion") != REAL_VERSION or now - r["realAt"] > REAL_TTL)][:env_int("PIXIN_REAL_TESTS_PER_PROVIDER", REAL_PER_PASS)]
        for r in todo:
            ledger_name = "real:" + p["name"]
            if ledger and ledger_used(ledger_name, now) >= env_int("PIXIN_REAL_DAILY_CALLS", REAL_DAILY):
                log("[pixin-probe] real-size test: %s has used its %d requests for today" % (p["name"], env_int("PIXIN_REAL_DAILY_CALLS", REAL_DAILY)))
                return
            if ledger:
                ledger_add(ledger_name, now)
            res = runner(p, key, r["model"])
            made[0] += 1
            if res.get("error") in ("http-429", "http-auth", "http-blocked", "unsendable", "network"):
                log("[pixin-probe] real-size test of %s/%s says nothing (%s); not recorded" % (p["name"], r["model"], res["error"]))
                if res.get("error") == "http-429":
                    return
                continue
            r.update(realTested=True, realOk=bool(res["ok"]), realMs=int(res.get("ms") or 0), realAt=int(now), realVersion=REAL_VERSION, realError=res.get("error"))
            r["tier"] = tier_of(r)
            log("[pixin-probe] real-size test %s/%s: %s in %.1f s%s" % (p["name"], r["model"], "answered" if res["ok"] else "FAILED", (res.get("ms") or 0) / 1000.0,
                                                                          (" (" + str(res.get("error")) + ")") if res.get("error") else ""))
    with ThreadPoolExecutor(max_workers=max(1, len(statuses))) as ex:
        list(ex.map(lambda st: one(st), statuses))
    return made[0]


def run_probe(only=None, previous=None, now=None, explore=False, real=True):
    now = now or time.time()
    providers = load_providers()
    if previous is None:
        previous = read_previous()
    prev_by_name = {p["name"]: p for p in (previous or {}).get("providers", [])}
    todo = [p for p in providers if (only is None or p["name"] in only) and provider_used(p)]
    site_all, site_why = fetch_site_probe(now, providers=providers)
    if site_all is None:
        print("[pixin-probe] the website's probe result is not used: %s; every model is tested by Pixin himself" % site_why, flush=True)
    else:
        for note in site_all.pop("_notes", []):
            print("[pixin-probe] " + note, flush=True)
        same = sorted(n for n, v in site_all.items() if v["results"])
        print("[pixin-probe] using the website's own probe result (the SAME key, checked by fingerprint; read-only through the wiki door) for: %s; Pixin tests only tool calls there"
              % (", ".join(same) or "no provider"), flush=True)
    with ThreadPoolExecutor(max_workers=max(1, len(todo))) as ex:
        fresh = list(ex.map(lambda p: probe_provider(p, prev_by_name.get(p["name"]), now, site=(site_all or {}).get(p["name"]), explore=explore), todo))
    by_name = {st["name"]: st for st in fresh}
    statuses = []
    for p in providers:
        if not provider_used(p):
            statuses.append(unused_status(p))
            continue
        if p["name"] in by_name:
            statuses.append(by_name[p["name"]])
        elif p["name"] in prev_by_name:
            statuses.append(prev_by_name[p["name"]])
    merge_real(statuses, prev_by_name)
    for st in statuses:
        for r in st.get("results", []):
            r["tier"] = tier_of(r)
    if real and os.environ.get("PIXIN_REAL_TEST", "on").strip().lower() not in ("off", "0", "no"):
        try:
            real_stage(providers, statuses, now)
        except Exception as err:                                           # the real-size test must never break the probe
            print("[pixin-probe] real-size test failed: %s %s" % (type(err).__name__, str(err)[:100]), flush=True)
    return {
        "probe_version": PROBE_VERSION,
        "probed_at": int(now) if only is None else int((previous or {}).get("probed_at", now)),
        "configured": sorted(p["name"] for p in providers if provider_used(p) and key_info(p)["state"] != "missing"),
        "providers": statuses,
        "selection": choose(statuses, priority=provider_priority(providers), roles=load_roles(), providers=providers),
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
        configured = {p["name"] for p in providers if provider_used(p) and key_info(p)["state"] != "missing"}
        in_chain = {n for n in in_chain if n != "gemini"}
        missing = sorted(configured - in_chain)
        if not missing:
            print("[pixin-probe] retry-missing: every provider that has a key is already in the chain (%s); nothing to retry" % ", ".join(sorted(in_chain)), flush=True)
            return 0
        print("[pixin-probe] retry-missing: testing again the providers that are not in the chain: %s (backoff timers ignored; daily budgets still apply)"
              % ", ".join(missing), flush=True)
        prev = dict(previous)
        prev["providers"] = [dict(st, retryAt=0, skipped=False) if st["name"] in missing else st for st in previous.get("providers", [])]
        result = run_probe(only=missing, previous=prev, explore=True)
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
