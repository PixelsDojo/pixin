"""Pixin's READ-ONLY look at himself: the date, his jobs, his queue, his health. One module, three users: the chat tools (pixin_now, pixin_status in pixin_mcp.py), the Telegram `status`
command (the night engine) and the tests. Standard library only.

READ-ONLY FOR REAL: the tracker is opened with a plain `file:...?mode=ro` connection (never through Store: its constructor creates tables, runs migrations and sets WAL); nothing in
this file writes, runs a command or opens a file named by the caller. The only inputs are a section name from a fixed list and fixed file names. It does not import the model client or
the round-up code. Secrets: environment VALUES are never read (only the names that are set, written at boot to env-info.json, and a short list of non-secret settings); log lines and
every answer go through scrub()."""
import datetime
import json
import os
import re
import shutil
import sqlite3
import time

HERE = os.path.dirname(os.path.abspath(__file__))
import sys  # noqa: E402
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from night import behaviour, calendar, logfile, words  # noqa: E402  (all standard library only, no side effects)

SECTIONS = ("doctor", "now", "ama", "queue", "calendar", "events", "giveaway", "roundup", "lastrun", "models", "errors", "versions", "jobs", "variables", "manual", "fix", "draft", "behaviour")
SAST = calendar.SAST
HEARTBEAT_STALE_S = 180
MAX_OUT = 3400

# what each PIXIN_RUN_ONCE value does (one line each; a test makes sure every job has one)
JOB_HELP = {
    "voice_check": "asks his AI helper the 7 voice questions and shows every answer (uses a few free requests)",
    "voice_check_all": "the same for every AI helper he can use",
    "coverage": "reads the whole wiki and saves one draft: the wiki coverage map",
    "transcript_test": "can this server get a YouTube transcript? (tries 3 ways, then Gemini; saves nothing)",
    "night_now": "runs every night step for today NOW and sends the approval list now",
    "ama_wiki": "makes the wiki draft that an AMA recap is missing (the recap has its X thread but the wiki step failed)",
    "news": "reads the Pixels Post for news and events (the first night step on its own)",
    "catchup": "drafts recent Pixels Post issues that were marked seen before posting was on, skipping anything already posted or published",
    "xflux_test": "3 test reads of X (two timelines, one search) to see that the key and the paths work (uses 3 of the 25 daily reads)",
    "tracker": "shows what Pixin's notebook holds: what you approved, the idea bank, today's items",
    "queue": "shows today's list as it would be sent, without sending it",
    "voice_guide": "studies the Pixels Dojo X posts and drafts your writing style",
    "telegram_test": "sends one test message to your Telegram chat",
    "ready_check": "why the file area in the WebUI may look empty: where Ready to post.md is and who may write it",
    "ama_check": "can the Pixels YouTube channel be read from here, which videos look like AMAs, what is waiting",
    "ama_content": "makes the AMA recap (X thread and wiki draft) from a transcript NOW and sends the list; carries on from where it stopped",
    "ama_fetch": "finds the latest Pixels YouTube AMA, fetches its transcript, saves it, and drafts the recap",
    "creators_check": "reads the creators' X posts now and shows the best one",
    "events_check": "dry run: which events he can read from the Pixels Post right now (nothing saved or sent)",
    "giveaway_check": "shows the giveaway: date, prize, result, drafts",
    "community_test": "can he read the community hub's requests? (1 test request) saves only the answer",
    "community_roundup_check": "dry run of the community round-up: shows what would be featured; saves nothing",
    "chain": "which AI helpers he uses and why the others are out (no requests are made)",
    "probe": "tests the AI helpers that are not in use now",
    "archive_backlog": "archives old drafts and queued posts from before a cutoff date, after a backup of the notebook; needs archive_backlog:YYYY-MM-DD",
}

SECRET_RES = (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"), re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b"), re.compile(r"\bxflux_[A-Za-z0-9_-]{6,}"),
              re.compile(r"\b(?:sk|gsk|nvapi|AIza|hf|ghp|github_pat|sess|key)[-_][A-Za-z0-9_-]{16,}"), re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
              re.compile(r"(?i)(?:token|secret|password|api[_-]?key|authorization)\s*[=:]\s*\S{6,}"))


def scrub(text):
    out = str(text or "")
    for rx in SECRET_RES:
        out = rx.sub("[secret removed]", out)
    return out


def clip(text, n):
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def data_dir():
    return os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")


def now_sast(now=None):
    return (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(SAST)


def stamp(now=None):
    n = now_sast(now)
    return "%s %d %s %d, %s SAST" % (calendar.DAYS[n.weekday()], n.day, n.strftime("%b"), n.year, n.strftime("%H:%M"))


def long_stamp(now=None):
    n = now_sast(now)
    return "%s %d %s %d, %s SAST (UTC+2)" % (n.strftime("%A"), n.day, n.strftime("%B"), n.year, n.strftime("%H:%M"))


# ---- the read-only tracker ----
class Tracker:
    def __init__(self, path=None):
        self.path = path or os.environ.get("PIXIN_TRACKER_DB") or os.path.join(data_dir(), "tracker.db")
        self.con = None
        self.error = ""
        if not os.path.exists(self.path):
            self.error = "I have no notebook yet (nothing has run on this volume)"
            return
        try:
            self.con = sqlite3.connect("file:%s?mode=ro" % self.path, uri=True, timeout=5)
            self.con.row_factory = sqlite3.Row
            self.con.execute("PRAGMA query_only = 1")
        except sqlite3.Error as err:
            self.error = "the tracker could not be opened read-only (%s)" % str(err)[:80]
            self.con = None

    def all(self, sql, params=()):
        if not self.con:
            return []
        try:
            return [dict(r) for r in self.con.execute(sql, params).fetchall()]
        except sqlite3.Error:
            return []                                   # a table that does not exist yet = no rows

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def get(self, key, default=None):
        r = self.one("SELECT value FROM meta WHERE key = ?", (key,))
        return r["value"] if r else default

    def quick_check(self):
        if not self.con:
            return self.error or "not open"
        try:
            return self.con.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.Error as err:
            return str(err)[:80]

    def close(self):
        if self.con:
            self.con.close()


def read_json(name, default=None):
    try:
        with open(os.path.join(data_dir(), name), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def env_info():
    """{set: [names], unset: [names], values: {non-secret settings}} written at boot (the tool's own environment is filtered: it cannot see the real one)."""
    return read_json("env-info.json", {}) or {}


def apply_settings(info):
    """The calendar's own settings, as the night engine has them (this process has a filtered environment)."""
    v = (info or {}).get("values") or {}
    try:
        calendar.BEGINNER_EVERY_WEEKS = int(v.get("PIXIN_BEGINNER_TIP_EVERY_WEEKS") or calendar.BEGINNER_EVERY_WEEKS)
        calendar.COMMUNITY_EVERY = int(v.get("PIXIN_COMMUNITY_EVERY") or calendar.COMMUNITY_EVERY)
    except (TypeError, ValueError):
        pass


def utc(text):
    try:
        return datetime.datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def ago(then, now):
    if not then:
        return "never"
    s = max(0, (now - then).total_seconds())
    if s < 90:
        return "%d s ago" % s
    if s < 5400:
        return "%d min ago" % (s // 60)
    if s < 172800:
        return "%d h ago" % (s // 3600)
    return "%d days ago" % (s // 86400)


# ---- the sections ----
def sec_now(ctx):
    n = ctx["now"]
    today = n.date()
    lines = ["Today is %s." % long_stamp(n), "ISO week %d." % today.isocalendar()[1]]
    sat = today + datetime.timedelta(days=(5 - today.weekday()) % 7)
    lines.append("This Saturday (%s): %s." % (calendar.pretty(sat), saturday_kind(sat)))
    nxt = next((sat + datetime.timedelta(days=7 * i) for i in range(0, 12) if calendar.community_saturday(sat + datetime.timedelta(days=7 * i))), None)
    if nxt:
        lines.append("Next community round-up Saturday: %s." % calendar.pretty(nxt))
    lines.append("Night steps run 01:00-03:30 SAST, the approval list is sent at 04:30 SAST.")
    return "\n".join(lines)


def saturday_kind(d):
    s = calendar.slots_for(d)[1]["slot"]
    return {"beginner_tip": "beginner tip", "community_roundup": "community requests round-up", "hints_or_board": "hints and tips"}.get(s, s)


def sec_ama(ctx):
    t = ctx["tracker"]
    rows = t.all("SELECT n, title, status, published, source, date_source, reminded FROM amas ORDER BY n")
    if not rows:
        return "No AMA or live stream has been found yet."
    tr = t.all("SELECT ama_n, chars, got, used FROM transcripts ORDER BY id")
    out = []
    for r in rows[-12:]:
        when = utc(r["published"])
        day = (when + datetime.timedelta(hours=2)).strftime("%a %d %b %Y") if when else "date unknown"
        mine = [x for x in tr if x["ama_n"] == r["n"]]
        tx = ""
        if mine:
            tx = "; transcript %s chars, %s" % (mine[-1]["chars"], "recap made or tried" if mine[-1]["used"] else "NOT used yet (recap waiting)")
        out.append("%d [%s] %s | aired %s (%s)%s | last reminder %s" % (r["n"], r["status"], clip(r["title"], 55), day, r["date_source"] or "unknown source", tx, r["reminded"] or "none"))
    return "AMAs (waiting = no transcript yet; got = transcript stored):\n" + "\n".join(out)


def nocode(text):
    """Topics may carry internal codes (week codes like 2026-W48): the chat must not show them."""
    return re.sub(r"\s*\b20\d\d-W\d{2}\b", "", text or "").strip()


def sec_queue(ctx):
    t = ctx["tracker"]
    day = t.get("list_day") or ctx["now"].strftime("%Y-%m-%d")
    items = t.all("SELECT number, kind, status, topic FROM items WHERE day = ? ORDER BY COALESCE(number, 9999), id", (day,))
    out = ["Approval list of %s: %d item(s)." % (day, len(items))]
    for it in items[:14]:
        out.append("%s. %s [%s] %s" % (it["number"] or "-", it["kind"], it["status"], clip(nocode(it["topic"]), 50)))
    ready = t.all("SELECT id, kind, platform, topic, decided FROM items WHERE status = 'approved' AND kind IN ('post', 'news', 'thread', 'wiki_article', 'mention_reply') ORDER BY decided DESC LIMIT 12")
    out.append("Ready to post (approved, not yet marked posted): %d%s" % (len(ready), ": " + "; ".join(clip(nocode(r["topic"]), 30) for r in ready[:8]) if ready else "."))
    if ready:
        out.append("To clear Ready to post: on Telegram type posted all (or posted N). The chat cannot do it. Do not show item codes like #25 to the owner; say the topic.")
    pend = t.one("SELECT COUNT(*) AS c FROM items WHERE status = 'pending'")
    out.append("Pending decisions in total: %d." % (pend or {}).get("c", 0))
    return "\n".join(out)


def sec_calendar(ctx):
    today = ctx["now"].date()
    out = ["Next 10 days (every day: the daily post + one themed slot):"]
    for i in range(10):
        d = today + datetime.timedelta(days=i)
        s = calendar.slots_for(d)[1]
        out.append("%s: %s" % (calendar.pretty(d), s["label"].split(" (")[0]))
    out.append("Saturday rotation: beginner tip every other Saturday from 28 Nov; the other Saturdays alternate community round-up (5 Dec, 2 Jan ...) and hints.")
    return "\n".join(out)


def sec_events(ctx):
    rows = ctx["tracker"].all("SELECT n, title, day, hm, status, alerted, reminded FROM events WHERE status = 'open' ORDER BY day, hm")
    if not rows:
        return "No open events. He looks in the Pixels Post and the @pixels_online posts every night."
    return "Open events:\n" + "\n".join("%d. %s | %s %s | alert %s, reminder %s" % (r["n"], clip(r["title"], 50), r["day"] or "date unknown", (r["hm"] + " SAST") if r["hm"] else "time unknown",
                                                                                "sent" if r["alerted"] else "waiting", {0: "waiting", 1: "sent", 2: "missed"}.get(r["reminded"], "?")) for r in rows[:10])


def sec_giveaway(ctx):
    t = ctx["tracker"]
    rows = t.all("SELECT n, date, ends, prize, runner_prizes, reminded FROM giveaways ORDER BY date DESC LIMIT 2")
    if not rows:
        return "No giveaway is set up. Lizzy tells him the date in Telegram: giveaway 2026-12-12."
    out = []
    for g in rows:
        d = t.one("SELECT winners FROM giveaway_draws WHERE giveaway_n = ? AND method = 'manual' ORDER BY id DESC LIMIT 1", (g["n"],))
        winners = ", ".join("%s @%s" % ("winner" if w["place"] == 1 else "runner-up", w["handle"]) for w in json.loads((d or {}).get("winners") or "[]")) or "not told yet"
        out.append("Giveaway %d: starts %s%s | prize: %s | runner-up prizes: %s | reminder %s | result: %s" % (g["n"], g["date"], (", ends " + g["ends"]) if g["ends"] else "", g["prize"] or "NOT GIVEN YET",
                                                                                                   g["runner_prizes"] or "not given", "sent" if g["reminded"] else "not yet", winners))
    return "\n".join(out)


def sec_roundup(ctx):
    t, n = ctx["tracker"], ctx["now"]
    today = n.strftime("%Y-%m-%d")
    d = n.date()
    nxt = next((d + datetime.timedelta(days=i) for i in range(0, 60) if calendar.community_saturday(d + datetime.timedelta(days=i))), None)
    used = (t.one("SELECT n FROM counters WHERE day = ? AND name = 'community_api'", (today,)) or {}).get("n", 0)
    snap = t.get("community_snapshot")
    featured = t.get("community_featured")
    lines = ["Next round-up Saturday: %s (the community hub is called ONLY that night: robots.txt + 3 requests)." % (calendar.pretty(nxt) if nxt else "none soon"),
             "Hub requests made today: %d of 3." % used, "Last hub test result: %s." % (t.get("community_read") or "never run (PIXIN_RUN_ONCE=community_test)"),
             "Last hub call: %s." % (t.get("community_api_last") or "never"), "Last approved round-up snapshot: %s." % (json.loads(snap).get("day") if snap else "none yet"),
             "Requests already featured: %d." % (len(json.loads(featured)) if featured else 0)]
    items = t.all("SELECT slot, kind, status FROM items WHERE slot LIKE 'community%' ORDER BY id DESC LIMIT 4")
    if items:
        lines.append("Latest round-up items: " + "; ".join("%s [%s]" % (i["slot"], i["status"]) for i in items))
    return "\n".join(lines)


def sec_lastrun(ctx):
    t, n = ctx["tracker"], ctx["now"]
    out = []
    for back in (0, 1):
        day = (n - datetime.timedelta(days=back)).strftime("%Y-%m-%d")
        runs = t.all("SELECT step, status, detail, finished FROM runs WHERE day = ? ORDER BY finished", (day,))
        if not runs:
            out.append("%s: no night step recorded." % day)
            continue
        bad = [r for r in runs if r["status"] != "done"]
        out.append("%s: %d step(s) done%s." % (day, len(runs) - len(bad), (", %d NOT OK: " % len(bad)) + "; ".join("%s %s (%s)" % (r["step"], r["status"], clip(r["detail"], 70)) for r in bad) if bad else ", all OK"))
    hb = heartbeat_age(ctx)
    out.append("The night engine's last sign of life: %s." % (hb if hb else "none found"))
    out.append("The approval list was last sent for: %s." % (ctx["tracker"].get("list_day") or "never"))
    return "\n".join(out)


def heartbeat_age(ctx):
    try:
        with open(os.path.join(data_dir(), "heartbeat"), "r", encoding="utf-8") as fh:
            ts = float(fh.read().strip())
    except (OSError, ValueError):
        return ""
    return ago(datetime.datetime.fromtimestamp(ts, datetime.timezone.utc), ctx["now"])


def heartbeat_seconds(ctx):
    try:
        with open(os.path.join(data_dir(), "heartbeat"), "r", encoding="utf-8") as fh:
            return max(0.0, ctx["now"].timestamp() - float(fh.read().strip()))
    except (OSError, ValueError):
        return None


def sec_models(ctx):
    cfg = read_json("models.json", {}) or {}
    sel = cfg.get("selection") or {}
    if not sel.get("primary"):
        return "No model chain yet: models.json has no selection. Check the provider keys (section variables) and the deploy log, filter 'pixin-probe'."
    chain = [c for c in ([sel["primary"]] + list(sel.get("fallbacks") or [])) if isinstance(c, dict) and c.get("provider") != "gemini"]
    if not chain:
        return "No model chain yet: models.json has no selection. Check the provider keys (section variables) and the deploy log, filter 'pixin-probe'."
    out = ["Chat/night chain (in this order): " + " > ".join("%s/%s" % (c.get("provider"), c.get("model")) for c in chain)]
    try:
        age = ago(datetime.datetime.fromtimestamp(os.path.getmtime(os.path.join(data_dir(), "models.json")), datetime.timezone.utc), ctx["now"])
        out.append("The chain was last tested %s." % age)
    except OSError:
        pass
    led = read_json("probe_usage.json", {}) or {}
    calls = led.get("calls") or {}
    night = {k[6:]: v for k, v in calls.items() if k.startswith("night:")}
    if night:
        out.append("Night model calls today (budget %s per provider): %s." % ((env_info().get("values") or {}).get("PIXIN_NIGHT_DAILY_CALLS") or "30", ", ".join("%s %d" % kv for kv in sorted(night.items()))))
    slow = read_json("llm-slow.json", {}) or {}
    live = {p: u for p, u in slow.items() if isinstance(u, (int, float)) and u > ctx["now"].timestamp()}
    if live:
        out.append("Skipped for now because they timed out: " + ", ".join("%s (another %d min)" % (p, (u - ctx["now"].timestamp()) // 60) for p, u in live.items()) + ".")
    info = env_info()
    keys = [n for n in (info.get("set") or []) if n.endswith("_API_KEY") or n.endswith("_API_TOKEN")]
    out.append("Provider keys set: %s." % (", ".join(keys) or "none"))
    return "\n".join(out)


PROBLEM_RE = re.compile(r"(?i)failed|traceback|error|timed out|could not|refused|stopped|dropped|unreadable|not available|BLOCKED|no model")


def recent_problems(hours=24, now=None, limit=12):
    """-> (count, [(time, line)]) of the problem lines of the last `hours` hours in both log files, scrubbed, de-duplicated (the same message with other numbers counts once)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(hours=hours)
    seen, found, count = {}, [], 0
    for name in ("night", "run-once"):
        for p in logfile.files(name):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.read().splitlines()
            except OSError:
                continue
            for line in lines[-4000:]:
                m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z (.*)$", line)
                if not m or not PROBLEM_RE.search(m.group(2)):
                    continue
                when = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
                if when < cutoff:
                    continue
                key = re.sub(r"\d+", "#", m.group(2))[:80]
                count += 1
                if key in seen:
                    seen[key][2] += 1
                    seen[key][0] = when
                else:
                    seen[key] = [when, scrub(m.group(2)), 1]
    found = sorted(seen.values(), key=lambda x: x[0], reverse=True)[:limit]
    return count, found


def sec_errors(ctx):
    count, found = recent_problems(24, ctx["now"])
    if not found:
        return "No problem lines in his own logs in the last 24 hours (night engine and one-off jobs)."
    out = ["%d problem line(s) in the last 24 hours (newest first, repeats counted once):" % count]
    for when, line, n in found:
        out.append("%s%s | %s" % (when.astimezone(SAST).strftime("%d %b %H:%M"), (" x%d" % n) if n > 1 else "", clip(line, 170)))
    return "\n".join(out)


def sec_versions(ctx):
    info = ""
    try:
        with open("/opt/pixin/BUILD_INFO", "r", encoding="utf-8") as fh:
            info = fh.read()
    except OSError:
        pass
    m = re.search(r"commit=([0-9a-f]{7,40})", info)
    out = ["Pixin (this service) is running commit %s." % (m.group(1)[:7] if m else "unknown")]
    door = ctx.get("door")
    if door:
        try:
            h = door.health()
            out.append("The website is running commit %s (door answered)." % (h.get("commit") or "unknown"))
        except Exception as err:
            out.append("The website did not answer (%s)." % clip(err, 80))
    else:
        out.append("The website's commit is not available here.")
    out.append("Compare with the latest commits on github.com/PixelsDojo/pixin and /pixelsdojo (main).")
    return "\n".join(out)


def sec_jobs(ctx):
    mark = read_json("run-once.json", {}) or {}
    val = (env_info().get("values") or {}).get("PIXIN_RUN_ONCE") or ""
    out = ["Set the Railway variable PIXIN_RUN_ONCE on the pixin service to one of these; the result goes to the deploy log (filter 'pixin-run-once'). To run the same one again add :2, :3 ... Delete the variable when done.",
           "Current value: %s. Last run: %s." % (val or "(not set)", ("%s, started %s, %s" % (mark.get("value"), mark.get("started"), mark.get("status"))) if mark else "none recorded")]
    out += ["%s: %s" % (k, v) for k, v in JOB_HELP.items()]
    return "\n".join(out)


def sec_variables(ctx):
    info = env_info()
    if not info:
        return "The variable list is written when the service boots; it is not there yet."
    values = info.get("values") or {}
    return ("Variables that are SET (names only, never values): %s.\nNot set: %s.\nSettings (not secret): %s" % (
        ", ".join(info.get("set") or []) or "none", ", ".join(info.get("unset") or []) or "none", ", ".join("%s=%s" % kv for kv in sorted(values.items())) or "none"))


# ---- the doctor ----
def check(level, label, msg, fix=""):
    return {"level": level, "label": label, "msg": msg, "fix": fix}


def run_checks(ctx):
    t, now = ctx["tracker"], ctx["now"]
    info = env_info()
    names = set(info.get("set") or [])
    out = []
    # 1. is the night engine alive
    hb = heartbeat_seconds(ctx)
    if hb is None:
        out.append(check("warn", "My night work", "I cannot tell yet if I am running (I may have just started)", "Wait 2 minutes and type status again. If it still says this, redeploy the pixin service in Railway"))
    elif hb > HEARTBEAT_STALE_S:
        out.append(check("fail", "My night work", "I have not been running for %s" % ago(now - datetime.timedelta(seconds=hb), now).replace(" ago", ""), "Redeploy the pixin service in Railway. If it stays stopped, send this to Claude: the pixin deploy log with 'pixin-night' in the filter"))
    else:
        out.append(check("ok", "My night work", "running"))
    # 2. Telegram variables
    if info:
        if "PIXIN_TELEGRAM_BOT_TOKEN" not in names or "PIXIN_TELEGRAM_CHAT_ID" not in names:
            out.append(check("fail", "Telegram", "I am missing my Telegram login details, so I cannot send you anything", "In Railway, on the pixin service, set PIXIN_TELEGRAM_BOT_TOKEN and PIXIN_TELEGRAM_CHAT_ID"))
        else:
            out.append(check("ok", "Telegram", "set up"))
    # 3. the website's door
    door = ctx.get("door")
    if door:
        try:
            h = door.health()
            out.append(check("ok", "The website link", "working (site version %s)" % (h.get("commit") or "unknown")))
        except Exception as err:
            out.append(check("fail", "The website link", "I cannot reach the website, so I cannot save wiki drafts", "Open pixelsdojo.xyz to see if the site is up. If it is, the PIXIN_WIKI_TOKEN must be the same on the site and on the pixin service in Railway (%s)" % clip(scrub(err), 60)))
    # 4. last nights
    today = now.strftime("%Y-%m-%d")
    yest = (now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    failed = []
    for day in (yest, today):
        for r in t.all("SELECT step, status, detail FROM runs WHERE day = ? AND status != 'done'", (day,)):
            failed.append("%s %s: %s" % (day[5:], r["step"], clip(r["detail"], 80)))
    if failed:
        out.append(check("fail", "Last night's work", "some of it did not finish (" + "; ".join(failed[:4]) + ")", "Type list to see what I did make. To run it all again, set PIXIN_RUN_ONCE=night_now:2 in Railway"))
    else:
        out.append(check("ok", "Last night's work", "finished fine"))
    if (now.hour, now.minute) >= (4, 40) and t.con and t.get("list_day") != today and t.all("SELECT 1 FROM runs WHERE day = ?", (today,)):
        out.append(check("fail", "Today's list", "I did not send your list this morning", "Type list and I will send it now"))
    # 5. AMA transcripts
    for r in t.all("SELECT t.id, t.ama_n, t.got, a.title FROM transcripts t LEFT JOIN amas a ON a.n = t.ama_n WHERE t.used = 0"):
        got = utc(r["got"])
        if got and (now - got) > datetime.timedelta(hours=26):
            out.append(check("fail", "AMA %s recap" % r["ama_n"], "I have had the transcript for %s but no recap came out" % ago(got, now).replace(" ago", ""),
                             "In Railway, set PIXIN_RUN_ONCE=ama_content:2 (a new number each time). I carry on from where I stopped"))
    waiting = t.all("SELECT n, title FROM amas WHERE status = 'waiting'")
    if waiting:
        out.append(check("info", "AMA transcripts", "I am waiting for the transcript of " + "; ".join("%d %s" % (r["n"], clip(r["title"], 35)) for r in waiting[:3]), "Send it in Telegram, or on the site in the admin page, Pixin tab"))
    # 6. one-off jobs
    mark = read_json("run-once.json", {}) or {}
    if mark.get("status") == "started":
        st = utc((mark.get("started") or "").replace(" UTC", ""))
        if st and (now - st) > datetime.timedelta(minutes=70):
            out.append(check("warn", "The extra job I was asked to run", "it started %s and never said it finished" % ago(st, now), "Run it again with a new number in Railway: PIXIN_RUN_ONCE=%s:2" % mark.get("job")))
    tj = read_json("telegram-job.json", {}) or {}
    if tj.get("status") == "started":                                    # a job started with "run <word>" in Telegram that never said it ended
        st = utc((tj.get("started") or "").replace(" UTC", ""))
        if st and (now - st) > datetime.timedelta(minutes=75):
            out.append(check("warn", "The job you started in Telegram", "\"%s\" started %s and never said it finished" % (tj.get("word") or tj.get("job"), ago(st, now)), "Type run %s to try again. If I say I am busy, redeploy the pixin service in Railway" % (tj.get("word") or "night")))
    # 7. models
    cfg = read_json("models.json", {}) or {}
    if not (cfg.get("selection") or {}).get("primary"):
        out.append(check("fail", "My writing helpers", "I have no writing helper set up", "Check that at least one AI key is set in Railway (ask me: show the variables)"))
    else:
        out.append(check("ok", "My writing helpers", "%d ready, first choice %s" % (1 + len(cfg["selection"].get("fallbacks") or []), cfg["selection"]["primary"].get("provider"))))
        try:
            age_h = (now.timestamp() - os.path.getmtime(os.path.join(data_dir(), "models.json"))) / 3600.0
            if age_h > 48:
                out.append(check("warn", "My writing helpers", "I last tested them %d hours ago" % age_h, "To test them now, set PIXIN_RUN_ONCE=probe:2 in Railway"))
        except OSError:
            pass
    cap = int((info.get("values") or {}).get("PIXIN_NIGHT_DAILY_CALLS") or 30)
    calls = ((read_json("probe_usage.json", {}) or {}).get("calls") or {})
    spent = [k[6:] for k, v in calls.items() if k.startswith("night:") and v >= cap]
    if spent:
        out.append(check("warn", "My writing helpers", "%s used up their daily limit (%d requests). The next one takes over, and it resets at 02:00 South African time" % (", ".join(spent), cap), ""))
    slow = [p for p, u in (read_json("llm-slow.json", {}) or {}).items() if isinstance(u, (int, float)) and u > now.timestamp()]
    if slow:
        out.append(check("info", "My writing helpers", "I am skipping %s for a while because it was too slow" % ", ".join(slow)))
    # 8. xflux
    if info and "XFLUX_API_KEY" not in names:
        out.append(check("info", "Reading X", "I cannot read X posts because that key is not set"))
    # 8b. Google Drive (optional): one quiet line
    try:
        miss = [v for v in ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN", "GDRIVE_ROOT_FOLDER_ID") if v not in names] if info else []   # names only: this module never imports the Drive tool
        if info and miss:
            out.append(check("info", "Google Drive", "not set up, so approved posts are not saved to Drive (this is fine)"))
        elif info:
            last = json.loads(t.get("drive_last", "{}") or "{}") if hasattr(t, "get") else {}
            if last.get("ok") is False:
                out.append(check("warn", "Google Drive", "the last save failed (%s)" % clip(last.get("why", ""), 100), "Type status again after the next approval; if it keeps failing, make a new Drive key (see the manual)"))
    except Exception:
        pass
    # 8c. posting to X by himself (optional)
    try:
        xp = (info.get("values") or {}).get("X_POSTING", "").strip().lower() if info else ""
        if info and xp in ("on", "1", "true", "yes"):
            oauth2 = "X_CLIENT_ID" in names and "X_REFRESH_TOKEN" in names
            oauth1 = all(v in names for v in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"))
            if oauth2 or oauth1:
                miss = []
            elif any(v in names for v in ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN")) or not any(v in names for v in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN_SECRET")):
                miss = [v for v in ("X_CLIENT_ID", "X_REFRESH_TOKEN") if v not in names]
            else:
                miss = [v for v in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET") if v not in names]
            if miss:
                out.append(check("warn", "Posting to X", "it is switched on but these X posting variables are missing: %s" % ", ".join(miss), "Add them in Railway on the pixin service"))
            else:
                out.append(check("info", "Posting to X", "it is on: I post your approved X posts in the daytime (at most 3 a day)"))
    except Exception:
        pass
    # 9. disk and tracker
    try:
        free = shutil.disk_usage(data_dir() if os.path.isdir(data_dir()) else "/").free / 1048576.0
        if free < 100:
            out.append(check("fail", "Storage space", "only %d MB is left" % free, "In Railway, make the pixin volume bigger"))
        elif free < 300:
            out.append(check("warn", "Storage space", "%d MB is left" % free, "Think about making the pixin volume bigger in Railway"))
    except OSError:
        pass
    qc = t.quick_check()
    if t.con and qc != "ok":
        out.append(check("fail", "My memory", "my notebook may be damaged (%s)" % clip(qc, 80), "Do not delete the volume. Ask Claude for help and say this"))
    # 10. giveaway
    g = t.one("SELECT date, prize FROM giveaways ORDER BY date DESC LIMIT 1")
    if g:
        try:
            days = (datetime.date.fromisoformat(g["date"]) - now.date()).days
            if 0 <= days <= 7 and not g["prize"]:
                out.append(check("warn", "Giveaway", "it starts in %d day(s) and I do not have the prize yet" % days, "Type: giveaway prize: <the prize>"))
        except ValueError:
            pass
    # 11. events
    for e in t.all("SELECT n, title, day, hm FROM events WHERE status = 'open' AND day != '' AND hm = ''"):
        try:
            d = (datetime.date.fromisoformat(e["day"]) - now.date()).days
        except ValueError:
            continue
        if 0 <= d <= 2:
            out.append(check("warn", "Event %d" % e["n"], "%s is in %d day(s) and I do not know the start time, so I cannot remind you" % (clip(e["title"], 35), d), "Type: event time %d 17:00" % e["n"]))
    # 12. round-up
    tomorrow = now.date() + datetime.timedelta(days=1)
    if calendar.community_saturday(tomorrow) or calendar.community_saturday(now.date()):
        res = t.get("community_read") or ""
        if not res.startswith("yes"):
            out.append(check("warn", "Community round-up", "it is planned for %s but I could not read the community hub the last time I tried" % ("tonight" if calendar.community_saturday(now.date()) else "tomorrow night"), "To test it, set PIXIN_RUN_ONCE=community_roundup_check:4 in Railway"))
        else:
            out.append(check("info", "Community round-up", "I will write it %s at about 02:00" % ("tonight" if calendar.community_saturday(now.date()) else "tomorrow night")))
    # 13. problems in his logs
    count, found = recent_problems(24, now, 3)
    if count:
        out.append(check("info", "My notes", "I wrote down %d problem(s) in the last day. The newest: %s" % (count, clip(found[0][1], 110)), "Ask me: what went wrong lately?"))
    # 14. old pending decisions
    old = t.one("SELECT COUNT(*) AS c FROM items WHERE status = 'pending' AND day < ?", ((now - datetime.timedelta(days=2)).strftime("%Y-%m-%d"),))
    if old and old["c"]:
        out.append(check("info", "Old items", "%d thing(s) from earlier days still wait for your yes or no" % old["c"], "Type list to see them, or say no to the old ones"))
    return out


def doctor_text(ctx):
    """The health check in plain words: a greeting with the weekday and date, one line saying how things are, then each thing that needs a look with what to do."""
    checks = run_checks(ctx)
    order = {"fail": 0, "warn": 1, "info": 2, "ok": 3}
    checks.sort(key=lambda c: order[c["level"]])
    nf, nw = sum(1 for c in checks if c["level"] == "fail"), sum(1 for c in checks if c["level"] == "warn")
    todo = nf + nw
    head = "Hi Lizzy, it is %s. %s" % (words.weekday_date(ctx["now"]), "Everything looks fine ✅" if not todo else ("I found %d thing%s to look at." % (todo, "" if todo == 1 else "s")))
    lines = [head]
    for c in checks:
        if c["level"] == "ok":
            continue
        mark = {"fail": "🔴", "warn": "🟡", "info": "ℹ️"}[c["level"]]
        lines.append("%s %s: %s.%s" % (mark, c["label"], c["msg"].rstrip("."), (" " + c["fix"].rstrip(".") + ".") if c["fix"] else ""))
    oks = [c["label"] for c in checks if c["level"] == "ok"]
    if oks:
        lines.append("All good: " + ", ".join(oks) + ".")
    for note in behaviour.warning_lines():
        lines.append("🟡 Behaviour file: " + note)
    return "\n".join(lines)


def sec_doctor(ctx):
    return doctor_text(ctx)


def _article_text(article, limit=1800):
    """The wiki draft that is waiting in an item (title, summary, then its blocks as plain text), shortened."""
    if not isinstance(article, dict):
        return ""
    out = ["WIKI DRAFT: %s" % article.get("title", ""), article.get("summary", "")]
    for b in article.get("blocks") or []:
        kind = b.get("type")
        if kind in ("h2", "h3"):
            out.append("## " + str(b.get("text", "")))
        elif kind in ("ul", "ol"):
            out += ["- " + str(i) for i in b.get("items") or []]
        elif b.get("text"):
            out.append(str(b["text"]))
    return ("\n".join(x for x in out if x))[:limit]


def sec_draft(ctx):
    """READ-ONLY: a draft that is waiting in the approval list, in full (the text the owner would approve), with its doubts in plain words. Without a number: what is waiting."""
    t = ctx["tracker"]
    day = t.get("list_day") or ctx["now"].strftime("%Y-%m-%d")
    n = ctx.get("item")
    if not n:
        rows = t.all("SELECT number, kind, platform, topic FROM items WHERE day = ? AND status = 'pending' ORDER BY COALESCE(number, 9999), id", (day,))
        if not rows:
            return "Nothing is waiting in the approval list of %s." % day
        return "Waiting in the approval list of %s:\n%s\nAsk again with the number (item) to read one in full." % (
            day, "\n".join("%s. %s - %s" % (r["number"] or "-", words.KIND_WORDS.get(r["kind"], r["kind"]), clip(r["topic"], 50)) for r in rows[:14]))
    row = t.one("SELECT * FROM items WHERE day = ? AND number = ? ORDER BY (status = 'pending') DESC, id DESC LIMIT 1", (day, int(n)))
    if not row:
        return "Number %s is not on the approval list of %s." % (n, day)
    try:
        flags = json.loads(row["flags"] or "[]")
    except ValueError:
        flags = []
    try:
        payload = json.loads(row["payload"]) if row["payload"] else {}
    except ValueError:
        payload = {}
    kind = words.KIND_WORDS.get(row["kind"], row["kind"])
    out = ["Number %s (%s, %s) of %s:" % (row["number"], kind, row["status"], day), row["text"]]
    if row["link"] and row["link"] not in row["text"]:
        out.append(row["link"])
    doubts, notes = words.plain_flags(flags)
    out += ["Doubt: " + d for d in doubts] + ["Note: " + x for x in notes]
    art = _article_text((payload or {}).get("article"))
    if art:
        out.append(art)
    if row["writer"]:
        out.append("Written by %s%s." % (row["writer"], (", checked by %s" % row["checker"]) if row["checker"] else ", not checked by a second model"))
    return "\n".join(out)


def _read_text_file(name, missing):
    try:
        with open(os.path.join(data_dir(), name), "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return missing


def sec_manual(ctx):
    """The short manual (written at boot from the code by manual.py; the full one is the WebUI file "Pixin manual.md")."""
    return _read_text_file("manual-short.txt", "The manual is written when the service boots; it is not there yet. Wait two minutes and ask again.")


def sec_fix(ctx):
    """How to fix Pixin without Claude chat (short; the full guide is in the WebUI file "Pixin manual.md")."""
    return _read_text_file("fix-short.txt", "The how-to-fix guide is written when the service boots; it is not there yet. Wait two minutes and ask again.")


def sec_behaviour(ctx):
    """Which behaviour files are in use, and any file that was rejected for the built-in text. Read-only."""
    return behaviour.report()


SECTION_FUNCS = {"doctor": sec_doctor, "now": sec_now, "ama": sec_ama, "queue": sec_queue, "calendar": sec_calendar, "events": sec_events, "giveaway": sec_giveaway, "roundup": sec_roundup,
                 "lastrun": sec_lastrun, "models": sec_models, "errors": sec_errors, "versions": sec_versions, "jobs": sec_jobs, "variables": sec_variables, "manual": sec_manual, "fix": sec_fix,
                 "draft": sec_draft, "behaviour": sec_behaviour}


def make_ctx(now=None, door=None, tracker_path=None, item=None):
    info = env_info()
    apply_settings(info)
    return {"now": now_sast(now), "tracker": Tracker(tracker_path), "door": door, "item": item}


def section(name, now=None, door=None, tracker_path=None, item=None):
    """One section as plain text, with today's date on the first line. Unknown name: the list of sections. Never raises."""
    name = str(name or "doctor").strip().lower()
    if name not in SECTION_FUNCS:
        return "Unknown section. Use one of: " + ", ".join(SECTIONS) + "."
    try:
        item = int(item) if item not in (None, "") else None
    except (TypeError, ValueError):
        item = None
    ctx = make_ctx(now, door, tracker_path, item)
    try:
        body = SECTION_FUNCS[name](ctx)
    except Exception as err:                                           # a bug here must never break the chat
        body = "That section failed (%s)." % type(err).__name__
    finally:
        ctx["tracker"].close()
    head = "[Now: %s]" % stamp(ctx["now"])
    if ctx["tracker"].error and name not in ("now", "calendar", "jobs", "variables", "models", "errors", "versions", "manual", "fix"):
        body = ctx["tracker"].error + "\n" + body
    return clip_out(scrub(head + "\n" + body))


def clip_out(text):
    return text if len(text) <= MAX_OUT else text[:MAX_OUT].rstrip() + "\n(shortened; ask for one section at a time)"


def now_text(now=None):
    ctx = make_ctx(now)
    try:
        return "[Now: %s]\n%s" % (stamp(ctx["now"]), sec_now(ctx))
    finally:
        ctx["tracker"].close()


def heartbeat(path=None, now=None):
    """The night engine's sign of life (every tick). Never raises."""
    try:
        p = path or os.path.join(data_dir(), "heartbeat")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("%d" % (now if now is not None else time.time()))
    except Exception:
        pass
