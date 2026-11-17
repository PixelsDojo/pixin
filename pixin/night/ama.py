"""AMAs and live streams: detect them, remind the owner 24 hours after the stream (and every day after that) until the transcript is pasted.
Sources, in order: the Pixels YouTube channel feed (@pixels_xyz), then (if YouTube cannot be read from this server) the @pixels_online posts through xflux
(one search a day, inside its cap). Standard library only."""
import datetime
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

from . import sources, calendar

CHANNEL_ID = os.environ.get("PIXIN_YT_CHANNEL_ID", "UCGWT4IEdvQNO8ttikHiuJLA")          # @pixels_xyz
FEED_URL = os.environ.get("PIXIN_YT_FEED_URL") or "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL_ID
LOOKBACK_DAYS = int(os.environ.get("PIXIN_AMA_LOOKBACK_DAYS", "10") or 10)           # older streams are not chased
REMIND_AFTER_H = int(os.environ.get("PIXIN_AMA_REMIND_AFTER_HOURS", "24") or 24)
SINCE = os.environ.get("PIXIN_AMA_SINCE", "2026-11-16")                              # only streams from this SAST date onward count
REMIND_AT = (9, 0)                                                                    # SAST: the daily reminder
AMA_RE = re.compile(r"\b(ama|ask me anything|town hall|live ?stream|livestream|live|community call|dev ?stream|stream)\b", re.I)
YT = "{http://www.youtube.com/xml/schemas/2015}"
ATOM = "{http://www.w3.org/2005/Atom}"


def looks_like_ama(title):
    return bool(AMA_RE.search(title or ""))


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
        out += ["## %d. %s" % (r["n"], r["title"]), "- Stream: %s" % sast(r["published"]), "- Link: %s" % (r["link"] or "(none)"), "- Last reminder: %s" % (r["reminded"] or "not yet (the first one comes 24 hours after the stream)"), ""]
    done = [r for r in rows if r["status"] != "waiting"]
    if done:
        out += ["## Closed", ""] + ["- %d. %s (%s): %s" % (r["n"], r["title"], sast(r["published"], False), {"got": "transcript received", "done": "already covered", "skipped": "skipped"}.get(r["status"], r["status"])) for r in done[-15:]] + [""]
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
    return parse_youtube_feed(sources.fetch(url or FEED_URL, opener))


def x_candidates(xf, query=None):
    """AMA/live posts of the official account through xflux (ONE search call). -> [{vid, title, link, published}]"""
    tweets, _, _ = xf.search(query or os.environ.get("PIXIN_AMA_X_QUERY", "from:pixels_online (AMA OR live OR stream)"))
    return [{"vid": "x:" + t["id"], "title": re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", t["text"])).strip()[:120], "link": t["url"], "published": t.get("created_at", "")}
            for t in tweets if not t["text"].startswith("RT @")]


def detect(store, feed_fn=None, xf=None, now=None, log=print):
    """Adds new AMAs to the tracker. -> list of the new rows' titles. Only streams from the last LOOKBACK_DAYS days that look like an AMA/live stream and are not
    already covered in the ledger."""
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
    new = []
    for c in cands:
        when = utc(c.get("published"))
        if not c.get("vid") or not looks_like_ama(c.get("title")) or not when or now - when > datetime.timedelta(days=LOOKBACK_DAYS) or when > now or when < since_utc():
            continue
        if store.covered(c["title"]):
            continue
        if store.add_ama(c["vid"], c["title"], c.get("link"), when.strftime("%Y-%m-%d %H:%M:%S"), source):
            new.append(c["title"])
    return new


def due(row, now):
    when = utc(row.get("published"))
    return bool(when and now >= when + datetime.timedelta(hours=REMIND_AFTER_H))


def reminder_text(rows):
    lines = ["AMA transcript should be out: paste it."]
    for r in rows:
        lines.append("%d. %s | stream: %s%s" % (r["n"], r["title"], sast(r["published"]), (" | " + r["link"]) if r["link"] else ""))
    lines.append("Easiest from a laptop: the site's /admin page, \"Send transcript to Pixin\". The list is also in the WebUI file \"AMA waiting.md\". Or here in Telegram: a .txt file, or messages starting with transcript: <text> (then: transcript done); with several AMAs waiting, transcript 2: <text>. "
                 "I remind you every day until it is here. Already covered: ama done %d. Not needed: ama skip %d." % (rows[0]["n"], rows[0]["n"]))
    return "\n".join(lines)


def send_reminders(store, bot, day, now=None, force=False):
    """One message listing every waiting AMA that is due and not yet reminded today. -> how many AMAs were in it."""
    now = now or datetime.datetime.utcnow()
    rows = [r for r in store.amas("waiting") if (force or due(r, now)) and r.get("reminded") != day]
    if not rows or not bot:
        return 0
    bot.send(reminder_text(rows))
    for r in rows:
        store.set_ama(r["n"], reminded=day)
    return len(rows)
