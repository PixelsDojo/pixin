#!/usr/bin/env python3
"""One-off jobs for PIXIN_RUN_ONCE (results in the deploy log): night_now, xflux_test, tracker, queue, voice_guide, telegram_test.
  night_now      run every night step for today NOW and send the approval list to Telegram now (for testing; the real list goes at 04:30 SAST)
  xflux_test     call xflux three times (two timelines by handle, one search) and show what came back, so a wrong path or key is visible. Uses 3 of the 25 daily calls.
  tracker        what the tracker holds: ledger, idea bank, today's items, the xflux counter
  queue          today's list as it would be sent, without sending it
  ready_check    why does the WebUI file area show nothing: the path of "Ready to post.md", whether it exists, owner/permissions, the WebUI's workspace folders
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
    eng.ama_reminders(day, force=True)
    items = eng.store.items_for(day)
    for it in items:
        out("item %s: %s/%s [%s] flags=%d written=%s checked=%s" % (it["number"] or "-", it["slot"], it["kind"], it["status"], len(it["flags"]), it["writer"], it["checker"] or "-"))
    out("done: %d items; xflux calls today %d of %d" % (len(items), eng.xf.used_today(), xflux.DAILY_CAP))
    return 0


def job_catchup(eng, day):
    """Catch up recent Pixels Post issues that were marked seen before drafts were made. Nothing is posted."""
    n = 4
    raw = (os.environ.get("PIXIN_CATCHUP") or "").strip()
    if raw.isdigit():
        n = int(raw)
    reply = eng.catchup_now(str(n))
    out(reply)
    return 0


def job_news(eng, day):
    """The first night step on its own: read the Pixels Post, note what is new, and look for announced events."""
    eng.prepare(day)
    eng.step_news(day)
    out("news: done for %s" % day)
    return 0


def job_ama_wiki(eng, day):
    """Make the wiki recap draft that an AMA recap is missing (it has its X thread but the wiki step failed that night). Nothing is published."""
    eng.prepare(day)
    made, failed, lines = eng.ama_wiki_now()
    for l in lines:
        out(l)
    out("wiki drafts made: %d, not made: %d" % (made, failed))
    return 1 if failed else 0


def job_xflux_test(eng, day):
    """Three test reads, the paths of xflux's docs: the timeline BY HANDLE of the Pixels Dojo account and of the official account, then a search (limit 3)."""
    xf = eng.xf
    if not xf.key:
        out("XFLUX_API_KEY is not set on this service.")
        return 1
    out("xflux base %s; calls used today before this test: %d of %d" % (xflux.BASE, xf.used_today(), xflux.DAILY_CAP))
    for var in ("XFLUX_PATH_TIMELINE", "XFLUX_PATH_SEARCH"):
        if os.environ.get(var):
            out("NOTE: the Railway variable %s is set (%s) and overrides the documented path. Remove it unless xflux told you to use it." % (var, os.environ[var]))
    try:
        from night import creator_feed
        creator_feed.clear_old_blocks(eng.store, out)                    # once: the old search block and remembered ids are forgotten
    except Exception as err:
        out("(could not clear the old blocks: %s)" % type(err).__name__)
    shown, failed = 0, False
    steps = (("timeline %s (by handle)" % voice.HANDLE, lambda: xf.timeline(voice.HANDLE, limit=3)),
             ("timeline pixels_online (by handle)", lambda: xf.timeline("pixels_online", limit=3)),
             ("search from:pixels_online", lambda: xf.search("from:pixels_online", limit=3)))
    for label, call in steps:
        if xf.calls_this_run >= 3:
            break
        try:
            tweets, cursor, raw = call()
        except Exception as err:
            out("%s failed: %s" % (label, err))
            failed = True
            continue
        out("%s: %d tweet-like objects recognised; next page cursor: %s" % (label, len(tweets), "yes" if cursor else "no"))
        out("  structure: " + xflux.describe(raw))
        for t in tweets[:3]:
            out("  - %s | %s | likes %s | %s" % (t["id"], t["text"][:80].replace("\n", " "), t["likes"], t["url"]))
        shown += len(tweets)
    out("calls used today: %d of %d" % (xf.used_today(), xflux.DAILY_CAP))
    return 1 if failed and not shown else 0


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


def job_ama_fetch(eng, day):
    """Detect the latest Pixels YouTube AMA, fetch its transcript through Gemini, save it, and write the recap."""
    result = eng.fetch_ama(day, draft=True)
    out(result.get("message") or "ama fetch finished")
    row = result.get("row") or {}
    if row:
        out("AMA %s | %s | %s | %s" % (row.get("n"), row.get("vid") or "", row.get("link") or "", row.get("published") or ""))
    useful = bool(result.get("saved") or (result.get("ok") and result.get("useful") and row.get("transcript_id")))
    if useful:
        eng.send_list(day)
        return 0
    out("NOTHING USEFUL WAS MADE: ama fetch did not save a new transcript or a new recap.")
    return 1


def job_ama_content(eng, day):
    """Make the X thread + wiki recap draft from the transcripts that have arrived (the night does this at 02:30 SAST; this does it now) and send the list."""
    eng.prepare(day)
    waiting = eng.store.all("SELECT id, ama_n, chars FROM transcripts WHERE used = 0")
    out("transcripts waiting to be used: %d" % len(waiting))
    eng.step_ama_content(day)
    eng.send_list(day)
    made = [it for it in eng.store.items_for(day) if it["slot"].startswith("ama_recap")]
    for it in made:
        out("item %s: %s [%s] flags=%d written=%s checked=%s" % (it["number"] or "-", it["slot"], it["status"], len(it["flags"]), it["writer"], it["checker"] or "-"))
    notes = [it for it in eng.store.items_for(day) if it["slot"].startswith("ama_retry")]
    for it in notes:
        out("NOTE ON THE LIST: " + ((it.get("payload") or {}).get("reason") or it["text"]))
    if not waiting:
        out("NOTHING WAS MADE: no transcript is waiting. ('ama list' in Telegram: the AMA must say [got]; a transcript already used makes the recap only once, 'ama redo N' makes it again.)")
        return 1
    if not [it for it in made if it["status"] in ("pending", "approved")]:
        out("NO RECAP WAS MADE (see the lines above and the note on the list). The transcript is kept.")
        return 1
    out("the recap is in the list: reply yes N to approve it (the wiki draft is saved then; it is never public)")
    return 0


def job_creators_check(eng, day):
    """Reads the creator timelines now (the same as the night does, a few at a time) and shows what came back; shows the best post for the spotlight."""
    from night import creator_feed, creators
    if not eng.xf.key:
        out("XFLUX_API_KEY is not set on this service.")
        return 1
    handles = creators.get(eng.store)
    out("creators on the list: %d (%s)" % (len(handles), ", ".join("@" + h for h in handles[:12]) or "none: add them in /admin, Pixin tab"))
    out("xflux calls used today before this: %d of %d; official account: @%s" % (eng.xf.used_today(), xflux.DAILY_CAP, creator_feed.OFFICIAL))
    try:
        tweets, used, note = creator_feed.read_timeline(eng.xf, eng.store, creator_feed.OFFICIAL, with_handle_fallback=True)
        out("@%s timeline: %d posts (%d calls) %s" % (creator_feed.OFFICIAL, len(tweets), used, note))
    except Exception as err:
        out("@%s timeline failed: %s" % (creator_feed.OFFICIAL, err))
    stats = creator_feed.refresh(eng.store, eng.xf, handles, out)
    for r in eng.store.creator_posts(days=8, limit=5):
        out("  best so far: @%s | likes %d | %s" % (r["handle"], r["likes"], r["text"][:80].replace("\n", " ")))
    out("calls used today: %d of %d" % (eng.xf.used_today(), xflux.DAILY_CAP))
    return 0 if not stats["errors"] else 1


def job_ama_check(eng, day):
    """Can this server read the Pixels YouTube channel feed, which videos look like AMAs, and what is waiting for a transcript?"""
    from night import ama
    out("YouTube channel id %s; feed %s" % (ama.CHANNEL_ID, ama.FEED_URL))
    try:
        vids = ama.youtube_feed()
        out("the feed was read: %d videos" % len(vids))
        for v in vids[:8]:
            out("  - %s | %s | %s | looks like an AMA/live stream: %s" % (v["published"][:16], v["title"][:70], v["vid"], "YES" if ama.looks_like_ama(v["title"]) else "no"))
    except Exception as err:
        out("the feed could NOT be read from this server: %s: %s (the night job then uses the @pixels_online posts through xflux)" % (type(err).__name__, str(err)[:160]))
    ama.purge_old(eng.store, out)
    new = ama.detect(eng.store, xf=eng.xf, log=out, lookback_days=None, latest_only=True)
    out("new AMAs added now: %d%s" % (len(new), (" (" + "; ".join(new)[:200] + ")") if new else ""))
    for r in eng.store.amas():
        out("AMA %d [%s] %s | stream %s | last reminder %s" % (r["n"], r["status"], r["title"][:70], ama.sast(r["published"]), r["reminded"] or "never"))
    out("the waiting list was written to %s" % ama.write_waiting_file(eng.store))
    return 0


def job_events_check(eng, day):
    """What events can Pixin read from the Pixels Post right now (and from the @pixels_online posts it has already stored)? A dry run: nothing is saved, sent or called on xflux."""
    import datetime
    from night import events, sources
    today = datetime.date.fromisoformat(day)
    try:
        feed = sources.pixels_post()
    except Exception as err:
        out("the Pixels Post feed could NOT be read: %s: %s" % (type(err).__name__, str(err)[:160]))
        feed = []
    out("the Pixels Post feed: %d items; today (SAST) is %s" % (len(feed), day))
    n = 0
    for it in feed:
        if not (sources.is_event(it) and not sources.is_ama(it)):
            continue
        n += 1
        p = events.parse("%s. %s" % (it["title"], it["text"]), today)
        out("  - %s | %s | date %s | start %s SAST%s" % (it["title"][:70], it["link"], p["day"] or "not found", p["hm"] or "not found", " | PAST: ignored" if p["past"] else ""))
        if p["read"]:
            out("      read from the text: %s" % ", ".join(p["read"]))
    out("%d event-like item(s). Already in the tracker:" % n)
    for r in eng.store.events():
        out("  Event %d [%s] %s | %s | alerted %s | reminder %s" % (r["n"], r["status"], r["title"][:60], events.when_text(r) or "no date", "yes" if r["alerted"] else "no", {0: "waiting", 1: "sent", 2: "missed"}[r["reminded"]]))
    return 0


def job_giveaway_check(eng, day):
    """The monthly giveaway as Pixin sees it: the date, prize, runner-up prizes, the result the owner told him, the drafts made. Nothing is sent or called."""
    import datetime
    from night import giveaways
    today = datetime.date.fromisoformat(day)
    giveaways.sync_meta(eng.store)
    rows = eng.store.giveaways()
    out("giveaways in the tracker: %d (today %s SAST)" % (len(rows), day))
    for g in rows:
        d = eng.store.draw_for(g["n"], "manual")
        out("  Giveaway %d: %s | ends %s | prize: %s | runner-up prizes: %s | reminder %s" % (g["n"], g["date"], g["ends"] or "-", g["prize"] or "not given", g["runner_prizes"] or "not given", "sent" if g["reminded"] else "not yet"))
        out("     result: %s" % (", ".join("%s @%s" % ("winner" if w["place"] == 1 else "runner-up", w["handle"]) for w in d["winners"]) if d and d["winners"] else "not told yet"))
        for it in eng.store.all("SELECT id, day, slot, status FROM items WHERE slot LIKE ? ORDER BY id", ("giveaway_%%_%d" % g["n"],)):
            out("     draft: item %d (%s) %s [%s]" % (it["id"], it["day"], it["slot"], it["status"]))
    cur = giveaways.current(eng.store, today)
    out("the current giveaway: %s" % (("%d on %s" % (cur["n"], cur["date"])) if cur else "none (Pixin asks for the date on the 1st to 3rd of the month)"))
    out("entry rules in the post: %s" % "; ".join(giveaways.RULES))
    out("entries: %d, draws by Pixin: %d (both are for P5; the owner draws by hand now)" % (eng.store.one("SELECT COUNT(*) AS c FROM giveaway_entries")["c"], eng.store.one("SELECT COUNT(*) AS c FROM giveaway_draws WHERE method = 'auto'")["c"]))
    return 0


def job_community_test(eng, day):
    """Can Pixin READ the community.pixels.xyz request boards from this server? 1) the public data endpoint behind the page (robots.txt on the API host, then ONE data request);
    2) only if that is not possible and the site did not say no: the page itself. At most 8 requests in all, 1.5 s apart, robots.txt obeyed. Saves only the verdict.
    Who wrote a request is never read or shown. The Saturday round-up is built only after a 'yes' here."""
    from night import community
    api = community.probe_api(say=out)
    res = api
    if api["verdict"] != "yes" and not api["final"]:
        out("the data endpoint did not give the requests (%s): trying the page itself with the requests that are left" % api["why"])
        res = community.probe(say=out, max_requests=max(2, community.MAX_REQUESTS - api["requests_used"]))
        res["source"] = "page"
        res["count"] = len(res.get("items") or [])
    else:
        res["source"] = "api"
    if api.get("data_call"):
        eng.store.put("community_api_last", day)                       # the weekly allowance: the round-up makes at most one API call a week
    eng.store.put("community_read", "%s %s %s%s" % (res["verdict"], res.get("source", "page"), day, (" n=%d" % res["count"]) if res.get("count") else ""))
    out("VERDICT: %s (%s): %s" % (res["verdict"].upper(), res.get("source", "page"), res["why"]))
    if res["verdict"] == "yes":
        out("Next: the Saturday 'community board requests' round-up can be built (one API call a week).")
    else:
        out("Next: the round-up is NOT built. Option: a 'Community requests' paste box in /admin, or the community team shares an export/feed.")
    return 0 if res["verdict"] == "yes" else 1


def job_community_roundup_check(eng, day):
    """A DRY RUN of the community requests round-up: asks the hub once for each view (robots.txt, then open / in progress / funded: 4 requests, 1.5 s apart; these count in today's
    cap) and prints what the round-up WOULD feature and the facts the writer would get. Nothing is saved, written or posted; no model is called. Who wrote a request is never read."""
    import datetime
    from night import community_roundup as cr
    out("community round-up dry run for %s (the real one runs on round-up Saturdays only; this run is forced)" % day)
    data = cr.fetch(eng.store, day, log=out, force=True)
    if data.get("error"):
        out("COULD NOT READ THE HUB: %s" % data["error"])
        return 1
    for n in data.get("notes") or []:
        out("note: %s" % n)
    out("read: %d open requests; in progress view: %s; funded view: %s" % (len(data["hot"]), "%d" % len(data["progress"]) if data["progress"] is not None else "not readable",
                                                                           "%d" % len(data["funded"]) if data["funded"] is not None else "not readable"))
    sel = cr.select(eng.store, data, day, now=runner.clock())
    out("left out by the content rules (@handle or link in the title, money / token talk, hype, rumours) in ANY view: %d" % sel["excluded"])
    for title, why in sel["excluded_why"][:15]:
        out("  left out: %s | %s" % (title[:80], why))
    out("earlier snapshot: %s" % ("yes (so 'moved' can be said)" if sel["baseline"] else "none (this would be the first round-up: only 'in progress / funded right now', never 'moved')"))
    out("WOULD FEATURE in the thread / Facebook post (each request ONCE, with its status if it has one):")
    for r in sel["top_thread"]:
        out("  top: %d votes, %s comments | %s%s" % (r["upvoteCount"], r["commentCount"], r["title"][:90], (" | " + cr.status_text(r, sel["baseline"])) if r.get("hub_status") else ""))
    for r in sel["new_thread"]:
        out("  new this week: %d votes | %s%s" % (r["upvoteCount"], r["title"][:90], (" | " + cr.status_text(r, sel["baseline"])) if r.get("hub_status") else ""))
    for view in ("progress", "funded"):
        for r in sel[view + "_moved"]:
            out("  also moved to %s: %d votes | %s" % (view, r["upvoteCount"], r["title"][:90]))
        for r in sel[view + "_now"]:
            out("  also %s right now: %d votes | %s" % (view, r["upvoteCount"], r["title"][:90]))
    out("WOULD PUT ON THE PAGE (a request with a status appears only under its status): top %d, new %d, in progress %d, funded %d" % (len(sel["top_page"]), len(sel["new_page"]), len(sel["progress_page"]), len(sel["funded_page"])))
    for view in ("progress", "funded"):
        for r in sel[view + "_page"][:4]:
            out("  %s: %d votes | %s" % (view, r["upvoteCount"], r["title"][:90]))
    out("requests with a bounty now: %d (%d new since the last snapshot); no amounts are ever used" % (len(sel["bounty_now"]), sel["bounty_new"]))
    out("--- the FACTS the writer would get (from the hub and the game data; no model was called):")
    for line in cr.facts_text(sel, eng.door, day, out, eng.store.too_basic_terms()).splitlines():
        out("  " + line)
    out("enough to run the round-up: %s" % ("YES" if len(sel["top_thread"]) >= cr.MIN_TOP else "NO (fewer than %d usable requests: the hints post would run instead)" % cr.MIN_TOP))
    return 0 if len(sel["top_thread"]) >= cr.MIN_TOP else 1


def job_telegram_test(eng, day):
    if not eng.bot:
        out("Telegram is not set up: add PIXIN_TELEGRAM_BOT_TOKEN and PIXIN_TELEGRAM_CHAT_ID to this service.")
        return 1
    try:
        me = eng.bot._call("getMe", {})
        out("the bot is @%s" % me.get("username"))
        eng.bot.send("Hi Lizzy, this is a test from Pixin. Your Telegram is connected ✅ From tomorrow your list arrives at 04:30 (South African time). Type help to see what you can say.")
        out("a test message was sent to chat %s" % eng.bot.chat_id)
        return 0
    except telegram.TelegramError as err:
        out("Telegram test failed: %s" % err)
        return 1


def job_archive_backlog(eng, day):
    """Archive pending drafts and approved/queued posts from before an explicit cutoff day. Needs PIXIN_RUN_ONCE=archive_backlog:YYYY-MM-DD
    or PIXIN_CLEANUP_CUTOFF=YYYY-MM-DD. Backs up the tracker first. Does not post, publish, or delete rows. Not run on deploy."""
    from night import archive_backlog
    return archive_backlog.run(eng.store, out)


def job_ready_check(eng, day):
    """Why does the WebUI file area show nothing? Everything that decides it, in the log: where the file is written, whether it is there, who owns it and who
    runs the WebUI, and which workspace folders the WebUI itself knows about."""
    import grp
    import pwd
    from night import ready
    path = ready.FILE
    def who(st):
        try:
            return "%s:%s" % (pwd.getpwuid(st.st_uid).pw_name, grp.getgrgid(st.st_gid).gr_name)
        except KeyError:
            return "%d:%d" % (st.st_uid, st.st_gid)
    out("this job runs as %s (uid %d); the night engine and the WebUI both run as 'hermes' (s6-setuidgid)" % (pwd.getpwuid(os.getuid()).pw_name, os.getuid()))
    out("Ready to post file path (PIXIN_READY_FILE or HERMES_HOME/workspace): %s" % path)
    out("WebUI workspace per its start script (HERMES_WEBUI_DEFAULT_WORKSPACE): %s" % (os.environ.get("HERMES_WEBUI_DEFAULT_WORKSPACE") or "(not set here; the WebUI script defaults to /opt/data/workspace)"))
    out("WebUI state folder: %s" % (os.environ.get("HERMES_WEBUI_STATE_DIR") or "/opt/data/webui (default)"))
    try:
        wrote = ready.write(eng.store)
        out("write test: OK, %s written" % wrote)
    except OSError as err:
        out("write test FAILED: %s" % err)
    for label, p in (("file", path), ("its folder", os.path.dirname(path)), ("/opt/data", "/opt/data")):
        try:
            st = os.stat(p)
            out("%s %s: exists=yes owner=%s mode=%s size=%d" % (label, p, who(st), oct(st.st_mode & 0o7777), st.st_size))
        except OSError as err:
            out("%s %s: exists=NO (%s)" % (label, p, type(err).__name__))
    folder = os.path.dirname(path)
    try:
        out("files in %s: %s" % (folder, ", ".join(sorted(os.listdir(folder))[:20]) or "(empty)"))
    except OSError as err:
        out("cannot list %s: %s" % (folder, err))
    spaces = ready.webui_workspaces()
    out("workspace folders the WebUI knows (%d): %s" % (len(spaces), "; ".join("%s [from %s]" % w for w in spaces) or "none found"))
    for folder, where in spaces:
        target = os.path.join(folder, os.path.basename(path))
        out("  %s: folder exists=%s, has the file=%s" % (folder, os.path.isdir(folder), os.path.exists(target)))
    for state in ready._webui_state_dirs()[:3]:
        for name in ("workspaces.json", "last_workspace.txt", "settings.json"):
            fp = os.path.join(state, name)
            if os.path.exists(fp):
                try:
                    txt = ready._read(fp)
                    if name == "settings.json":
                        import json as _j
                        d = _j.loads(txt or "{}")
                        txt = "keys: %s; default_workspace=%s; show_files/file panel settings: %s" % (", ".join(sorted(d)[:25]), d.get("default_workspace"), {k: v for k, v in d.items() if "file" in k.lower() or "panel" in k.lower()})
                    out("%s: %s" % (fp, " ".join(txt.split())[:300]))
                except (OSError, ValueError) as err:
                    out("%s: unreadable (%s)" % (fp, err))
    return 0


JOBS = {"ama_wiki": job_ama_wiki, "catchup": job_catchup, "news": job_news, "community_roundup_check": job_community_roundup_check, "community_test": job_community_test, "giveaway_check": job_giveaway_check, "events_check": job_events_check, "creators_check": job_creators_check, "ama_content": job_ama_content, "ama_fetch": job_ama_fetch, "ama_check": job_ama_check, "ready_check": job_ready_check, "night_now": job_night_now, "xflux_test": job_xflux_test, "tracker": job_tracker, "queue": job_queue, "voice_guide": job_voice_guide, "telegram_test": job_telegram_test, "archive_backlog": job_archive_backlog}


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
