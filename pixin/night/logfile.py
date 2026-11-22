"""Pixin's own log files on the volume, so he (and Lizzy) can read what happened without Railway's log viewer. Standard library only.

Two files in <PIXIN_DATA_DIR>/logs: pixin-night.log (the night engine) and pixin-run-once.log (the PIXIN_RUN_ONCE jobs). Every line has a UTC time and is clipped (lines carry
third-party text: titles, posts). Each file rotates at 1 MB and keeps 5 older ones; anything older than 14 days is removed. The writer is locked (the engine logs from two threads).
Writing must never break the engine: every failure is swallowed."""
import os
import threading
import time

MAX_BYTES = 1024 * 1024
KEEP = 5
MAX_AGE_DAYS = 14
CLIP = 600
FILES = {"night": "pixin-night.log", "run-once": "pixin-run-once.log"}
_lock = threading.Lock()


def log_dir():
    base = os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")
    return os.environ.get("PIXIN_LOG_DIR") or os.path.join(base, "logs")


def path(name, n=0):
    p = os.path.join(log_dir(), FILES[name])
    return p if n == 0 else "%s.%d" % (p, n)


def _rotate(name):
    for n in range(KEEP, 0, -1):
        src = path(name, n - 1)
        if os.path.exists(src):
            if n == KEEP and os.path.exists(path(name, n)):
                os.remove(path(name, n))
            os.replace(src, path(name, n))


def _purge(name, now):
    for n in range(1, KEEP + 1):
        p = path(name, n)
        try:
            if os.path.exists(p) and now - os.path.getmtime(p) > MAX_AGE_DAYS * 86400:
                os.remove(p)
        except OSError:
            pass


def write(name, line, now=None):
    """Appends one line (clipped, one line, with a UTC time). Never raises."""
    try:
        now = now if now is not None else time.time()
        text = " ".join(str(line).split())[:CLIP]
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        with _lock:
            os.makedirs(log_dir(), exist_ok=True)
            p = path(name)
            try:
                big = os.path.getsize(p) >= MAX_BYTES
            except OSError:
                big = False
            if big:
                _rotate(name)
                _purge(name, now)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (stamp, text))
    except Exception:
        pass


def files(name):
    """The existing files of one log, newest first."""
    return [path(name, n) for n in range(0, KEEP + 1) if os.path.exists(path(name, n))]
