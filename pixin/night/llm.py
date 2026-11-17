"""A lean language-model client for the night jobs (NOT the agent's 5,700-token chat prompt): the same free model chain Pixin uses in chat, in the same
order, with a separate daily call budget per provider. The checker is asked on a DIFFERENT provider than the writer when one is available.
Standard library only. Never prints a key."""
import json
import os
import re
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
TIMEOUT = 60
MAX_WAIT = 25.0


class LLMUnavailable(Exception):
    pass


def chain():
    return voice_check.chain()


def strip_think(text):
    return re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.I).strip()


class Empty(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def _post(info, model, messages, max_tokens, temperature):
    """One chat call with the probe's own client headers and max_tokens. Raises Empty(why) when the text is empty, so the log says WHY."""
    body = json.dumps({"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}).encode()
    headers = probe_models.client_headers()
    headers.update({"Authorization": "Bearer " + info["key"], "Content-Type": "application/json"})
    req = urllib.request.Request(info["base"] + "/chat/completions", data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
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


def complete(system, user, avoid=None, max_tokens=700, temperature=0.4, sleep=time.sleep, log=None, strict=False):
    """-> {"text", "provider", "model", "same_provider": bool}. Tries the chain from the top; skips `avoid` first (the writer's provider, for the checker)
    and only falls back to it when nothing else answers. A per-minute 429 is waited out once, a daily 429, an error or an empty answer moves to the next model."""
    log = log or (lambda m: None)
    order = chain()
    pref = [m for m in order if m[0] != avoid] + ([] if strict else [m for m in order if m[0] == avoid])      # strict: NEVER the avoided provider (the fact-checker)
    if not pref:
        raise LLMUnavailable("no model chain yet (models.json has no selection)")
    why = []
    for provider, model in pref:
        info = voice_check.provider_info(provider)
        if provider == "openrouter" and not str(model).endswith(":free"):
            why.append("%s: not a :free model" % provider)
            continue
        if info and info.get("missingEnv"):
            why.append("%s: %s not set" % (provider, ", ".join(info["missingEnv"])))
            continue
        if not info or not info["key"]:
            why.append("%s: no key" % provider)
            continue
        ledger = "night:" + provider
        if probe_models.ledger_used(ledger) >= NIGHT_BUDGET:
            why.append("%s: night budget used up" % provider)
            continue
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        tokens = max_tokens
        for attempt in (1, 2, 3):
            probe_models.ledger_add(ledger)
            try:
                text = _post(info, model, msgs, tokens, temperature)
            except Empty as err:
                if attempt < 3:
                    # a model that thinks first can spend the whole limit on thinking: ask again with room, and with everything in the one user
                    # message, which is what the probe sends
                    tokens = max(tokens * 3, 1500)
                    msgs = [{"role": "user", "content": system + "\n\n" + user}]
                    continue
                why.append("%s/%s: empty answer (%s)" % (provider, model, err.why))
                log(why[-1])
                break
            except urllib.error.HTTPError as err:
                detail = err.read(400).decode("utf-8", "replace").replace(info["key"], "[key]")
                if err.code == 429 and attempt == 1 and not voice_check.DAILY_RE.search(detail):
                    wait = voice_check.retry_wait(err.headers, detail)
                    sleep(min(max((wait if wait is not None else 10.0) + 1.0, 2.0), MAX_WAIT))
                    continue
                why.append("%s/%s: HTTP %d %s" % (provider, model, err.code, " ".join(detail.split())[:100]))
                log(why[-1])
                break
            except (urllib.error.URLError, OSError, ValueError) as err:
                why.append("%s/%s: %s" % (provider, model, type(err).__name__))
                log(why[-1])
                break
            if why:
                log("answered by %s/%s after: %s" % (provider, model, "; ".join(why)))
            return {"text": text.strip(), "provider": provider, "model": model, "same_provider": provider == avoid}
    raise LLMUnavailable("no model chain yet (models.json has no selection)")
    why = []
    for provider, model in pref:
        info = voice_check.provider_info(provider)
        if provider == "openrouter" and not str(model).endswith(":free"):
            why.append("%s: not a :free model" % provider)
            continue
        if info and info.get("missingEnv"):
            why.append("%s: %s not set" % (provider, ", ".join(info["missingEnv"])))
            continue
        if not info or not info["key"]:
            why.append("%s: no key" % provider)
            continue
        ledger = "night:" + provider
        if probe_models.ledger_used(ledger) >= NIGHT_BUDGET:
            why.append("%s: night budget used up" % provider)
            continue
        for attempt in (1, 2):
            probe_models.ledger_add(ledger)
            try:
                text = _post(info, model, [{"role": "system", "content": system}, {"role": "user", "content": user}], max_tokens, temperature)
            except urllib.error.HTTPError as err:
                detail = err.read(400).decode("utf-8", "replace").replace(info["key"], "[key]")
                if err.code == 429 and attempt == 1 and not voice_check.DAILY_RE.search(detail):
                    wait = voice_check.retry_wait(err.headers, detail)
                    sleep(min(max((wait if wait is not None else 10.0) + 1.0, 2.0), MAX_WAIT))
                    continue
                why.append("%s: HTTP %d" % (provider, err.code))
                break
            except (urllib.error.URLError, OSError, ValueError) as err:
                why.append("%s: %s" % (provider, type(err).__name__))
                break
            if text.strip():
                if why:
                    log("answered by %s/%s after: %s" % (provider, model, "; ".join(why)))
                return {"text": text.strip(), "provider": provider, "model": model, "same_provider": provider == avoid}
            why.append("%s: empty answer" % provider)
            break
    raise LLMUnavailable("no model could answer (%s)" % "; ".join(why)[:300])
