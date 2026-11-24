"""The model chain by role, and the "this model does not answer" marks. Standard library only; used by the probe, the config writer, the night engine and the chat plugin.

Roles (providers.json "roles"): chat (what Hermes answers you with), writer (night posts), checker (the second reader: a strong model on a DIFFERENT provider than the writer),
reader (the AMA transcript parts, spread over the providers with the biggest free allowance).
Marks: a model that does not answer within PIXIN_CHAT_STALE_SECONDS in the chat is written to chat-slow.json by the pixin-chain plugin; for PIXIN_CHAT_DEMOTE_MINUTES (30) it is
moved to the end of the chain (the config writer re-applies the config within a minute) and then comes back."""
import json
import os
import re
import time

CHAT_STALE_DEFAULT = 45
DEMOTE_MINUTES_DEFAULT = 30
SLOW_FILE = "chat-slow.json"
LLAMA = r"llama"


def _int_env(name, default):
    try:
        n = int(os.environ.get(name, ""))
        return n if n > 0 else default
    except ValueError:
        return default


def chat_stale_seconds():
    """How long the chat waits for ONE answer before it gives up on that model (also the limit of the probe's real-size test)."""
    return _int_env("PIXIN_CHAT_STALE_SECONDS", CHAT_STALE_DEFAULT)


CHAT_MAX_SECONDS_DEFAULT = 15


def chat_max_ms():
    """A model whose real-size answer took longer than this is not in the CHAT list (PIXIN_CHAT_MAX_SECONDS, default 15)."""
    return _int_env("PIXIN_CHAT_MAX_SECONDS", CHAT_MAX_SECONDS_DEFAULT) * 1000


def demote_minutes():
    return _int_env("PIXIN_CHAT_DEMOTE_MINUTES", DEMOTE_MINUTES_DEFAULT)


def data_dir():
    return os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")


def mark_key(provider, model):
    return "%s|%s" % (provider, model)


def read_marks(now=None, path=None):
    """{ "provider|model": until (unix time) } for the marks that have not run out."""
    now = time.time() if now is None else now
    try:
        with open(path or os.path.join(data_dir(), SLOW_FILE), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in (raw or {}).items() if isinstance(v, (int, float)) and v > now} if isinstance(raw, dict) else {}


def write_mark(provider, model, now=None, path=None, minutes=None):
    """Demote this model for `minutes`. Never raises (it runs inside the chat)."""
    try:
        now = time.time() if now is None else now
        path = path or os.path.join(data_dir(), SLOW_FILE)
        marks = read_marks(now, path)
        marks[mark_key(provider, model)] = now + 60 * (minutes or demote_minutes())
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(marks, fh)
        os.replace(path + ".tmp", path)
        return True
    except Exception:
        return False


def excluded(model_id, patterns):
    return any(re.search(p, str(model_id or ""), re.I) for p in (patterns or []))


def demote(entries, marks, name_of):
    """The chain with the marked models moved to the END (their order kept): a stable partition. entries: [{"provider","model",...}]; name_of(entry) -> the key's provider part."""
    ok = [e for e in entries if mark_key(name_of(e), e["model"]) not in marks]
    slow = [e for e in entries if mark_key(name_of(e), e["model"]) in marks]
    return ok + slow


def is_timeout(error_type, message, status_code):
    """Did this API error look like a model that does not answer (a timeout, a stalled stream, a gateway or server failure)? A 429 (limit) or a 4xx is not: Hermes already handles those."""
    text = ("%s %s" % (error_type or "", message or "")).lower()
    if status_code in (408, 504, 524) or (isinstance(status_code, int) and 500 <= status_code < 600 and status_code != 529):
        return True
    if isinstance(status_code, int) and status_code in (429, 529) or (isinstance(status_code, int) and 400 <= status_code < 500):
        return False
    return any(w in text for w in ("timeout", "timed out", "stale", "no response", "did not answer", "stalled", "read operation", "connection error", "apiconnectionerror", "apitimeouterror"))
