"""pixin-chain: remember the chat models that do not answer.

Hermes calls an api_request_error hook for every failed model request. When the failure looks like a model that does not answer (a timeout, a stalled stream, a gateway or
server error; NOT a 429 limit or a 4xx, which Hermes already handles) the model is written to chat-slow.json on the volume with an end time 30 minutes ahead
(PIXIN_CHAT_DEMOTE_MINUTES). Pixin's config writer reads that file every minute and moves the marked models to the END of the chain until the time runs out.
Nothing else happens here: no tool, no network, no secret is read. Standard library only (the logic is the same as pixin/chain_roles.py; a test keeps the two equal)."""
import json
import os
import time

SLOW_FILE = "chat-slow.json"


def _minutes():
    try:
        n = int(os.environ.get("PIXIN_CHAT_DEMOTE_MINUTES", ""))
        return n if n > 0 else 30
    except ValueError:
        return 30


def _path():
    return os.path.join(os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin"), SLOW_FILE)


def is_timeout(error_type, message, status_code):
    text = ("%s %s" % (error_type or "", message or "")).lower()
    if status_code in (408, 504, 524) or (isinstance(status_code, int) and 500 <= status_code < 600 and status_code != 529):
        return True
    if isinstance(status_code, int) and status_code in (429, 529) or (isinstance(status_code, int) and 400 <= status_code < 500):
        return False
    return any(w in text for w in ("timeout", "timed out", "stale", "no response", "did not answer", "stalled", "read operation", "connection error", "apiconnectionerror", "apitimeouterror"))


def write_mark(provider, model, now=None, path=None):
    try:
        now = time.time() if now is None else now
        path = path or _path()
        try:
            with open(path, "r", encoding="utf-8") as fh:
                marks = {k: v for k, v in (json.load(fh) or {}).items() if isinstance(v, (int, float)) and v > now}
        except (OSError, ValueError, AttributeError):
            marks = {}
        marks["%s|%s" % (provider, model)] = now + 60 * _minutes()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(marks, fh)
        os.replace(path + ".tmp", path)
        return True
    except Exception:
        return False


def _note(line, path=None):
    """One line per failed model request in chat-errors.log (a few KB, newest last): what failed, whether the model was marked. For the owner's questions and the gate."""
    try:
        path = path or os.path.join(os.path.dirname(_path()), "chat-errors.log")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old = fh.read().splitlines()[-40:]
        except OSError:
            old = []
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write("\n".join(old + [line[:300]]) + "\n")
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def _on_error(**kw):
    err = kw.get("error")
    err = err if isinstance(err, dict) else {"type": type(err).__name__, "message": str(err or "")}
    marked = False
    if kw.get("provider") and kw.get("model") and is_timeout(err.get("type"), err.get("message"), kw.get("status_code")):
        marked = write_mark(kw["provider"], kw["model"])
    _note("%s %s/%s status=%s type=%s after=%.1fs marked=%s: %s" % (time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), kw.get("provider"), kw.get("model"), kw.get("status_code"),
                                                                 err.get("type"), float(kw.get("api_duration") or 0), "yes" if marked else "no", str(err.get("message") or "")[:120].replace("\n", " ")))


def register(ctx):
    ctx.register_hook("api_request_error", _on_error)
