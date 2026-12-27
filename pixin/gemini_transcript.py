#!/usr/bin/env python3
"""Method D: a YouTube transcript WITHOUT fetching anything from YouTube ourselves. The video's public address is handed to Gemini (the API accepts a
public YouTube URL as a file input; Google fetches the video, so Railway's blocked address does not matter) with Pixin's own key.
Asked for: a full transcript, a timestamp per paragraph, the speaker's name (Luke, Heidi, guests). Kept cheap: LOW media resolution (about a quarter of
the video tokens) and 15-minute pieces (start/end offsets) so one call never exceeds the free per-minute token limit. Free tier: at most 8 hours of YouTube
video per day, counted here in a small ledger on the volume (PIXIN_TRANSCRIBE_DAILY_SECONDS, default 7 hours) so a bug can never burn the allowance.
Used by PIXIN_RUN_ONCE=transcript_test (first piece only) and by the AMA source in P3a-2 (whole video). The key travels in a header, never in a URL,
and is never printed. Standard library only."""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("PIXIN_GEMINI_BASE", "https://generativelanguage.googleapis.com/v1beta")
# NO model name is hard-coded: Google retires models without notice ("no longer available to new users"). PIXIN_TRANSCRIBE_MODEL (a comma list) forces a choice;
# otherwise the models are: PIXIN_TRANSCRIBE_TRY_FIRST (the newest flash, tried first and skipped if this key has no free access), then the Gemini models the
# probe CONFIRMED on Pixin's own key (models.json on the volume), flash before flash-lite; with no probe result, the flash models Google lists for the key.
MODELS = [m.strip() for m in (os.environ.get("PIXIN_TRANSCRIBE_MODEL") or "").split(",") if m.strip()]
TRY_FIRST = (os.environ.get("PIXIN_TRANSCRIBE_TRY_FIRST") or "gemini-3.8-flash").strip()
# Used only when Google's model list cannot be read. Current Flash names first; older IDs stay last so a key that still has them can fall through.
FALLBACK_FLASH = [m.strip() for m in (os.environ.get("PIXIN_TRANSCRIBE_FALLBACK") or "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite,gemini-2.5-flash").split(",") if m.strip()]
NOT_VIDEO_RE = re.compile(r"tts|image|live|embed|audio|imagen|veo|robotics|computer-use|aqa|learnlm", re.I)
CHUNK_S = int(os.environ.get("PIXIN_TRANSCRIBE_CHUNK_SECONDS", "900"))
MAX_CHUNKS = int(os.environ.get("PIXIN_TRANSCRIBE_MAX_CHUNKS", "12"))
DAILY_SECONDS = int(os.environ.get("PIXIN_TRANSCRIBE_DAILY_SECONDS", str(7 * 3600)))
PACE = float(os.environ.get("PIXIN_TRANSCRIBE_PACE", "15"))                 # seconds between pieces (the free per-minute token limit)
TIMEOUT = 300
HOSTS = ("PIXIN_DATA_DIR", "HERMES_HOME")
STAMP = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]")
NO_SPEECH = re.compile(r"^\W*NO SPEECH\b", re.I)

PROMPT = ("Transcribe the spoken audio of this video clip in full, word for word, in English. Do not summarise and do not skip anything.\n"
          "Format: one paragraph per speaker turn, each starting with a timestamp in square brackets RELATIVE TO THE START OF THIS CLIP (the clip starts at [00:00]) "
          "and the speaker's name, like: [03:12] Heidi: text. The hosts are usually Luke and Heidi from Pixels; use a speaker's real name when it is said or shown on "
          "screen, otherwise Guest 1, Guest 2. Put a new timestamp at least every minute. If there is no speech in this clip, reply with exactly: NO SPEECH")


class TranscribeError(Exception):
    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind          # no_key | cap | blocked | http | network | parse | no_model


def video_url(raw):
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/)([A-Za-z0-9_-]{11})", raw or "")
    vid = m.group(1) if m else (raw if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw or "") else "")
    return "https://www.youtube.com/watch?v=" + vid if vid else ""


def api_key():
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if (os.environ.get(name) or "").strip():
            return os.environ[name].strip()
    return ""


# ---- the daily allowance (video seconds), on the volume ----
def ledger_path():
    base = os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")
    return os.path.join(base, "transcribe-usage.json")


def _day():
    return (datetime.datetime.utcnow() - datetime.timedelta(hours=8)).strftime("%Y-%m-%d")      # Google's day resets at midnight Pacific


def used_seconds(path=None):
    try:
        with open(path or ledger_path(), "r", encoding="utf-8") as fh:
            j = json.load(fh)
        return int(j.get("seconds", 0)) if j.get("day") == _day() else 0
    except (OSError, ValueError):
        return 0


def add_seconds(n, path=None):
    path = path or ledger_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"day": _day(), "seconds": used_seconds(path) + int(n)}, fh)
        os.replace(tmp, path)
    except OSError:
        pass


# ---- which models ----
def _rank(name):
    """flash before flash-lite before the rest; stable before preview; newest version first."""
    n = name.lower()
    v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
    return (0 if "flash" in n and "lite" not in n else 1 if "flash-lite" in n else 2 if "flash" in n else 3, 1 if "preview" in n else 0, -(float(v.group(1)) if v else 0), n)


def probe_confirmed():
    """The Gemini models the probe confirmed on this key (models.json on the volume), best first."""
    base = os.path.dirname(ledger_path())
    try:
        with open(os.path.join(base, "models.json"), "r", encoding="utf-8") as fh:
            j = json.load(fh)
    except (OSError, ValueError):
        return []
    names = []
    for st in j.get("providers") or []:
        if st.get("name") == "gemini":
            names += [r["model"] for r in st.get("results") or [] if r.get("model") and not r.get("error")]
    sel = j.get("selection") or {}
    for e in ([sel.get("primary")] if sel.get("primary") else []) + list(sel.get("fallbacks") or []):
        if e and e.get("provider") == "gemini" and e.get("model"):
            names.append(e["model"])
    names = [re.sub(r"^models/", "", n) for n in names]
    return sorted({n for n in names if not NOT_VIDEO_RE.search(n)}, key=_rank)


def listed(key, base=None):
    """The flash models Google lists for this key that can generate content (used only when the probe has no Gemini result)."""
    req = urllib.request.Request("%s/models?pageSize=200" % (base or BASE), headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            j = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError):
        return []
    names = [re.sub(r"^models/", "", m.get("name", "")) for m in j.get("models") or [] if "generateContent" in (m.get("supportedGenerationMethods") or [])]
    return sorted({n for n in names if "flash" in n and not NOT_VIDEO_RE.search(n)}, key=_rank)


def is_flash(name):
    n = (name or "").lower()
    return "flash" in n and not NOT_VIDEO_RE.search(n)


def candidate_models(key, base=None, log=print):
    if MODELS:
        log("Gemini models to try, in order: %s (PIXIN_TRANSCRIBE_MODEL)" % ", ".join(MODELS))
        return list(MODELS)
    listed_names = listed(key, base)
    found = probe_confirmed()
    src = "the probe's confirmed Gemini models"
    if not found:
        found, src = listed_names, "the flash models Google lists for this key"
    if not found:
        found, src = list(FALLBACK_FLASH), "the built-in flash fallback list (Google's model list could not be read)"
    out = []
    if TRY_FIRST and is_flash(TRY_FIRST):
        if listed_names and TRY_FIRST not in listed_names:
            log("newest flash %s is not listed for this key; using the models Google lists" % TRY_FIRST)
        else:
            out.append(TRY_FIRST)
    for m in found:
        if is_flash(m) and m not in out:
            if listed_names and m not in listed_names:
                continue
            out.append(m)
    if not out:
        out = [m for m in FALLBACK_FLASH if is_flash(m)]
        src = "the built-in flash fallback list"
    log("Gemini models to try, in order: %s (%s%s)" % (", ".join(out) or "none", "newest flash first, then " if TRY_FIRST and out and out[0] == TRY_FIRST else "", src))
    return out


# ---- one call ----
def _body(url, start, end):
    return {"contents": [{"parts": [
        {"fileData": {"fileUri": url}, "videoMetadata": {"startOffset": "%ds" % start, "endOffset": "%ds" % end}},
        {"text": PROMPT}]}],
        "generationConfig": {"mediaResolution": "MEDIA_RESOLUTION_LOW", "temperature": 0.0, "maxOutputTokens": 16384}}


def call(url, start, end, model, key, base=None):
    """One piece -> (text, total_tokens). Raises TranscribeError."""
    req = urllib.request.Request("%s/models/%s:generateContent" % (base or BASE, model), data=json.dumps(_body(url, start, end)).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read(8 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        body = err.read(4000).decode("utf-8", "replace")
        low = body.lower()
        msg = _message(body)
        if err.code == 429 and re.search(r"limit:\s*0\b", low):
            raise TranscribeError("no_model", "model %s has no free quota for this key: %s" % (model, msg))       # not free for this key: next model
        if err.code == 429:
            m = re.search(r"retry(?:Delay)?\W+(?:in\s+)?(\d+(?:\.\d+)?)\s*s", body, re.I)
            e = TranscribeError("rate", "rate limit: %s" % msg)
            e.retry = float(m.group(1)) if m else 30.0
            e.daily = "per day" in low or "perday" in low
            raise e
        if err.code in (400, 404) and "model" in low and re.search(r"not found|not supported|no longer available|not available|deprecated|does not exist|unsupported|retired", low):
            raise TranscribeError("no_model", "model %s: %s" % (model, msg))
        if err.code == 400 and re.search(r"offset|duration|out of range|beyond", low):
            raise TranscribeError("end", msg)
        if err.code in (400, 403) and re.search(r"video|youtube|private|unavailable|fetch", low):
            raise TranscribeError("blocked", "Gemini could not use the video: %s" % msg)
        if err.code in (500, 502, 503, 504):
            e = TranscribeError("busy", "Gemini is busy (HTTP %s): %s" % (err.code, msg))
            e.retry = 30.0
            e.daily = False
            raise e
        if err.code in (401, 403):
            raise TranscribeError("http", "the Gemini key was refused (HTTP %s): %s" % (err.code, msg))
        raise TranscribeError("http", "HTTP %s: %s" % (err.code, msg))
    except (urllib.error.URLError, OSError) as err:
        raise TranscribeError("network", "%s" % type(err).__name__)
    try:
        j = json.loads(raw)
        cand = (j.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or []))
        tokens = int((j.get("usageMetadata") or {}).get("totalTokenCount") or 0)
    except (ValueError, AttributeError, TypeError):
        raise TranscribeError("parse", "the Gemini answer was not readable")
    if not text.strip():
        reason = (j.get("candidates") or [{}])[0].get("finishReason") or (j.get("promptFeedback") or {}).get("blockReason") or "empty"
        raise TranscribeError("parse", "Gemini returned no text (%s)" % str(reason)[:60])
    return text.strip(), tokens


def _message(body):
    try:
        return " ".join(str(json.loads(body).get("error", {}).get("message", "")).split())[:240] or body[:120]
    except (ValueError, AttributeError):
        return " ".join(body.split())[:160]


def shift(text, offset):
    """Piece-relative [mm:ss] stamps -> whole-video stamps ([h:mm:ss] after the first hour)."""
    def one(m):
        h, mi, s = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m.group(3) is not None else (0, int(m.group(1)), int(m.group(2)))
        t = h * 3600 + mi * 60 + s + offset
        return "[%d:%02d:%02d]" % (t // 3600, t % 3600 // 60, t % 60) if t >= 3600 else "[%02d:%02d]" % (t // 60, t % 60)
    return STAMP.sub(one, text)


def last_stamp(text):
    best = None
    for m in STAMP.finditer(text):
        h, mi, s = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m.group(3) is not None else (0, int(m.group(1)), int(m.group(2)))
        best = h * 3600 + mi * 60 + s
    return best


# ---- the whole thing ----
def transcribe(video, key=None, base=None, chunk_s=None, start_s=0, max_chunks=None, log=print, sleep=time.sleep, ledger=None):
    """-> {"text", "pieces", "tokens", "seconds", "model", "ended"}. Pieces of chunk_s seconds, until the video ends, max_chunks, or the daily allowance."""
    url = video_url(video)
    key = key or api_key()
    if not url:
        raise TranscribeError("parse", "that is not a YouTube address or id")
    if not key:
        raise TranscribeError("no_key", "no GEMINI_API_KEY (or GOOGLE_API_KEY) is set on this service")
    chunk_s, max_chunks = chunk_s or CHUNK_S, max_chunks or MAX_CHUNKS
    models, model, parts, tokens, covered, ended = candidate_models(key, base, log), None, [], 0, 0, ""
    for i in range(max_chunks):
        a, b = start_s + i * chunk_s, start_s + (i + 1) * chunk_s
        if used_seconds(ledger) + chunk_s > DAILY_SECONDS:
            ended = "the daily allowance of %d seconds of video is used up (PIXIN_TRANSCRIBE_DAILY_SECONDS)" % DAILY_SECONDS
            if not parts:
                raise TranscribeError("cap", ended)
            break
        text, got = None, 0
        order = ([model] + [m for m in models if m != model]) if model else list(models)
        busy_models = []
        for mdl in order:
            for attempt in (1, 2):                                                # a busy or rate-limited model is asked once more after a pause, then the next one
                try:
                    add_seconds(chunk_s, ledger)                                  # counted BEFORE the call, like xflux: a crash cannot hide a use
                    text, got = call(url, a, b, mdl, key, base)
                    if model != mdl:
                        log("Gemini model that works: %s" % mdl)
                    model = mdl
                    break
                except TranscribeError as err:
                    add_seconds(-chunk_s, ledger)                                 # the call did not happen / did not give a piece
                    if err.kind == "no_model":
                        log("model %s did not work for this key (%s); trying the next" % (mdl, str(err)[:140]))
                        break
                    if err.kind in ("rate", "busy"):
                        if getattr(err, "daily", False):
                            log("model %s: its daily limit is used up (%s); trying the next" % (mdl, str(err)[:100]))
                            busy_models.append(mdl)
                            break
                        if attempt == 1:
                            wait = min(max(getattr(err, "retry", 30.0), 30.0) + 2, 90)
                            log("%s on piece %d (%s); waiting %d s and trying once more" % ("rate limit" if err.kind == "rate" else "Gemini is busy", i + 1, mdl, wait))
                            sleep(wait)
                            continue
                        log("model %s is still %s; trying the next" % (mdl, "rate limited" if err.kind == "rate" else "busy"))
                        busy_models.append(mdl)
                        break
                    if err.kind == "end" and parts:
                        text, ended = "", "the video ended"
                        break
                    raise
            if text is not None:
                break
        if text is None:
            if busy_models:
                raise TranscribeError("busy", "every Gemini model is busy or limited right now (%s); try again later (the night job tries again the next night)" % ", ".join(busy_models))
            raise TranscribeError("no_model", "none of the models (%s) could read the video with this key" % ", ".join(models))
        if text == "" and ended:
            break
        tokens += got
        if NO_SPEECH.match(text):
            ended = "no more speech after %d:%02d" % (a // 60, a % 60)
            break
        parts.append(shift(text, a))
        covered = b - start_s
        log("piece %d (%d:%02d to %d:%02d): %d characters, %d tokens" % (i + 1, a // 60, a % 60, b // 60, b % 60, len(text), got))
        ls = last_stamp(text)
        if ls is not None and ls < chunk_s - 150:
            ended = "the video ended inside piece %d" % (i + 1)
            break
        if i + 1 < max_chunks:
            sleep(PACE)
    return {"text": "\n\n".join(parts), "pieces": len(parts), "tokens": tokens, "seconds": covered, "model": model or "", "ended": ended or "stopped at the piece limit (%d)" % max_chunks}


def main(argv):
    """PIXIN_RUN_ONCE is not used for this: it is a helper (python gemini_transcript.py <video> [--first])."""
    if len(argv) < 2:
        print("usage: gemini_transcript.py <youtube address or id> [--first]")
        return 2
    try:
        r = transcribe(argv[1], max_chunks=1 if "--first" in argv else None, log=lambda m: print(m, flush=True))
    except TranscribeError as err:
        print("failed (%s): %s" % (err.kind, err))
        return 1
    print(r["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
