"""A lean language-model client for the night jobs (NOT the agent's 5,700-token chat prompt): the same free model chain Pixin uses in chat, in the same
order, with a separate daily call budget per provider. The checker is asked on a DIFFERENT provider than the writer when one is available.
Standard library only. Never prints a key."""
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import probe_models  # noqa: E402  (the chain on the volume, key handling, the shared daily call ledger)
import voice_check  # noqa: E402  (provider addresses and keys, exactly as the chat uses them)

NIGHT_BUDGET = int(os.environ.get("PIXIN_NIGHT_DAILY_CALLS", "30") or 30)     # calls per provider per UTC day, counted in the probe's ledger as night:<provider>
TIMEOUT = 60                                                                   # seconds to wait for one answer
LONG_CHARS = int(os.environ.get("PIXIN_LLM_LONG_CHARS", "8000") or 8000)       # a prompt longer than this (an AMA transcript part, an article) is a "long" one ...
LONG_TIMEOUT = int(os.environ.get("PIXIN_LLM_LONG_TIMEOUT", "35") or 35)       # ... and a model that has not answered in this many seconds is given up on (the next one is faster than waiting)
SLOW_MINUTES = int(os.environ.get("PIXIN_LLM_SKIP_MINUTES", "30") or 30)       # a provider that TIMED OUT is not asked again for this long (until then the others go first)
MAX_WAIT = 25.0
_slow = {}                                                                     # provider -> the time until which it is skipped because it timed out
_clock = time.time


class LLMUnavailable(Exception):
    pass


def chain():
    return voice_check.chain()


def roles():
    """The per-role lists the probe wrote (models.json selection.roles), or {} (then every role uses the chat chain)."""
    sel = ((voice_check.load_json(os.path.join(probe_models.DATA_DIR, "models.json")) or {}).get("selection")) or {}
    return sel.get("roles") or {}


def out_now():
    """Providers that are OUT right now by the probe's latest results (also for a role list written before they went out)."""
    data = voice_check.load_json(os.path.join(probe_models.DATA_DIR, "models.json")) or {}
    try:
        return probe_models.out_providers(data.get("providers") or [], {c[0] for c in chain()})
    except Exception:
        return set()


def role_chain(role, prompt_chars=0, spread=None):
    """[(provider, model)] for a job: "writer" (posts), "checker" (the second reader: strong models only), "reader" (the AMA transcript parts: spread over the providers with the biggest
    free allowance; `spread` is the part number, so part 1 starts on the first provider, part 2 on the second ...). A long prompt leaves out the families in roles.long_exclude (Llama)
    unless nothing else is left."""
    rl = roles()
    gone = out_now()
    lst = [(e["provider"], e["model"]) for e in (rl.get(role or "writer") or []) if e["provider"] not in gone and e["provider"] != "gemini"]
    if not lst:
        return [m for m in chain() if m[0] not in gone and m[0] != "gemini"] or [m for m in chain() if m[0] != "gemini"]
    if prompt_chars > LONG_CHARS and rl.get("long_exclude"):
        kept = [m for m in lst if not any(re.search(p, m[1], re.I) for p in rl["long_exclude"])]
        lst = kept or lst
    if role == "reader" and spread is not None:
        n = max(1, int(rl.get("reader_spread") or 2))
        top = list(dict.fromkeys(p for p, _ in lst))[:n]
        if len(top) > 1:
            first = top[spread % len(top)]
            lst = [m for m in lst if m[0] == first] + [m for m in lst if m[0] != first]
    return lst


def strip_think(text):
    return re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.I).strip()


class Empty(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def _save_slow():
    """The providers that are being skipped, in a small file on the volume (Pixin's status tool shows it). Never raises."""
    try:
        os.makedirs(probe_models.DATA_DIR, exist_ok=True)
        with open(os.path.join(probe_models.DATA_DIR, "llm-slow.json"), "w", encoding="utf-8") as fh:
            json.dump({p: u for p, u in _slow.items() if u > _clock()}, fh)
    except Exception:
        pass


def timeout_for(chars):
    """How long to wait for an answer to a prompt of this many characters."""
    return LONG_TIMEOUT if chars > LONG_CHARS else TIMEOUT


def is_timeout(err):
    return (isinstance(err, (socket.timeout, TimeoutError)) or isinstance(getattr(err, "reason", None), (socket.timeout, TimeoutError)) or "timed out" in str(err).lower())


def _post(info, model, messages, max_tokens, temperature, timeout=None):
    """One chat call with the probe's own client headers and max_tokens. Raises Empty(why) when the text is empty, so the log says WHY."""
    body = json.dumps({"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}).encode()
    headers = probe_models.client_headers()
    headers.update({"Authorization": "Bearer " + info["key"], "Content-Type": "application/json"})
    req = urllib.request.Request(info["base"] + "/chat/completions", data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    choice = ((data.get("choices") or [{}])[0] if isinstance(data, dict) else {}) or {}
    msg = (choice.get("message") or {}) if isinstance(choice, dict) else {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
    text = strip_think(content if isinstance(content, str) else "")
    if not text:
        thought = any(isinstance(msg.get(k), str) and msg.get(k).strip() for k in ("reasoning_content", "reasoning"))
        raise Empty("finish_reason=%s, content %s%s" % (choice.get("finish_reason"), "empty" if isinstance(content, str) else "missing",
                                                      ", only reasoning text: the token limit went on thinking" if thought else ""))
    return text


def wait_for_chain(sleep=time.sleep, tries=4):
    """The night engine can start before the probe has written models.json. Wait a moment and read again."""
    for i in range(max(1, tries)):
        if chain() or any((roles() or {}).get(r) for r in ("writer", "checker", "reader", "chat")):
            return True
        if i + 1 < tries:
            sleep(2)
    return bool(chain())


def complete(system, user, avoid=None, max_tokens=700, temperature=0.4, sleep=time.sleep, log=None, strict=False, role=None, spread=None):
    """-> {"text", "provider", "model", "same_provider": bool}. Tries the chain from the top; skips `avoid` first (the writer's provider, for the checker)
    and only falls back to it when nothing else answers. A per-minute 429 is waited out once, a daily 429, an error or an empty answer moves to the next model.
    A provider that TIMES OUT (a very long prompt can make a free model hang) is not asked again for SLOW_MINUTES: the others go first, and it is only tried
    again, as a last resort, when nothing else answered. A long prompt gets the shorter LONG_TIMEOUT."""
    log = log or (lambda m: None)
    wait_for_chain(sleep)
    order = role_chain(role, len(system or "") + len(user or ""), spread)
    pref = [m for m in order if m[0] != avoid] + ([] if strict else [m for m in order if m[0] == avoid])      # strict: NEVER the avoided provider (the fact-checker)
    if not pref and strict:
        # One live provider, or the others are out: still check the draft rather than drop a sourced post.
        pref = list(order) or [m for m in chain() if m[0] != "gemini"]
        if pref:
            log("checker: no other provider is free, using %s" % pref[0][0])
    if not pref:
        wait_for_chain(sleep)
        order = role_chain(role, len(system or "") + len(user or ""), spread)
        pref = [m for m in order if m[0] != avoid] + [m for m in order if m[0] == avoid]
    if not pref:
        raise LLMUnavailable("no model chain yet (models.json has no selection)")
    why = []
    wait_s = timeout_for(len(system or "") + len(user or ""))

    def try_provider(provider, model):
        info = voice_check.provider_info(provider)
        if provider == "openrouter" and not str(model).endswith(":free"):
            why.append("%s: not a :free model" % provider)
            return None
        if info and info.get("missingEnv"):
            why.append("%s: %s not set" % (provider, ", ".join(info["missingEnv"])))
            return None
        if not info or not info["key"]:
            why.append("%s: no key" % provider)
            return None
        ledger = "night:" + provider
        if probe_models.ledger_used(ledger) >= NIGHT_BUDGET:
            why.append("%s: night budget used up" % provider)
            return None
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        tokens = max_tokens
        for attempt in (1, 2, 3):
            probe_models.ledger_add(ledger)
            try:
                text = _post(info, model, msgs, tokens, temperature, wait_s)
            except Empty as err:
                if attempt < 3:
                    # a model that thinks first can spend the whole limit on thinking: ask again with room, and with everything in the one user
                    # message, which is what the probe sends
                    tokens = max(tokens * 3, 1500)
                    msgs = [{"role": "user", "content": system + "\n\n" + user}]
                    continue
                why.append("%s/%s: empty answer (%s)" % (provider, model, err.why))
                log(why[-1])
                return None
            except urllib.error.HTTPError as err:
                detail = err.read(400).decode("utf-8", "replace").replace(info["key"], "[key]")
                if err.code == 429 and attempt == 1 and not voice_check.DAILY_RE.search(detail):
                    wait = voice_check.retry_wait(err.headers, detail)
                    sleep(min(max((wait if wait is not None else 10.0) + 1.0, 2.0), MAX_WAIT))
                    continue
                why.append("%s/%s: HTTP %d %s" % (provider, model, err.code, " ".join(detail.split())[:100]))
                log(why[-1])
                return None
            except (urllib.error.URLError, OSError, ValueError) as err:
                if is_timeout(err):
                    _slow[provider] = _clock() + SLOW_MINUTES * 60
                    _save_slow()
                    why.append("%s/%s: no answer in %d s (timed out): not asked again for %d min" % (provider, model, wait_s, SLOW_MINUTES))
                else:
                    why.append("%s/%s: %s" % (provider, model, type(err).__name__))
                log(why[-1])
                return None
            if why:
                log("answered by %s/%s after: %s" % (provider, model, "; ".join(why)))
            return {"text": text.strip(), "provider": provider, "model": model, "same_provider": provider == avoid}
        return None
    late = []
    for provider, model in pref:
        if _slow.get(provider, 0) > _clock():
            late.append((provider, model))                                          # timed out a moment ago: the others first
            continue
        res = try_provider(provider, model)
        if res:
            return res
    for provider, model in late:                                                    # nothing else answered: the slow one is better than nothing
        why.append("%s: tried last (it timed out earlier)" % provider)
        res = try_provider(provider, model)
        if res:
            return res
    raise LLMUnavailable("no model could answer (%s)" % "; ".join(why)[:300])
