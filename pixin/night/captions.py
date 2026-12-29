"""Free YouTube captions for AMA videos. Tried before Gemini. Manual Telegram/admin upload stays the fallback.
Uses the same three free methods as transcript_test (youtube-transcript-api, watch-page captions, player endpoint)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
if PARENT not in sys.path:
    sys.path.insert(0, PARENT)


def video_id(url_or_id):
    raw = (url_or_id or "").strip()
    if len(raw) == 11 and all(c.isalnum() or c in "-_" for c in raw):
        return raw
    import re
    m = re.search(r"(?:v=|youtu\.be/|embed/|shorts/)([A-Za-z0-9_-]{11})", raw)
    return m.group(1) if m else ""


def fetch(vid, fetch_fn=None):
    """-> (text, how). text is '' when nothing usable came back. Never raises. Never calls Gemini."""
    vid = video_id(vid)
    if not vid:
        return "", "no video id"
    if fetch_fn:
        try:
            text = fetch_fn(vid) or ""
        except Exception as err:
            return "", "%s: %s" % (type(err).__name__, str(err)[:120])
        return (text, "test") if len(text) >= 200 else ("", "caption text was too short")
    try:
        import transcript_test as tt
    except Exception as err:
        return "", "transcript helper missing (%s)" % type(err).__name__
    notes = []
    for name, fn in (("youtube-transcript-api", tt.method_a), ("watch page", tt.method_b), ("player endpoint", tt.method_c)):
        try:
            text, why = fn(vid)
        except Exception as err:
            text, why = "", "%s: %s" % (type(err).__name__, str(err)[:80])
        if text and len(text) >= 200:
            return text, name
        notes.append("%s: %s" % (name, why or "too short"))
    return "", "; ".join(notes)[:240]
