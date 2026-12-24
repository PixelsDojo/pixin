"""Events: announced in the Pixels Post or on @pixels_online. Pixin alerts the owner when one is announced (one message per detection, nothing invented) and reminds
her on the day at the start time. Standard library only.

The DATE and the START TIME are read by CODE from the announcement's own text, never by a model. Anything the text does not say clearly is asked of the owner
(Telegram: event time N HH:MM  /  event time N YYYY-MM-DD HH:MM). All times are SAST (UTC+2). No time = no day-of reminder, only the announcement alert."""
import datetime
import html
import re

from . import calendar, sources, telegram

SAST = calendar.SAST
LATE_MIN = 60                       # a reminder that could not go out on time (a restart) is still sent up to this many minutes late; later it is marked missed
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
          "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12}
_MON = r"(january|february|march|april|may|june|july|august|september|october|november|december|sept|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
DATE_MD = re.compile(r"\b" + _MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d{2}))?", re.I)               # Nov 25 / November 25th, 2026
DATE_DM = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\b\.?(?:,?\s+(20\d{2}))?", re.I)       # 25 Nov / 25th of November 2026
# a time is only used when its zone is stated; the zone's offset to SAST is fixed (no daylight saving to guess)
ZONES = {"utc": 2, "gmt": 2, "sast": 0, "cat": 0}
TIME_RE = re.compile(r"\b(\d{1,2})(?:[:.h](\d{2}))?\s*(am|pm)?\s*(utc|gmt|sast|cat)\b", re.I)
HM_RE = re.compile(r"^\s*([01]?\d|2[0-3])[:.h]([0-5]\d)\s*$")
DAY_RE = re.compile(r"^\s*(20\d{2})-(\d{2})-(\d{2})\s*$")


def valid_day(s):
    m = DAY_RE.match(s or "")
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_hm(s):
    m = HM_RE.match(s or "")
    return "%02d:%02d" % (int(m.group(1)), int(m.group(2))) if m else None


def _dates(text, today):
    """Every date the text names, in the order of the text: [(date, explicit_year, matched text)]."""
    found = []
    for rx, mon_i, day_i, yr_i in ((DATE_MD, 1, 2, 3), (DATE_DM, 2, 1, 3)):
        for m in rx.finditer(text):
            mon, day = MONTHS[m.group(mon_i).lower()], int(m.group(day_i))
            yr = int(m.group(yr_i)) if m.group(yr_i) else None
            try:
                d = datetime.date(yr or today.year, mon, day)
            except ValueError:
                continue
            found.append((m.start(), d, bool(yr), m.group(0).strip()))
    found.sort(key=lambda x: x[0])
    return [(d, yr, raw) for _, d, yr, raw in found]


def parse(text, today):
    """The start of an event as the announcement's text states it. today: a datetime.date (SAST).
    -> {"day": "YYYY-MM-DD" or "", "hm": "HH:MM" or "", "past": bool, "read": [what the code matched, for the alert]}
    The first date that is not in the past is used; a date more than a day behind us means the event is over ("past"). A time needs a stated zone (UTC, GMT, SAST, CAT)."""
    text = re.sub(r"\s+", " ", text or "")
    out = {"day": "", "hm": "", "past": False, "read": []}
    dates = _dates(text, today)
    if dates:
        limit = today - datetime.timedelta(days=1)
        future = [x for x in dates if x[0] >= limit]
        if not future:
            out["past"] = True
            return out
        d, _, raw = future[0]
        out["day"] = d.isoformat()
        out["read"].append("'%s'" % raw)
    tm = TIME_RE.search(text)
    if tm:
        h, mi, ap, zone = int(tm.group(1)), int(tm.group(2) or 0), (tm.group(3) or "").lower(), tm.group(4).lower()
        if ap:
            if not 1 <= h <= 12:
                return out
            h = h % 12 + (12 if ap == "pm" else 0)
        if h <= 23 and mi <= 59:
            shift = ZONES[zone]
            if out["day"]:
                base = datetime.datetime.combine(datetime.date.fromisoformat(out["day"]), datetime.time(h, mi)) + datetime.timedelta(hours=shift)
                out["day"], out["hm"] = base.strftime("%Y-%m-%d"), base.strftime("%H:%M")
            else:
                out["hm"] = ((datetime.datetime(2000, 1, 1, h, mi) + datetime.timedelta(hours=shift)).strftime("%H:%M"))
            out["read"].append("'%s'" % tm.group(0).strip())
    return out


def start_of(row):
    """The start as an aware SAST datetime, or None when the date or the time is not known."""
    if not row.get("day") or not row.get("hm"):
        return None
    d, hm = datetime.date.fromisoformat(row["day"]), row["hm"]
    return datetime.datetime(d.year, d.month, d.day, int(hm[:2]), int(hm[3:5]), tzinfo=SAST)


def when_text(row):
    if row.get("day"):
        d = datetime.date.fromisoformat(row["day"])
        return "%s%s" % (calendar.pretty(d), (", %s SAST" % row["hm"]) if row.get("hm") else "")
    return ("%s SAST (date not known)" % row["hm"]) if row.get("hm") else ""


def line(row):
    """One event for the alert / the list: what is known, what is missing, and how to fix it."""
    head = "Event %d: %s" % (row["n"], html.unescape(row["title"] or ""))
    link = (" " + row["link"]) if row.get("link") else ""
    if row.get("status") == "skipped":
        return "%s (skipped)" % head
    if row.get("day") and row.get("hm"):
        when = when_text(row)
        sure = " (I read this from the announcement)" if row.get("got") else " (you set this)"
        return "%s%s\n   %s%s. I will remind you when it starts. Wrong? Type: event time %d 2026-11-21 17:00" % (head, link, when, sure, row["n"])
    if row.get("day"):
        return "%s%s\n   %s. The announcement has no clear start time. To get a reminder, type: event time %d 17:00  (South African time)" % (head, link, when_text(row), row["n"])
    return "%s%s\n   The announcement has no clear date. To get a reminder, type: event time %d 2026-11-21 17:00  (South African time)" % (head, link, row["n"])


def alert_text(rows):
    return "New event%s:\n%s\nNot needed? Type: event skip N" % ("" if len(rows) == 1 else "s", "\n".join(line(r) for r in rows))


def detect(store, feed, today, log=print):
    """New events in the feed items (Pixels Post and @pixels_online posts already read tonight: no extra calls). AMAs are not events (they have their own flow).
    An announcement whose dates are all in the past is ignored. -> [the new rows]"""
    new = []
    for it in feed:
        title = html.unescape(it.get("title") or "")
        text = html.unescape(it.get("text") or "")
        probe = {"title": title, "text": text}
        if not it.get("is_event") or it.get("is_ama") or store.seen("event", it["key"]):
            continue
        store.mark_seen("event", it["key"])
        if not sources.is_event(probe):
            log("events: '%s' is a recap or a land tour, ignored" % title[:60])
            continue
        p = parse("%s. %s" % (title, text), today)
        if p["past"]:
            log("events: '%s' names only past dates, ignored" % title[:60])
            continue
        n = store.add_event(it["key"], title[:140], it.get("link") or "", p["day"], p["hm"], "; ".join(p["read"]))
        if n:
            new.append(store.event(n))
    if new:
        log("events: %d new event(s): %s" % (len(new), "; ".join("%d %s %s" % (r["n"], r["title"][:40], when_text(r) or "no date") for r in new)))
    return new


def send_alerts(store, bot, log=print):
    """Sends every event that has not been announced to the owner yet (one message). A failed send is tried again at the next call. -> how many were sent."""
    rows = [r for r in store.events("open") if not r["alerted"]]
    if not rows or not bot:
        return 0
    bot.send("🔔 " + alert_text(rows), reply_markup=telegram.event_keyboard(rows))
    for r in rows:
        store.set_event(r["n"], alerted=1)
    return len(rows)


def remind_due(store, bot, now, log=print):
    """The day-of reminder at the start time (SAST). A reminder missed by a restart still goes out up to LATE_MIN minutes late (and says so), after that it is marked missed.
    -> how many were sent."""
    sent = 0
    for r in store.events("open"):
        start = start_of(r)
        if r["reminded"] or not start or now < start:
            continue
        late = (now - start).total_seconds() / 60.0
        if late > LATE_MIN:
            store.set_event(r["n"], reminded=2)
            log("events: the reminder for event %d was missed (%d minutes late), not sent" % (r["n"], late))
            continue
        if not bot:
            continue
        bot.send("⏰ %s: %s%s" % ("Starting now" if late < 5 else "Started %d minutes ago" % late, r["title"], (" " + r["link"]) if r["link"] else ""))
        store.set_event(r["n"], reminded=1)
        sent += 1
    return sent


def upcoming(store, today, days=7):
    """Open events that start from today to `days` days ahead, soonest first (the Sunday week-ahead post uses them)."""
    out = []
    for r in store.events("open"):
        if r["day"] and today <= datetime.date.fromisoformat(r["day"]) <= today + datetime.timedelta(days=days):
            out.append(r)
    return sorted(out, key=lambda r: (r["day"], r["hm"] or "99:99"))


def list_text(store, today):
    rows = [r for r in store.events("open") if not r["day"] or datetime.date.fromisoformat(r["day"]) >= today - datetime.timedelta(days=1)]
    if not rows:
        return "No events coming up. I check the Pixels Post and @pixels_online every night."
    return "Events coming up:\n" + "\n".join(line(r) for r in rows)


def handle(store, text, today, now):
    """'event list' / 'events', 'event time N HH:MM', 'event time N YYYY-MM-DD HH:MM', 'event date N YYYY-MM-DD', 'event skip N'. -> reply text, or None when it is not for events."""
    t = (text or "").strip()
    if re.match(r"(?i)^events?(\s+list)?\s*$", t):
        return list_text(store, today)
    skip = re.match(r"(?is)^(?:event\s+skip|skip\s+event|not\s+an?\s+event)\s+#?(\d+)\s*$", t)
    if skip:
        n = int(skip.group(1))
        row = store.event(n)
        if not row:
            return "I do not have event number %d. Type event list to see them." % n
        store.set_event(n, status="skipped")
        return "Done. I skipped \"%s\" and will not remind you." % html.unescape(row["title"] or "")
    m = re.match(r"(?is)^event\s+(time|date|skip)\s+(\d+)\s*[:\-]?\s*(.*)$", t)
    if not m:
        return None
    kind, n, rest = m.group(1).lower(), int(m.group(2)), m.group(3).strip()
    row = store.event(n)
    if not row:
        return "I do not have event number %d. Type event list to see them." % n
    if kind == "skip":
        store.set_event(n, status="skipped")
        return "Done. I skipped \"%s\" and will not remind you." % row["title"]
    day, hm = row["day"], row["hm"]
    if kind == "date":
        d = valid_day(rest)
        if not d:
            return "I need the date like this: event date %d 2026-11-21" % n
        day = d.isoformat()
    else:
        tm = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\S+)$", rest)
        if tm:
            d = valid_day(tm.group(1))
            hm_new = parse_hm(tm.group(2))
            if not d or not hm_new:
                return "I need the day and the time like this: event time %d 2026-11-21 17:00  (South African time)" % n
            day, hm = d.isoformat(), hm_new
        else:
            hm_new = parse_hm(rest)
            if not hm_new:
                return "I need the time like this: event time %d 17:00  (South African time)" % n
            hm = hm_new
    store.set_event(n, day=day, hm=hm, reminded=0, alerted=1, got="")
    row = store.event(n)
    start = start_of(row)
    if not day:
        return "Saved the start time (%s, South African time). I still need the date. Type: event date %d 2026-11-21" % (hm, n)
    if not hm:
        return "Saved the date (%s). I still need the start time. Type: event time %d 17:00  (South African time)" % (calendar.pretty(datetime.date.fromisoformat(day)), n)
    if now >= start + datetime.timedelta(minutes=LATE_MIN):
        store.set_event(n, reminded=2)
        return "That time (%s) has already passed, so I will not send a reminder." % when_text(row)
    return "Reminder set for \"%s\" on %s. I will message you when it starts." % (row["title"], when_text(row))
