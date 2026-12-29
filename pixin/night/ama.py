"""AMAs and live streams: once a week, after the Thursday recording is published, detect this week's AMA and try to fetch its transcript.
If that fetch fails, remind the owner once. Manual `ama fetch` still works on any day and targets the latest video on the channel.
Sources, in order: the Pixels YouTube channel feed (@pixels_xyz), then (if YouTube cannot be read from this server) the @pixels_online posts through xflux
(one search a day, inside its cap). Distinct YouTube video IDs are distinct AMAs, even when every week uses the same title. Standard library only."""
import datetime
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import sources, calendar, words

CHANNEL_ID = os.environ.get("PIXIN_YT_CHANNEL_ID", "UCGWT4IEdvQNO8ttikHiuJLA")          # @pixels_xyz
FEED_URL = os.environ.get("PIXIN_YT_FEED_URL") or "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL_ID
LOOKBACK_DAYS = int(os.environ.get("PIXIN_AMA_LOOKBACK_DAYS", "10") or 10)           # older streams are not chased
REMIND_AFTER_H = int(os.environ.get("PIXIN_AMA_REMIND_AFTER_HOURS", "24") or 24)
SINCE = os.environ.get("PIXIN_AMA_SINCE", "2026-11-16")                              # only streams from this SAST date onward count
WATCH_AT = (11, 10)                                                                   # SAST: late Thursday morning, after the usual 07:00-08:45 publication
REMIND_AT = (13, 0)                                                                   # SAST: one reminder if the weekly fetch failed
WEEKDAY_NAMES = {"mon": 0, "monday": 0, "tue": 1, "tuesday": 1, "wed": 2, "wednesday": 2, "thu": 3, "thursday": 3,
                 "fri": 4, "friday": 4, "sat": 5, "saturday": 5, "sun": 6, "sunday": 6}
AMA_RE = re.compile(r"\b(ama|ask me anything|town hall|live ?stream|livestream|live|community call|dev ?stream|stream)\b", re.I)
YT = "{http://www.youtube.com/xml/schemas/2015}"
ATOM = "{http://www.w3.org/2005/Atom}"


def looks_like_ama(title):
    return bool(AMA_RE.search(title or ""))


def ama_weekday():
    """The SAST weekday Pixels usually holds the AMA. Default Wednesday (the 18 Nov 2026 AMA aired that day at 18:00 SAST)."""
    raw = (os.environ.get("PIXIN_AMA_WEEKDAY") or "wed").strip().lower()
    if raw.isdigit() and 0 <= int(raw) <= 6:
        return int(raw)
    return WEEKDAY_NAMES.get(raw, 2)


def watch_weekday():
    """The day after the AMA: Thursday by default. The check itself waits until WATCH_AT, after the recording is published."""
    return (ama_weekday() + 1) % 7


def week_start(day):
    """The AMA weekday that starts this weekly cycle, as YYYY-MM-DD."""
    d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
    return (d - datetime.timedelta(days=(d.weekday() - ama_weekday()) % 7)).isoformat()


def is_watch_day(day):
    d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
    return d.weekday() == watch_weekday()


def should_run_weekly_watch(store, day):
    """True on the weekly watch day, or later in the same AMA week if that week's check has not run yet."""
    if store.get("ama_watch_week") == week_start(day):
        return False
    d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
    since_watch = (d.weekday() - watch_weekday()) % 7
    return since_watch < 6                                                         # watch day through the day before the next AMA


def mark_weekly_watch(store, day):
    store.put("ama_watch_week", week_start(day))


def utc(text):
    """An ISO / RFC-2822 time -> naive UTC datetime, or None."""
    t = (text or "").strip()
    if not t:
        return None
    try:
        d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        try:
            import email.utils
            d = email.utils.parsedate_to_datetime(t)
        except (TypeError, ValueError):
            return None
    if d.tzinfo:
        d = d.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return d


def since_utc():
    """The first moment (UTC) that counts: SINCE at 00:00 SAST."""
    d = datetime.datetime.fromisoformat(SINCE)
    return d - datetime.timedelta(hours=2)


def sast(published, with_time=True):
    """'2026-11-16 15:00:00' (UTC) -> 'Mon 16 Nov 2026, 17:00 SAST' (or without the time)."""
    when = utc(published)
    if not when:
        return "date unknown"
    t = when + datetime.timedelta(hours=2)
    return "%s %d %s %d%s" % (calendar.DAYS[t.weekday()], t.day, t.strftime("%b"), t.year, (", %s SAST" % t.strftime("%H:%M")) if with_time else "")


def owner_published(day):
    """The owner's date 'YYYY-MM-DD' (SAST) as the stored instant: midnight SAST that day, in UTC (so the reminder is due 24 hours later, next morning)."""
    d = datetime.date.fromisoformat(day)
    return (datetime.datetime(d.year, d.month, d.day) - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")


def when_text(row, with_time=True):
    """The stream's date for people. A date the owner set has no time (nobody knows it): 'Wed 18 Nov 2026'."""
    if (row.get("date_source") or "") == "owner":
        return sast(row["published"], False)
    return sast(row["published"], with_time)


def sast_day(row):
    """The stream's SAST date as 'YYYY-MM-DD', or ''."""
    when = utc(row.get("published"))
    return (when + datetime.timedelta(hours=2)).strftime("%Y-%m-%d") if when else ""


def date_hint(row):
    """A line for the reminder when the date may be wrong: the YouTube feed gives the day the stream was SCHEDULED, which can be earlier than the day it aired."""
    if (row.get("date_source") or "") in ("owner", "page"):
        return ""
    return "I am not sure of this date. It comes from %s and may be the day it was scheduled. If it aired on another day, type: ama date %d 2026-11-18" % ("YouTube" if (row.get("date_source") or "feed") == "feed" else "the announcement post", row["n"])


# the stream's own page knows when it really started (a scheduled stream's feed entry only has the day it was created)
START_RES = (re.compile(r'"liveBroadcastDetails"\s*:\s*\{[^{}]*?"startTimestamp"\s*:\s*"([^"]+)"'), re.compile(r'<meta\s+itemprop="startDate"\s+content="([^"]+)"'),
             re.compile(r'"startTimestamp"\s*:\s*"([^"]+)"'), re.compile(r'<meta\s+itemprop="uploadDate"\s+content="([^"]+)"'), re.compile(r'"uploadDate"\s*:\s*"([^"]+)"'),
             re.compile(r'"publishDate"\s*:\s*"([^"]+)"'))
WATCH_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def real_air_time(vid, opener=None, base="https://www.youtube.com", log=print):
    """When the stream really started, from its watch page: -> naive UTC datetime, or None (the page could not be read or has no date; YouTube may refuse this server). One request."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        return None
    req = urllib.request.Request("%s/watch?v=%s" % (os.environ.get("PIXIN_YOUTUBE_BASE", base).rstrip("/"), vid), headers={"User-Agent": WATCH_UA, "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1; SOCS=CAI"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=20) as resp:
            body = resp.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except Exception as err:
        log("ama_watch: the stream's own page could not be read (%s): the feed's date is used" % type(err).__name__)
        return None
    for rx in START_RES:
        m = rx.search(body)
        if not m:
            continue
        txt = m.group(1)
        when = utc(txt if "T" in txt else txt + "T12:00:00+00:00")                   # a date without a time counts as noon UTC: the same day in South Africa
        if when:
            return when
    return None


def date_problem(day, now_ts):
    """Why this air date cannot be right (not a real day, in the future, older than a year), or '' when it can. now_ts: a Unix time."""
    try:
        d = datetime.date.fromisoformat(day)
    except ValueError:
        return "%s is not a real day. Type it like this: 2026-11-18" % day
    today = (datetime.datetime.fromtimestamp(now_ts, calendar.SAST)).date()
    if d > today + datetime.timedelta(days=1):
        return "%s is in the future, so it cannot be the day an AMA aired. Check the date and try again." % day
    if d < today - datetime.timedelta(days=400):
        return "%s is more than a year ago, so I do not trust it. Check the date and try again." % day
    return ""


def set_date(store, n, day):
    """The owner's date for AMA n. -> (the old text, the new text). The stream's instant becomes midnight SAST of that day (no time of day is known)."""
    row = store.ama(n)
    old = when_text(row, False)
    store.set_ama(n, published=owner_published(day), date_source="owner")
    return old, when_text(store.ama(n), False)


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def retitle(title, old_day, new_day):
    """If the AMA's title names the OLD date ('Nov 16', '16 November', '16th Nov 2026'), the same style with the new date; otherwise the title unchanged."""
    if not old_day or not new_day:
        return title
    od, nd = datetime.date.fromisoformat(old_day), datetime.date.fromisoformat(new_day)
    mon = r"(?:%s|%s)\.?" % (MONTHS[od.month - 1], MONTHS[od.month - 1][:3])
    day = r"0?%d(?:st|nd|rd|th)?" % od.day

    def month_word(m_text, d):
        return (MONTHS[d.month - 1] if len(m_text.rstrip(".")) > 3 else MONTHS[d.month - 1][:3]) + ("." if m_text.endswith(".") else "")

    def a(m):                                                                    # Nov 16 / November 16th
        return "%s %d%s" % (month_word(m.group(1), nd), nd.day, m.group(2) or "")

    def b(m):                                                                    # 16 Nov / 16th of November
        return "%d%s %s%s" % (nd.day, m.group(1) or "", (m.group(2) or ""), month_word(m.group(3), nd))
    out = re.sub(r"\b(%s) 0?%d((?:st|nd|rd|th)?)\b" % (mon, od.day), a, title, flags=re.I)
    out = re.sub(r"\b0?%d((?:st|nd|rd|th)?) ((?:of )?)(%s)" % (od.day, mon), b, out, flags=re.I)
    return out


def purge_old(store, log=print):
    """Waiting AMAs from before SINCE are closed (skipped): they do not count any more. -> how many."""
    n = 0
    for r in store.amas("waiting"):
        when = utc(r.get("published"))
        if when and when < since_utc():
            store.set_ama(r["n"], status="skipped")
            n += 1
    if n:
        log("ama_watch: %d AMA(s) from before %s were closed (they do not count)" % (n, SINCE))
    return n


def waiting_file():
    from . import ready
    return os.environ.get("PIXIN_AMA_FILE") or os.path.join(os.path.dirname(ready.FILE), "AMA waiting.md")


def write_waiting_file(store, path=None):
    """The same list as the Telegram reminder, as a file in the WebUI workspace: 'AMA waiting.md'. Rebuilt from the tracker every time. -> the path."""
    path = path or waiting_file()
    rows = store.amas()
    wait = [r for r in rows if r["status"] == "waiting"]
    out = ["# AMA waiting", "", "AMAs / live streams (from %s on) waiting for their transcript. Send it from the site's /admin page (\"Send transcript to Pixin\") or in Telegram." % SINCE, ""]
    if not wait:
        out.append("Nothing is waiting for a transcript.")
    for r in wait:
        out += ["## %d. %s" % (r["n"], r["title"]), "- Stream: %s" % when_text(r)] + (["- " + date_hint(r)] if date_hint(r) else []) + ["- Link: %s" % (r["link"] or "(none)"), "- Last reminder: %s" % (r["reminded"] or "not yet (the first one comes 24 hours after the stream)"), ""]
    done = [r for r in rows if r["status"] != "waiting"]
    if done:
        out += ["## Closed", ""] + ["- %d. %s (%s): %s" % (r["n"], r["title"], when_text(r, False), {"got": "transcript received", "done": "already covered", "skipped": "skipped"}.get(r["status"], r["status"])) for r in done[-15:]] + [""]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        fh.write("\n".join(out).rstrip() + "\n")
    os.replace(path + ".tmp", path)
    return path


def parse_youtube_feed(xml_text):
    """[{vid, title, link, published}] from the channel's Atom feed, newest first."""
    out = []
    for en in ET.fromstring(xml_text).iter(ATOM + "entry"):
        vid = (en.findtext(YT + "videoId") or "").strip()
        link_el = en.find(ATOM + "link")
        link = (link_el.get("href") if link_el is not None else "") or ("https://www.youtube.com/watch?v=" + vid if vid else "")
        out.append({"vid": vid or link, "title": sources.plain(en.findtext(ATOM + "title") or ""), "link": link, "published": (en.findtext(ATOM + "published") or "").strip()})
    return out


def youtube_feed(url=None, opener=None):
    return parse_youtube_feed(sources.fetch(url or os.environ.get("PIXIN_YT_FEED_URL") or FEED_URL, opener))


def x_candidates(xf, query=None):
    """AMA/live posts of the official account through xflux (ONE search call). -> [{vid, title, link, published}]"""
    tweets, _, _ = xf.search(query or os.environ.get("PIXIN_AMA_X_QUERY", "from:pixels_online (AMA OR live OR stream)"))
    return [{"vid": "x:" + t["id"], "title": re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", t["text"])).strip()[:120], "link": t["url"], "published": t.get("created_at", "")}
            for t in tweets if not t["text"].startswith("RT @")]


def in_ama_week(when, day):
    """True when this UTC instant falls on a SAST day in the weekly cycle that starts on the AMA weekday."""
    start = datetime.date.fromisoformat(week_start(day))
    aired = (when + datetime.timedelta(hours=2)).date()
    return start <= aired < start + datetime.timedelta(days=7)


def read_candidates(store, feed_fn=None, xf=None, now=None, log=print):
    """The channel videos (or the X fallback posts). -> (cands, source)."""
    now = now or datetime.datetime.utcnow()
    cands, source = [], "youtube"
    try:
        cands = (feed_fn or youtube_feed)()
        log("ama_watch: the YouTube channel feed was read (%d videos)" % len(cands))
    except Exception as err:
        log("ama_watch: the YouTube channel feed could not be read from this server (%s: %s)" % (type(err).__name__, str(err)[:100]))
        if xf and xf.key and xf.remaining() > 6 and not store.get("ama_x_" + now.strftime("%Y-%m-%d")):
            store.put("ama_x_" + now.strftime("%Y-%m-%d"), "yes")                                     # at most one fallback search a day
            try:
                cands, source = x_candidates(xf), "x"
                log("ama_watch: used the @pixels_online posts through xflux instead (%d posts)" % len(cands))
            except Exception as err2:
                log("ama_watch: the xflux fallback failed too: %s" % str(err2)[:120])
    return cands, source


def matching_amas(cands, now, lookback_days=LOOKBACK_DAYS, week_day=None):
    """AMA/live candidates that are in range, oldest filters first. lookback_days None means no lookback."""
    out = []
    for c in cands:
        when = utc(c.get("published"))
        if not c.get("vid") or not looks_like_ama(c.get("title")) or not when or when > now or when < since_utc():
            continue
        if lookback_days is not None and now - when > datetime.timedelta(days=lookback_days):
            continue
        if week_day and not in_ama_week(when, week_day):
            continue
        out.append(c)
    return out


def pick_latest(cands, now, lookback_days=None, week_day=None):
    """The most recently published matching AMA, or None."""
    rows = matching_amas(cands, now, lookback_days=lookback_days, week_day=week_day)
    if not rows:
        return None
    return sorted(rows, key=lambda c: (utc(c.get("published")) or datetime.datetime.min, c.get("vid") or ""))[-1]


def describe_candidate(c):
    """'VIDEO_ID | URL | date' for logs."""
    vid = (c or {}).get("vid") or ""
    link = (c or {}).get("link") or (("https://www.youtube.com/watch?v=" + vid) if vid else "")
    return "%s | %s | %s" % (vid or "(no id)", link or "(no link)", sast((c or {}).get("published")))


def detect(store, feed_fn=None, xf=None, now=None, log=print, air_fn=None, lookback_days=LOOKBACK_DAYS, week_day=None, latest_only=False):
    """Adds new AMAs to the tracker. -> list of the new rows' titles. Identity is the YouTube video ID, not the title.
    lookback_days None turns the lookback off. week_day keeps only this weekly cycle. latest_only adds at most the newest match."""
    now = now or datetime.datetime.utcnow()
    cands, source = read_candidates(store, feed_fn=feed_fn, xf=xf, now=now, log=log)
    chosen = matching_amas(cands, now, lookback_days=lookback_days, week_day=week_day)
    if latest_only:
        latest = pick_latest(chosen, now, lookback_days=None)
        chosen = [latest] if latest else []
    new = []
    for c in chosen:
        when = utc(c.get("published"))
        published, dsource = when, ("feed" if source == "youtube" else "x")
        if source == "youtube":                                                                      # the feed's date can be the day the stream was SCHEDULED: ask the stream's own page
            real = air_fn(c["vid"]) if air_fn else real_air_time(c["vid"], log=log)
            if real:
                published, dsource = real, "page"
                if abs((real - when).total_seconds()) > 3600:
                    log("ama_watch: \"%s\": the feed says %s, the stream's own page says %s: the page's date is used" % (c["title"][:50], sast(when.strftime("%Y-%m-%d %H:%M:%S")), sast(real.strftime("%Y-%m-%d %H:%M:%S"))))
        if store.add_ama(c["vid"], c["title"], c.get("link"), published.strftime("%Y-%m-%d %H:%M:%S"), source, date_source=dsource):
            new.append(c["title"])
    return new


def ama_by_vid(store, vid):
    for r in store.amas():
        if r.get("vid") == vid:
            return r
    return None


def recap_done(store, row):
    """True when this AMA already has its recap list item, or its transcript was already used."""
    if not row:
        return False
    if store.one("SELECT id FROM items WHERE slot = ?", ("ama_recap_%d" % row["n"],)):
        return True
    tid = row.get("transcript_id")
    tr = store.transcript(tid) if tid else None
    return bool(tr and tr.get("used"))


def due(row, now):
    when = utc(row.get("published"))
    return bool(when and now >= when + datetime.timedelta(hours=REMIND_AFTER_H))


def reminder_text(rows):
    lines = ["Hi %s, the AMA transcript should be out now. Please send it to me." % words.OWNER]
    for r in rows:
        lines.append("%d. %s (aired %s)%s" % (r["n"], r["title"], when_text(r), (" " + r["link"]) if r["link"] else ""))
        if date_hint(r):
            lines.append("   (" + date_hint(r) + ")")
    lines.append("Easiest: on the site, in the admin page, use \"Send transcript to Pixin\". Or send the file here. The list of waiting AMAs is also in the WebUI file \"AMA waiting.md\". I ask once if the automatic fetch did not work. You can also type ama fetch.")
    lines.append("Already covered it? Type: ama done %d. Not needed? Type: ama skip %d." % (rows[0]["n"], rows[0]["n"]))
    return "\n".join(lines)


def send_reminders(store, bot, day, now=None, force=False):
    """At most one reminder for this week's waiting AMA, and only after the weekly fetch day unless force=True. -> how many AMAs were in it."""
    now = now or datetime.datetime.utcnow()
    if not force and store.get("ama_watch_week") != week_start(day):
        return 0
    if not force:
        d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
        if (d.weekday() - watch_weekday()) % 7 >= 6:                               # the AMA day itself: the weekly fetch has not run yet
            return 0
    row = current_week_latest(store, day)
    if not row or row.get("status") != "waiting":
        return 0
    if row.get("reminded") and not force:
        return 0
    if not bot:
        return 0
    bot.send(reminder_text([row]))
    store.set_ama(row["n"], reminded=day)
    return 1


YT_LINK = re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})", re.I)


def youtube_url(row):
    """The public YouTube watch address for an AMA row, or '' when the row has no YouTube link."""
    raw = " ".join(str(x or "") for x in ((row or {}).get("link"), (row or {}).get("vid")))
    m = YT_LINK.search(raw)
    if m:
        return "https://www.youtube.com/watch?v=" + m.group(1)
    vid = str((row or {}).get("vid") or "")
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return "https://www.youtube.com/watch?v=" + vid
    return ""


def _gemini():
    import gemini_transcript
    return gemini_transcript


def save_transcript(intake, row, text, via="gemini"):
    """Save through the same intake path as a pasted transcript. -> (ok, reply)."""
    from . import intake as intake_mod
    text = intake_mod.clean_transcript(text or "")
    if len(text) < 200:
        return False, "the automatic transcript was only %d characters, so it was not saved" % len(text)
    intake.store.add_chunk("transcript", row["n"], text, via, intake.now())
    reply = intake.finish(row, via)
    return True, reply


def tried_today(store, n, day):
    return store.get("ama_auto_%s_%s" % (day, n)) == "yes"


def mark_tried(store, n, day):
    store.put("ama_auto_%s_%s" % (day, n), "yes")


def transcribe_row(store, intake, row, log=print, transcribe_fn=None, day=None, once_a_night=True):
    """One automatic attempt for a waiting YouTube AMA. Never raises. -> (ok, message)."""
    gt = _gemini()
    url = youtube_url(row)
    if not url:
        return False, "AMA %d has no YouTube link, so the transcript still has to be pasted" % row["n"]
    if row.get("status") != "waiting":
        return False, "AMA %d is already %s" % (row["n"], row.get("status") or "closed")
    if once_a_night and day and tried_today(store, row["n"], day):
        return False, "AMA %d was already tried tonight" % row["n"]
    if transcribe_fn is None:
        from . import captions
        text, how = captions.fetch(url)
        if text:
            if once_a_night and day:
                mark_tried(store, row["n"], day)
            ok, reply = save_transcript(intake, store.ama(row["n"]), text, via="captions")
            if ok:
                log("ama_watch: free captions saved for AMA %d (%s, %d characters)" % (row["n"], how, len(text)))
                return True, reply
            log("ama_watch: free captions for AMA %d were not saved (%s)" % (row["n"], reply))
        else:
            log("ama_watch: free captions for AMA %d were not available (%s)" % (row["n"], how))
    if not (transcribe_fn or gt.api_key()):
        log("ama_watch: no GEMINI_API_KEY, so AMA %d still waits for a pasted transcript" % row["n"])
        return False, "no GEMINI_API_KEY is set, so the transcript still has to be pasted"
    if once_a_night and day:
        mark_tried(store, row["n"], day)                                         # marked BEFORE the call: a crash cannot start a tight retry loop
    try:
        result = (transcribe_fn or gt.transcribe)(url, log=log)
        text = (result or {}).get("text") if isinstance(result, dict) else (result or "")
        ok, reply = save_transcript(intake, store.ama(row["n"]), text, via="gemini")
        if not ok:
            log("ama_watch: automatic transcript for AMA %d was not saved (%s)" % (row["n"], reply))
            return False, reply
        log("ama_watch: automatic transcript saved for AMA %d (%d characters)" % (row["n"], len(text)))
        return True, reply
    except gt.TranscribeError as err:
        log("ama_watch: automatic transcript for AMA %d failed (%s): %s" % (row["n"], err.kind, str(err)[:160]))
        return False, "automatic transcript failed (%s): %s" % (err.kind, str(err)[:160])
    except Exception as err:
        log("ama_watch: automatic transcript for AMA %d crashed (%s: %s)" % (row["n"], type(err).__name__, str(err)[:120]))
        return False, "automatic transcript crashed (%s)" % type(err).__name__


def current_week_latest(store, day):
    """The latest YouTube AMA from this weekly cycle (AMA weekday through the next one), or None. Older waiting AMAs are left alone."""
    start = week_start(day)
    end = (datetime.date.fromisoformat(start) + datetime.timedelta(days=7)).isoformat()
    rows = []
    for r in store.amas():
        if not youtube_url(r):
            continue
        aired = sast_day(r)
        if aired and start <= aired < end:
            rows.append(r)
    if not rows:
        return None
    return sorted(rows, key=lambda r: (r.get("published") or "", r["n"]))[-1]


def auto_transcribe(store, intake, day, log=print, transcribe_fn=None):
    """Weekly path: at most one automatic attempt for this week's latest waiting YouTube AMA. -> how many saved."""
    row = current_week_latest(store, day)
    if not row or row.get("status") != "waiting" or not youtube_url(row):
        return 0
    ok, reply = transcribe_row(store, intake, row, log=log, transcribe_fn=transcribe_fn, day=day, once_a_night=True)
    if not ok:
        return 0
    if intake.bot and reply:
        try:
            intake.bot.send(reply)
        except Exception as err:
            log("ama_watch: could not confirm the automatic transcript: %s" % str(err)[:80])
    return 1


def latest_ama(store):
    """The most recently aired AMA that has a YouTube link, or None."""
    rows = [r for r in store.amas() if youtube_url(r)]
    if not rows:
        return None
    return sorted(rows, key=lambda r: (r.get("published") or "", r["n"]))[-1]


def fetch_latest(store, intake, day, feed_fn=None, xf=None, now=None, log=print, transcribe_fn=None, air_fn=None):
    """On-demand: take the most recent AMA on the channel (no 10-day lookback), transcribe it if needed, save through the intake path.
    -> {"ok", "row", "saved", "message", "useful"}."""
    now = now or datetime.datetime.utcnow()
    purge_old(store, log)
    cands, source = read_candidates(store, feed_fn=feed_fn, xf=xf, now=now, log=log)
    picked = pick_latest(cands, now, lookback_days=None)
    if not picked:
        return {"ok": False, "row": None, "saved": False, "useful": False,
                "message": "I could not find a Pixels YouTube AMA to fetch. Type ama list, or paste the transcript."}
    log("ama_fetch: latest channel AMA %s" % describe_candidate(picked))
    new = detect(store, feed_fn=lambda: cands, xf=None, now=now, log=log, air_fn=air_fn, lookback_days=None, latest_only=True)
    if new:
        log("ama_fetch: %d new AMA/live stream(s): %s" % (len(new), "; ".join(new)[:140]))
    row = ama_by_vid(store, picked["vid"])
    if not row:
        return {"ok": False, "row": None, "saved": False, "useful": False,
                "message": "I found the latest AMA (%s) but could not store it. Try ama fetch again later." % describe_candidate(picked)}
    log("ama_fetch: targeting AMA %d %s | %s | %s" % (row["n"], row["vid"], youtube_url(row) or row.get("link") or "", when_text(row)))
    if row["status"] == "got" and row.get("transcript_id"):
        if recap_done(store, row):
            return {"ok": False, "row": row, "saved": False, "useful": False,
                    "message": "AMA %d (\"%s\", %s) already has its transcript and its recap. Nothing new was made." % (row["n"], row["title"], when_text(row, False))}
        return {"ok": True, "row": row, "saved": False, "useful": True,
                "message": "AMA %d (\"%s\", %s) already has its transcript. I will write the recap from it." % (row["n"], row["title"], when_text(row, False))}
    if row["status"] in ("done", "skipped"):
        return {"ok": False, "row": row, "saved": False, "useful": False,
                "message": "The latest AMA %d (\"%s\") is marked %s, so I did not fetch a transcript." % (row["n"], row["title"], row["status"])}
    ok, detail = transcribe_row(store, intake, row, log=log, transcribe_fn=transcribe_fn, day=day, once_a_night=False)
    row = store.ama(row["n"])
    if ok:
        return {"ok": True, "row": row, "saved": True, "useful": True, "message": detail}
    return {"ok": False, "row": row, "saved": False, "useful": False,
            "message": "I could not fetch the transcript for AMA %d (\"%s\"). %s Please paste it, or try ama fetch again later." % (row["n"], row["title"], detail)}
