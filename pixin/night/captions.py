"""Free YouTube captions for AMA videos. Never calls Gemini. Manual Telegram/admin upload stays the fallback.
Uses the same three free methods as transcript_test (youtube-transcript-api, watch-page captions, player endpoint)."""
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

MIN_CHARS = 200


def video_id(raw):
    raw = (raw or "").strip()
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/)([A-Za-z0-9_-]{11})", raw)
    if m:
        return m.group(1)
    return raw if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw) else ""


def fetch(vid, fetch_fn=None):
    """-> (text, how). text is '' when nothing usable came back. Never raises. Never calls Gemini."""
    vid = video_id(vid)
    if not vid:
        return "", "not a YouTube video id"
    if fetch_fn:
        try:
            text, how = fetch_fn(vid)
        except Exception as err:
            return "", "%s: %s" % (type(err).__name__, str(err)[:120])
        text = re.sub(r"\s+", " ", text or "").strip()
        return (text, how or "fake") if len(text) >= MIN_CHARS else ("", how or "too short")
    try:
        import transcript_test as tt
    except Exception as err:
        return "", "transcript helpers missing (%s)" % type(err).__name__
    base = (os.environ.get("PIXIN_YOUTUBE_BASE") or tt.BASE or "").rstrip("/")
    if base:
        tt.BASE = base
    reasons = []
    for name, fn in (("youtube-transcript-api", tt.method_a), ("watch page", tt.method_b), ("player endpoint", tt.method_c)):
        try:
            text, why = fn(vid)
        except Exception as err:
            reasons.append("%s: %s" % (name, type(err).__name__))
            continue
        text = re.sub(r"\s+", " ", text or "").strip()
        if len(text) >= MIN_CHARS:
            return text, name
        reasons.append("%s: %s" % (name, why or ("only %d characters" % len(text))))
    return "", "; ".join(reasons)[:240]
