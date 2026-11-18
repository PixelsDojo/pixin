"""The creator list the owner keeps in the site's /admin Pixin tab (X handles, one per line). Pixin reads THESE creators' timelines for the creator spotlight and the
X research, because xflux's tweet search is unreliable; search stays only as a fallback."""
import json
import re

MAX_CREATORS = 40
HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")


def parse_list(text):
    """-> (handles, rejected). '@Name', 'name', 'https://x.com/name' and 'https://twitter.com/name' all become 'Name' (case kept, duplicates removed)."""
    out, bad = [], []
    for raw in re.split(r"[\n,;]+", text or ""):
        t = raw.strip()
        if not t:
            continue
        m = re.match(r"^(?:https?://)?(?:www\.)?(?:x|twitter)\.com/@?([A-Za-z0-9_]{1,15})(?:[/?#].*)?$", t, re.I)
        h = m.group(1) if m else t.lstrip("@").strip()
        if HANDLE_RE.match(h):
            if h.lower() not in {x.lower() for x in out}:
                out.append(h)
        else:
            bad.append(t[:40])
    return out[:MAX_CREATORS], bad


def get(store):
    try:
        v = json.loads(store.get("creators") or "[]")
    except ValueError:
        v = []
    return [x for x in v if isinstance(x, str)]


def save(store, handles):
    store.put("creators", json.dumps(handles))
