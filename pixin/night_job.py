#!/usr/bin/env python3
"""One-off jobs for PIXIN_RUN_ONCE (results in the deploy log): night_now, xflux_test, tracker, queue, voice_guide, telegram_test.
  night_now      run every night step for today NOW and send the approval list to Telegram now (for testing; the real list goes at 04:30 SAST)
  xflux_test     call xflux twice (the account, then its timeline) and show what came back, so a wrong path or key is visible. Uses 2 of the 25 daily calls.
  tracker        what the tracker holds: ledger, idea bank, today's items, the xflux counter
  queue          today's list as it would be sent, without sending it
  voice_guide    study the Pixels Dojo X posts through xflux now and draft the voice guide (up to PIXIN_VOICE_STUDY_CALLS calls)
  telegram_test  send one test message to your chat and say which bot answered (the token is never shown)
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from night import approvals, calendar, runner, telegram, voice, xflux  # noqa: E402


def out(line):
    print(line, flush=True)


def job_night_now(eng, day):
    eng.run_steps(day, only_due=False)
    eng.send_list(day)
    items = eng.store.items_for(day)
    for it in items:
        out("item %s: %s/%s [%s] flags=%d written=%s checked=%s" % (it["number"] or "-", it["slot"], it["kind"], it["status"], len(it["flags"]), it["writer"], it["checker"] or "-"))
    out("done: %d items; xflux calls today %d of %d" % (len(items), eng.xf.used_today(), xflux.DAILY_CAP))
    return 0


def job_xflux_test(eng, day):
    xf = eng.xf
    if not xf.key:
        out("XFLUX_API_KEY is not set on this service.")
        return 1
    out("xflux base %s; calls used today before this test: %d of %d" % (xflux.BASE, xf.used_today(), xflux.DAILY_CAP))
    try:
        u = xf.user(voice.HANDLE)
        out("GET user %s: OK. Top-level keys: %s" % (voice.HANDLE, ", ".join(sorted(u.keys()))[:200] if isinstance(u, dict) else type(u).__name__))
        out("  structure: " + xflux.describe(u))
    except Exception as err:
        out("GET user %s failed: %s" % (voice.HANDLE, err))
        return 1
    shown, failed = 0, False
    uid = voice._user_id(u)
    out("  numeric id of %s: %s" % (voice.HANDLE, uid or "NOT FOUND in the answer"))
    # the timeline BY HANDLE is empty for @pixelsdojo on the live API, so the account is read BY ITS NUMERIC ID; at most 3 calls in this test: user + two timelines
    for label, key in (("%s (by id)" % voice.HANDLE, uid), ("pixels_online", "pixels_online")):
        if xf.calls_this_run >= 3 or not key:
            break
        try:
            tweets, cursor, raw = xf.timeline(key)
        except Exception as err:
            out("timeline %s failed: %s (if the path is different, set XFLUX_PATH_TIMELINE; now %s)" % (label, err, os.environ.get("XFLUX_PATH_TIMELINE", "/users/{username}/tweets")))
            failed = True
            continue
        out("timeline %s: %d tweet-like objects recognised; next page cursor: %s" % (label, len(tweets), "yes" if cursor else "no"))
        out("  structure: " + xflux.describe(raw))
        for t in tweets[:3]:
            out("  - %s | %s | likes %s | %s" % (t["id"], t["text"][:80].replace("\n", " "), t["likes"], t["url"]))
        if not tweets:
            out("  No tweets were recognised for %s. The structure line shows what came back; if the path is different, set XFLUX_PATH_TIMELINE (now %s)." % (
                label, os.environ.get("XFLUX_PATH_TIMELINE", "/users/{username}/tweets")))
        shown += len(tweets)
    if failed and not shown:
        out("calls used today: %d of %d" % (xf.used_today(), xflux.DAILY_CAP))
        return 1
    out("calls used today: %d of %d" % (xf.used_today(), xflux.DAILY_CAP))
    return 0


def job_tracker(eng, day):
    st = eng.store
    eng.store.seed()
    led = st.all("SELECT date, platform, topic, link FROM ledger ORDER BY id DESC LIMIT 15")
    out("ledger (newest 15 of %d):" % st.one("SELECT COUNT(*) AS n FROM ledger")["n"])
    for r in led:
        out("  %s | %s | %s | %s" % (r["date"], r["platform"], r["topic"], r["link"]))
    ideas = st.ideas(uncovered_only=False)
    out("idea bank: %d ideas, %d covered" % (len(ideas), sum(1 for i in ideas if i["covered"])))
    for i in ideas:
        out("  [%s] %s%s (%s)" % ("covered" if i["covered"] else "open", i["text"], (" — needs " + i["needs"]) if i["needs"] else "", i["source"]))
    c = {}
    for it in st.items_for(day):
        c[it["status"]] = c.get(it["status"], 0) + 1
    out("today's items: %s" % (", ".join("%d %s" % (n, s) for s, n in sorted(c.items())) or "none"))
    out("xflux calls today: %d of %d" % (st.used(day, xflux.CAP_NAME), xflux.DAILY_CAP))
    return 0


def job_queue(eng, day):
    out(approvals.render_list(eng.store, day))
    return 0


def job_voice_guide(eng, day):
    eng.prepare(day)
    eng.store.put("voice_guide_drafted", "no")
    eng.store.put("voice_xflux_empty", "no")
    eng.store.put("voice_asked", "")
    try:
        os.remove(__import__("night.writer", fromlist=["x"]).VOICE_FILE)
    except OSError:
        pass
    eng.step_voice_guide(day)
    eng.send_list(day)
    out("xflux calls today: %d of %d" % (eng.xf.used_today(), xflux.DAILY_CAP))
    return 0


def job_telegram_test(eng, day):
    if not eng.bot:
        out("Telegram is not set up: add PIXIN_TELEGRAM_BOT_TOKEN and PIXIN_TELEGRAM_CHAT_ID to this service.")
        return 1
    try:
        me = eng.bot._call("getMe", {})
        out("the bot is @%s" % me.get("username"))
        eng.bot.send("Pixin test: your Telegram is connected. From tomorrow your list arrives at 04:30 SAST. Reply 'help' to see what you can answer.")
        out("a test message was sent to chat %s" % eng.bot.chat_id)
        return 0
    except telegram.TelegramError as err:
        out("Telegram test failed: %s" % err)
        return 1


JOBS = {"night_now": job_night_now, "xflux_test": job_xflux_test, "tracker": job_tracker, "queue": job_queue, "voice_guide": job_voice_guide, "telegram_test": job_telegram_test}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    name = argv[0] if argv else ""
    if name not in JOBS:
        out("unknown job '%s'. Jobs: %s" % (name, ", ".join(sorted(JOBS))))
        return 2
    day = calendar.day_str(calendar.now_sast(runner.clock()))
    eng = runner.make_engine(day)
    return JOBS[name](eng, day)


if __name__ == "__main__":
    sys.exit(main())
