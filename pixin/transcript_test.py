#!/usr/bin/env python3
"""PIXIN_RUN_ONCE=transcript_test: can Pixin get a YouTube transcript from THIS server (Railway)? Prints everything to the deploy log.

Tries three ways, in order, and says which one worked and what it saw:
  A  the youtube-transcript-api library (maintained against YouTube's changes; it ships inside the Hermes agent's own Python environment, v1.2.4)
  B  the video's watch page: captionTracks inside ytInitialPlayerResponse, then the caption file
  C  the YouTube "player" endpoint asked the way the Android app asks
  D  Gemini: the video's public address is handed to the Gemini API with Pixin's own GEMINI_API_KEY (Google fetches the video, so this server's blocked
     address does not matter). Asks for a transcript with timestamps and speaker names. This test asks for the FIRST 15 MINUTES only (about 60,000 tokens
     at low media resolution, 900 of the 28,800 free video seconds a day); PIXIN_TRANSCRIPT_FULL=1 transcribes the whole video in 15-minute pieces.
The video is PIXIN_TRANSCRIPT_VIDEO (an id or a link), default: the Pixels AMA the owner named. No key is used, nothing is saved, nothing
is posted. Exit 0 when a way returned at least 200 characters of transcript, 1 otherwise (the log says why each way failed).
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_VIDEO = "ETJkFMB490E"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MIN_CHARS = 200
TIMEOUT = 25
BASE = os.environ.get("PIXIN_YOUTUBE_BASE", "https://www.youtube.com")        # tests point this at a local fake
OEMBED = os.environ.get("PIXIN_YOUTUBE_OEMBED", "https://www.youtube.com/oembed")

def say(line):
    print(line, flush=True)


def video_id(raw):
    raw = (raw or DEFAULT_VIDEO).strip()
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/)([A-Za-z0-9_-]{11})", raw)
    if m:
        return m.group(1)
    return raw if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw) else DEFAULT_VIDEO


def http(url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1; SOCS=CAI"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(6 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read(4096).decode("utf-8", "replace")


def parse_json3(text):
    """The caption file in json3 form: {"events":[{"segs":[{"utf8":"..."}]}]} -> plain text."""
    try:
        events = json.loads(text).get("events") or []
    except ValueError:
        return ""
    out = []
    for ev in events:
        seg = "".join(s.get("utf8", "") for s in (ev.get("segs") or []) if isinstance(s, dict))
        if seg.strip():
            out.append(seg.replace("\n", " ").strip())
    return " ".join(out)


def parse_xml(text):
    out = re.findall(r"<text[^>]*>(.*?)</text>", text, flags=re.S)
    import html
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", t)).replace("\n", " ").strip() for t in out if t.strip())


def pick_track(tracks):
    if not tracks:
        return None
    en = [t for t in tracks if str(t.get("languageCode", "")).startswith("en")]
    manual = [t for t in en if t.get("kind") != "asr"]
    return (manual or en or tracks)[0]


def fetch_track(track):
    """The text of one caption track, trying json3 then the plain XML form."""
    url = track.get("baseUrl") or ""
    if not url:
        return "", "the caption track has no address"
    for fmt in ("json3", None):
        u = url + ("&fmt=json3" if fmt else "")
        status, body = http(u)
        if status != 200 or not body.strip():
            last = "caption file answered HTTP %s with %d bytes" % (status, len(body))
            continue
        text = parse_json3(body) if fmt else parse_xml(body)
        if text:
            return text, ""
        last = "caption file had no text"
    return "", last


def method_a(vid):
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except Exception as err:
        return "", "the youtube-transcript-api library is not installed in this Python (%s)" % type(err).__name__
    try:
        api = YouTubeTranscriptApi()
        fetched = api.fetch(vid, languages=["en", "en-US", "en-GB"])
        snippets = fetched.snippets if hasattr(fetched, "snippets") else list(fetched)
        text = " ".join((getattr(s, "text", None) or (s.get("text") if isinstance(s, dict) else "") or "").replace("\n", " ") for s in snippets)
        return text, ""
    except Exception as err:
        return "", "%s: %s" % (type(err).__name__, " ".join(str(err).split())[:260])


def method_b(vid):
    status, page = http("%s/watch?v=%s&hl=en&bpctx=CgA%%3D" % (BASE, vid))
    if status != 200:
        return "", "the watch page answered HTTP %s" % status
    if "confirm you" in page and "not a bot" in page:
        return "", "YouTube asked to 'confirm you're not a bot' (this server's address is treated as a bot)"
    m = re.search(r"ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;\s*(?:var |</script>)", page, flags=re.S)
    if not m:
        return "", "the watch page had no player data (%d bytes; consent or bot page?)" % len(page)
    try:
        pr = json.loads(m.group(1))
    except ValueError:
        return "", "the player data was not valid JSON"
    play = pr.get("playabilityStatus") or {}
    tracks = (((pr.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks")) or []
    if not tracks:
        return "", "no caption tracks in the player data (playability: %s %s)" % (play.get("status"), str(play.get("reason") or "")[:120])
    text, why = fetch_track(pick_track(tracks))
    return text, why


def method_c(vid):
    body = json.dumps({"context": {"client": {"clientName": "ANDROID", "clientVersion": "20.10.38", "androidSdkVersion": 34, "hl": "en", "gl": "US"}},
                       "videoId": vid, "contentCheckOk": True, "racyCheckOk": True}).encode()
    status, raw = http("%s/youtubei/v1/player?prettyPrint=false" % BASE, data=body,
                       headers={"Content-Type": "application/json", "User-Agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip",
                                "X-YouTube-Client-Name": "3", "X-YouTube-Client-Version": "20.10.38"})
    if status != 200:
        return "", "the player endpoint answered HTTP %s" % status
    try:
        pr = json.loads(raw)
    except ValueError:
        return "", "the player endpoint did not answer JSON"
    tracks = (((pr.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks")) or []
    if not tracks:
        play = pr.get("playabilityStatus") or {}
        return "", "no caption tracks (playability: %s %s)" % (play.get("status"), str(play.get("reason") or "")[:120])
    return fetch_track(pick_track(tracks))


def method_d(vid):
    try:
        import gemini_transcript as gt
    except Exception as err:
        return "", "the Gemini transcript helper could not be loaded (%s)" % type(err).__name__
    full = os.environ.get("PIXIN_TRANSCRIPT_FULL", "").strip().lower() in ("1", "yes", "true")
    try:
        r = gt.transcribe(vid, max_chunks=None if full else 1, log=say)
    except gt.TranscribeError as err:
        return "", "%s: %s" % (err.kind, str(err)[:260])
    speakers = sorted(set(re.findall(r"\]\s*([A-Z][A-Za-z0-9 .'-]{1,24}):", r["text"])))
    say("Gemini (%s) read %d piece(s) = %d:%02d of video, %d tokens; %s" % (r["model"], r["pieces"], r["seconds"] // 60, r["seconds"] % 60, r["tokens"], r["ended"]))
    say("speakers named: %s" % (", ".join(speakers[:8]) or "none"))
    return r["text"], ""


def reachable(vid):
    """Is YouTube reachable at all from here, and what is the video? (oEmbed: no cookies, no consent page)"""
    try:
        status, body = http("%s?url=%s&format=json" % (OEMBED, urllib.parse.quote("https://www.youtube.com/watch?v=" + vid, safe="")))
    except Exception as err:
        return "YouTube is NOT reachable from this server: %s" % type(err).__name__
    if status != 200:
        return "YouTube answered HTTP %s to the title lookup" % status
    try:
        j = json.loads(body)
        return "YouTube is reachable. Video: %s (by %s)" % (str(j.get("title"))[:120], str(j.get("author_name"))[:60])
    except ValueError:
        return "YouTube answered, but not with video data"


def main(argv=None):
    vid = video_id(os.environ.get("PIXIN_TRANSCRIPT_VIDEO"))
    say("transcript test for video %s (from this server's network address)" % vid)
    say(reachable(vid))
    results = []
    for name, fn in (("A youtube-transcript-api", method_a), ("B watch page", method_b), ("C player endpoint", method_c), ("D Gemini (video address sent to Google)", method_d)):
        try:
            text, why = fn(vid)
        except Exception as err:
            text, why = "", "crashed: %s %s" % (type(err).__name__, str(err)[:160])
        text = re.sub(r"\s+", " ", text or "").strip()
        if len(text) >= MIN_CHARS:
            say("METHOD %s WORKED: %d characters of transcript." % (name, len(text)))
            say("first 300 characters: " + text[:300])
            say("last 200 characters: " + text[-200:])
            results.append(name)
            break
        say("method %s did not work: %s" % (name, why or ("only %d characters" % len(text))))
    if results:
        say("TRANSCRIPT RESULT: works from this server, method %s." % results[0])
        return 0
    say("TRANSCRIPT RESULT: NO method worked from this server. Tell me how your Dora bot gets transcripts and I will copy that method, or paste the transcript.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
