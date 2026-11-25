"""The chat's ONE writing tool ("draft_x_post"): a small hand-over folder on the volume between the chat (which has no model keys) and the night service (which has the writer and the
checker). The chat drops a request file; the night service writes + checks the post, adds it to the approval list, and writes a result file the chat waits for (up to 30 s).
Nothing here posts anything. Standard library only; the chat side never touches the tracker."""
import json
import os
import time
import uuid

FOLDER = "chat-requests"
MAX_TEXT = 1500
KEEP_SECONDS = 3600


def _dir(data_dir):
    d = os.path.join(data_dir, FOLDER)
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o775)
    except OSError:
        pass
    return d


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def submit(data_dir, topic="", text=""):
    """-> the request id. At least one of topic / text."""
    rid = "%d-%s" % (int(time.time()), uuid.uuid4().hex[:6])
    _write(os.path.join(_dir(data_dir), "req-%s.json" % rid), {"id": rid, "topic": str(topic or "")[:200].strip(), "text": str(text or "")[:MAX_TEXT].strip(), "at": time.time()})
    return rid


def result_path(data_dir, rid):
    return os.path.join(_dir(data_dir), "res-%s.json" % rid)


def read_result(data_dir, rid):
    try:
        with open(result_path(data_dir, rid), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def wait(data_dir, rid, seconds=30, sleep=time.sleep, now=time.time):
    end = now() + seconds
    while True:
        res = read_result(data_dir, rid)
        if res is not None or now() >= end:
            return res
        sleep(1)


def pending(data_dir):
    """[request dicts] without a result yet, oldest first. Old files are removed."""
    d = os.path.join(data_dir, FOLDER)
    out = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    for n in names:
        p = os.path.join(d, n)
        try:
            if time.time() - os.path.getmtime(p) > KEEP_SECONDS:
                os.remove(p)
                continue
            if n.startswith("req-") and n.endswith(".json"):
                with open(p, encoding="utf-8") as fh:
                    req = json.load(fh)
                if req.get("id") and read_result(data_dir, req["id"]) is None:
                    out.append(req)
        except (OSError, ValueError):
            continue
    return out


def finish(data_dir, rid, result):
    _write(result_path(data_dir, rid), result)
