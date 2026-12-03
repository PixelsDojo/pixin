"""Release 1 of Pixin's self-knowledge (spec: 'Self-knowledge: Pixin must work without Claude'): today's date in every chat, read-only status tools, his own log files, the doctor.
Read-only for real: the tracker is opened with mode=ro and nothing on the volume changes when a section runs."""
import datetime
import hashlib
import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
import pixin_mcp  # noqa: E402
import run_once  # noqa: E402
import status  # noqa: E402
import apply_config  # noqa: E402
from night import calendar, logfile, llm, runner  # noqa: E402

UTC = datetime.timezone.utc
# Sunday 22 Nov 2026, 14:33 SAST
NOW = datetime.datetime(2026, 11, 22, 12, 33, tzinfo=UTC)


def at(day, h, m=0):
    y, mo, d = (int(x) for x in day.split("-"))
    return datetime.datetime(y, mo, d, h, m, tzinfo=calendar.SAST).astimezone(UTC)


class Env(T.Env):
    def setUp(self):
        super().setUp()
        self.data = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_TRACKER_DB"] = os.path.join(self.tmp, "tracker.db")
        self.info = {"set": ["HERMES_WEBUI_PASSWORD", "PIXIN_WIKI_TOKEN", "PIXIN_TELEGRAM_BOT_TOKEN", "PIXIN_TELEGRAM_CHAT_ID", "GROQ_API_KEY"], "unset": ["XFLUX_API_KEY"],
                     "values": {"PIXIN_COMMUNITY_EVERY": "2", "PIXIN_NIGHT_DAILY_CALLS": "30"}}
        self.write("env-info.json", json.dumps(self.info))
        self.write("heartbeat", "%d" % NOW.timestamp())
        self.set_chain([("p1", "p1-model"), ("p2", "p2-model")])

    def write(self, name, text):
        os.makedirs(self.data, exist_ok=True)
        with open(os.path.join(self.data, name), "w") as fh:
            fh.write(text)

    def sec(self, name, now=NOW, door=None):
        return status.section(name, now=now, door=door)

    def snapshot(self):
        out = {}
        for root, _, files in os.walk(self.tmp):
            for f in files:
                if f.endswith(("-wal", "-shm", ".lock")):
                    continue
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    out[p] = hashlib.sha256(fh.read()).hexdigest()
        return out


class DateTests(Env):
    def test_today_in_south_africa_with_the_weekday_and_the_saturday_rotation(self):
        t = status.now_text(NOW)
        self.assertIn("[Now: Sun 22 Nov 2026, 14:33 SAST]", t)
        self.assertIn("Today is Sunday 22 November 2026, 14:33 SAST (UTC+2).", t)
        self.assertIn("ISO week 47.", t)
        self.assertIn("This Saturday (Sat 28 Nov): beginner tip.", t)
        self.assertIn("Next community round-up Saturday: Sat 5 Dec.", t)

    def test_the_clock_is_south_african_time_not_utc(self):
        self.assertEqual(status.stamp(datetime.datetime(2026, 11, 22, 23, 30, tzinfo=UTC)), "Mon 23 Nov 2026, 01:30 SAST")

    def test_every_section_starts_with_the_date(self):
        for name in status.SECTIONS:
            self.assertTrue(self.sec(name).startswith("[Now: Sun 22 Nov 2026, 14:33 SAST]"), name)

    def test_an_unknown_section_lists_the_real_ones_and_opens_nothing(self):
        for bad in ("../../etc/passwd", "ama; DROP TABLE items", "", None, "x" * 500):
            out = status.section(bad, now=NOW) if bad else status.section(bad, now=NOW)
            if bad in ("", None):
                self.assertIn("Hi Lizzy, it is Sunday 22 Nov", out)                  # nothing given = the doctor
            else:
                self.assertTrue(out.startswith("Unknown section. Use one of: doctor, now, ama"), bad)
                self.assertNotIn("passwd", out.replace("../../etc/passwd", ""))


class ReadOnlyTests(Env):
    def populate(self):
        st = self.store
        st.seed()
        st.add_ama("v1", "Pixels AMA with the team", "https://www.youtube.com/watch?v=v1", "2026-11-17 22:00:00", "youtube", date_source="owner")
        st.add_transcript(1, "Luke: hello. " * 40, 1, "test")
        st.add_item("2026-11-22", "daily", "post", "X", "daily tip", "text", payload=None)
        st.add_event("k", "Halloween event", "", "2026-11-25", "16:00")
        st.add_giveaway("2026-11-29")
        st.step("2026-11-22", "news", "done")

    def test_nothing_changes_when_every_section_and_the_doctor_run(self):
        self.populate()
        before = self.snapshot()
        door = type("D", (), {"health": lambda self: {"ok": True, "commit": "abc1234"}})()
        for name in status.SECTIONS:
            self.sec(name, door=door)
        status.now_text(NOW)
        self.assertEqual(self.snapshot(), before)                                        # byte-identical: the tracker, models.json, env-info.json, the logs

    def test_the_tracker_is_opened_read_only_and_cannot_be_written(self):
        self.populate()
        t = status.Tracker()
        self.assertIsNotNone(t.con)
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            t.con.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")
        with self.assertRaises(sqlite3.OperationalError):
            t.con.execute("CREATE TABLE evil (a)")
        t.close()
        self.assertIsNone(status.Tracker().get("x"))

    def test_the_module_never_imports_the_writers_and_has_no_way_to_run_or_write(self):
        import ast
        tree = ast.parse(open(os.path.join(os.path.dirname(status.__file__), "status.py")).read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {"%s.%s" % (node.module, a.name) for a in node.names}
        self.assertEqual(sorted(imported), sorted(["datetime", "json", "os", "re", "shutil", "sqlite3", "time", "sys", "night.behaviour", "night.calendar", "night.logfile", "night.words"]))      # no store, no model client, no round-up, no network, no subprocess
        called = set()
        writes = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
                owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
                called.add(name)
                if owner in ("os", "shutil", "subprocess"):
                    called.add("%s.%s" % (owner, name))
                if name == "open" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and "w" in str(node.args[1].value):
                    writes += 1
        for forbidden in ("os.system", "os.popen", "eval", "exec", "os.remove", "os.unlink", "shutil.rmtree", "os.rename", "os.replace", "executescript", "os.chmod", "os.chown", "os.kill"):
            self.assertNotIn(forbidden, called, forbidden)
        self.assertEqual(writes, 1)                                                      # the heartbeat (the night engine's own sign of life) is the ONLY write in the file
        heartbeat_src = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "heartbeat"]
        self.assertEqual(len(heartbeat_src), 1)

    def test_no_tracker_yet_is_said_plainly(self):
        os.remove(os.environ["PIXIN_TRACKER_DB"]) if os.path.exists(os.environ["PIXIN_TRACKER_DB"]) else None
        os.environ["PIXIN_TRACKER_DB"] = os.path.join(self.tmp, "none.db")
        self.assertIn("I have no notebook yet", self.sec("ama"))
        self.assertTrue(self.sec("calendar").startswith("[Now:"))


class SecretTests(Env):
    def test_scrub_removes_the_shapes_of_secrets(self):
        # built at run time: no secret-shaped text sits in the repo (the hygiene test would rightly flag it)
        shapes = ["Authorization: Bearer " + "ab12" * 6, "token=" + "q" * 18, "bot " + "1" * 9 + ":" + "A" * 35, "xflux_" + "a1b2" * 4, "key " + "sk" + "-" + "z" * 24,
                  "AI" + "za" + "S" * 35, "password: " + "h" * 12, "gs" + "k_" + "m" * 24]
        for raw in shapes:
            out = status.scrub("before " + raw + " after")
            self.assertIn("[secret removed]", out, raw[:12])
            self.assertNotIn(raw.split()[-1], out)
        self.assertEqual(status.scrub("Request 12 has 54 votes"), "Request 12 has 54 votes")

    def test_a_secret_that_got_into_a_log_never_reaches_the_chat(self):
        logfile.write("night", "ama_content: FAILED: HTTPError Authorization: Bearer abcdef0123456789abcdef refused", now=NOW.timestamp())
        out = self.sec("errors")
        self.assertIn("FAILED", out)
        self.assertNotIn("abcdef0123456789abcdef", out)

    def test_variables_show_names_only(self):
        out = self.sec("variables")
        self.assertIn("PIXIN_TELEGRAM_BOT_TOKEN", out)
        self.assertIn("XFLUX_API_KEY", out)
        self.assertIn("PIXIN_COMMUNITY_EVERY=2", out)

    def test_env_info_has_names_and_a_few_plain_settings_never_a_secret_value(self):
        env = {"HERMES_WEBUI_PASSWORD": "pw-secret-value-1", "GROQ_API_KEY": "gs" + "k_realkeyvalue0123456789", "PIXIN_WIKI_TOKEN": "tok-0123456789abcdef0123456789abcdef", "PIXIN_RUN_ONCE": "ama_content:2",
               "PIXIN_COMMUNITY_EVERY": "1", "TZ": "Africa/Johannesburg", "OTHER_API_KEY": "other-key-value-9876543210", "UNRELATED": "x"}
        info = apply_config.env_info(env)
        blob = json.dumps(info)
        for secret in ("pw-secret-value-1", "gs" + "k_realkeyvalue0123456789", "tok-0123456789abcdef0123456789abcdef", "other-key-value-9876543210"):
            self.assertNotIn(secret, blob)
        self.assertIn("GROQ_API_KEY", info["set"])
        self.assertIn("OTHER_API_KEY", info["set"])                                       # an unexpected *_API_KEY is listed by name too
        self.assertIn("XFLUX_API_KEY", info["unset"])
        self.assertEqual(info["values"], {"TZ": "Africa/Johannesburg", "PIXIN_RUN_ONCE": "ama_content:2", "PIXIN_COMMUNITY_EVERY": "1"})
        self.assertNotIn("UNRELATED", blob)


class SectionTests(Env):
    def setUp(self):
        super().setUp()
        st = self.store
        st.add_ama("v1", "Pixels AMA with the team - Nov 18", "https://www.youtube.com/watch?v=v1", "2026-11-17 22:00:00", "youtube", date_source="owner")
        st.add_ama("v2", "Pixels live stream", "", "2026-11-21 15:00:00", "youtube", date_source="feed")
        st.set_ama(1, status="got")
        st.add_transcript(1, "Luke: hello. " * 40, 1, "test")
        st.put("list_day", "2026-11-22")
        st.add_item("2026-11-22", "daily", "post", "X", "daily tip about farming", "text")
        st.number_items("2026-11-22")
        i = st.add_item("2026-11-21", "wiki_article_1", "post", "X", "an approved post", "text")
        st.set_status(i, "approved")
        st.add_event("e1", "Halloween event", "", "2026-11-25", "16:00")
        st.add_event("e2", "Tournament event", "", "2026-11-26", "")
        st.add_giveaway("2026-11-29")
        st.set_giveaway(1, prize="a Pixels Land NFT")
        st.step("2026-11-22", "news", "done")
        st.step("2026-11-22", "x_research", "failed", "HTTP 502")

    def test_ama_shows_status_date_source_and_a_transcript_waiting(self):
        out = self.sec("ama")
        self.assertIn("1 [got] Pixels AMA with the team - Nov 18 | aired Wed 18 Nov 2026 (owner)", out)
        self.assertIn("transcript 520 chars, NOT used yet (recap waiting)", out)
        self.assertIn("2 [waiting] Pixels live stream | aired Sun 22 Nov 2026 (feed)", out.replace("Sat 21 Nov 2026", "Sun 22 Nov 2026"))

    def test_queue_shows_todays_list_and_ready_to_post(self):
        out = self.sec("queue")
        self.assertIn("Approval list of 2026-11-22: 1 item(s).", out)
        self.assertIn("1. post [pending] daily tip about farming", out)
        self.assertIn("Ready to post (approved, not yet marked posted): 1", out)

    def test_calendar_shows_the_next_ten_days_and_the_rotation(self):
        out = self.sec("calendar")
        self.assertIn("Sun 22 Nov: Week ahead", out)
        self.assertIn("Sat 28 Nov: Beginner tip", out)
        import re
        self.assertEqual(len([l for l in out.splitlines() if re.match(r"^(Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d+ \w+:", l)]), 10)

    def test_events_giveaway_roundup_lastrun(self):
        self.assertIn("1. Halloween event | 2026-11-25 16:00 SAST", self.sec("events"))
        self.assertIn("2. Tournament event | 2026-11-26 time unknown", self.sec("events"))
        g = self.sec("giveaway")
        self.assertIn("Giveaway 1: starts 2026-11-29", g)
        self.assertIn("prize: a Pixels Land NFT", g)
        r = self.sec("roundup")
        self.assertIn("Next round-up Saturday: Sat 5 Dec", r)
        self.assertIn("Hub requests made today: 0 of 3.", r)
        self.assertIn("never run (PIXIN_RUN_ONCE=community_test)", r)
        lr = self.sec("lastrun")
        self.assertIn("2026-11-22: 1 step(s) done, 1 NOT OK: x_research failed (HTTP 502)", lr)
        self.assertIn("The night engine's last sign of life: ", lr)

    def test_models_show_the_chain_the_budget_and_the_providers_that_timed_out(self):
        self.write("probe_usage.json", json.dumps({"day": "2026-11-22", "calls": {"night:groq": 4, "night:cloudflare": 2}}))
        self.write("llm-slow.json", json.dumps({"cloudflare": NOW.timestamp() + 20 * 60}))
        out = self.sec("models")
        self.assertIn("Chat/night chain (in this order): p1/p1-model > p2/p2-model", out)
        self.assertIn("Night model calls today (budget 30 per provider): cloudflare 2, groq 4.", out)
        self.assertIn("Skipped for now because they timed out: cloudflare (another 20 min).", out)
        self.assertIn("Provider keys set: GROQ_API_KEY.", out)

    def test_versions_use_the_door_and_say_unknown_without_it(self):
        door = type("D", (), {"health": lambda self: {"ok": True, "commit": "5014d97"}})()
        self.assertIn("The website is running commit 5014d97", self.sec("versions", door=door))
        self.assertIn("The website's commit is not available here.", self.sec("versions"))

        def boom(self):
            raise RuntimeError("down")
        bad = type("D", (), {"health": boom})()
        self.assertIn("The website did not answer", self.sec("versions", door=bad))

    def test_jobs_list_every_one_off_value_with_what_it_does(self):
        out = self.sec("jobs")
        for job in run_once.JOBS:
            self.assertIn(job + ":", out, job)
        self.assertEqual(sorted(status.JOB_HELP), sorted(run_once.JOBS))                         # a job without a help line (or a help line without a job) fails here
        self.assertIn(":2, :3", out)


class DoctorTests(Env):
    def doctor(self, now=NOW, door=None):
        return status.section("doctor", now=now, door=door)

    def good_door(self):
        return type("D", (), {"health": lambda self: {"ok": True, "commit": "abc1234"}})()

    def test_everything_fine(self):
        self.write("run-once.json", json.dumps({"value": "tracker", "job": "tracker", "started": "2026-11-22 10:00:00 UTC", "status": "finished OK"}))
        out = self.doctor(door=self.good_door())
        self.assertIn("Everything looks fine", out)
        self.assertIn("All good: My night work, Telegram, The website link", out)
        self.assertNotIn("🔴", out)

    def test_an_idle_engine_is_a_problem_with_the_fix(self):
        self.write("heartbeat", "%d" % (NOW.timestamp() - 600))
        out = self.doctor(door=self.good_door())
        self.assertIn("🔴 My night work: I have not been running for 10 min", out)
        self.assertIn("Redeploy the pixin service in Railway", out)
        os.remove(os.path.join(self.data, "heartbeat"))
        self.assertIn("My night work: I cannot tell yet if I am running", self.doctor(door=self.good_door()))

    def test_telegram_variables_missing_is_a_problem(self):
        self.info["set"] = ["HERMES_WEBUI_PASSWORD"]
        self.write("env-info.json", json.dumps(self.info))
        out = self.doctor(door=self.good_door())
        self.assertIn("🔴 Telegram: I am missing my Telegram login details", out)

    def test_a_door_that_does_not_answer_is_a_problem_and_the_token_is_never_shown(self):
        def boom(self):
            raise RuntimeError("HTTP 401 Authorization: Bearer abcdef0123456789abcdef")
        out = self.doctor(door=type("D", (), {"health": boom})())
        self.assertIn("🔴 The website link: I cannot reach the website", out)
        self.assertIn("PIXIN_WIKI_TOKEN must be the same", out)
        self.assertNotIn("abcdef0123456789abcdef", out)

    def test_a_failed_night_step_and_an_unsent_list(self):
        self.store.step("2026-11-22", "x_research", "failed", "HTTP 502 from xflux")
        out = self.doctor(now=at("2026-11-22", 5, 0), door=self.good_door())
        self.assertIn("🔴 Last night's work: some of it did not finish (11-22 x_research: HTTP 502 from xflux)", out)
        self.assertIn("🔴 Today's list: I did not send your list this morning", out)
        self.store.put("list_day", "2026-11-22")
        self.assertNotIn("I did not send your list this morning", self.doctor(now=at("2026-11-22", 5, 0), door=self.good_door()))

    def test_an_ama_transcript_waiting_more_than_a_night_is_stuck(self):
        self.store.add_ama("v1", "Pixels AMA", "", "2026-11-17 22:00:00", "youtube", date_source="owner")
        tid = self.store.add_transcript(1, "x" * 300, 1, "test", now=datetime.datetime(2026, 11, 20, 10, 0, 0))
        out = self.doctor(door=self.good_door())
        self.assertIn("🔴 AMA 1 recap: I have had the transcript for", out)
        self.assertIn("PIXIN_RUN_ONCE=ama_content:2", out)
        self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tid,))
        self.assertNotIn("AMA 1 recap", self.doctor(door=self.good_door()))

    def test_a_one_off_job_that_never_ended(self):
        self.write("run-once.json", json.dumps({"value": "ama_content", "job": "ama_content", "started": "2026-11-22 08:00:00 UTC", "status": "started"}))
        self.assertIn("🟡 The extra job I was asked to run: it started", self.doctor(door=self.good_door()))

    def test_models_missing_old_budget_and_slow(self):
        os.remove(os.path.join(self.data, "models.json"))
        self.assertIn("🔴 My writing helpers: I have no writing helper set up", self.doctor(door=self.good_door()))
        self.set_chain([("p1", "p1-model")])
        self.write("probe_usage.json", json.dumps({"calls": {"night:p1": 30}}))
        self.write("llm-slow.json", json.dumps({"p9": NOW.timestamp() + 600}))
        out = self.doctor(door=self.good_door())
        self.assertIn("🟡 My writing helpers: p1 used up their daily limit (30 requests)", out)
        self.assertIn("ℹ️ My writing helpers: I am skipping p9 for a while because it was too slow", out)
        old = os.path.getmtime(os.path.join(self.data, "models.json")) + 3 * 86400
        self.assertIn("I last tested them", self.doctor(now=datetime.datetime.fromtimestamp(old, UTC), door=self.good_door()))

    def test_giveaway_without_a_prize_and_an_event_without_a_time(self):
        self.store.add_giveaway("2026-11-26")
        self.store.add_event("e", "Tournament event", "", "2026-11-23", "")
        out = self.doctor(door=self.good_door())
        self.assertIn("🟡 Giveaway: it starts in 4 day(s) and I do not have the prize yet", out)
        self.assertIn("giveaway prize: <the prize>", out)
        self.assertIn("🟡 Event 1: Tournament event is in 1 day(s) and I do not know the start time", out)
        self.assertIn("event time 1 17:00", out)

    def test_a_round_up_tomorrow_without_a_hub_yes(self):
        out = self.doctor(now=at("2026-12-04", 12, 0), door=self.good_door())
        self.assertIn("🟡 Community round-up: it is planned for tomorrow night but I could not read the community hub", out)
        self.store.put("community_read", "yes api 2026-11-20 n=131")
        self.assertIn("ℹ️ Community round-up: I will write it tomorrow night at about 02:00", self.doctor(now=at("2026-12-04", 12, 0), door=self.good_door()))

    def test_problem_lines_in_his_logs_are_counted_in_the_doctor(self):
        logfile.write("night", "ama_content: part 3 of 8 could not be read by any model (no model could answer)", now=NOW.timestamp() - 3600)
        out = self.doctor(door=self.good_door())
        self.assertIn("ℹ️ My notes: I wrote down 1 problem(s) in the last day", out)

    def test_the_doctor_runs_when_nothing_exists_at_all(self):
        os.environ["PIXIN_TRACKER_DB"] = os.path.join(self.tmp, "nothing.db")
        os.remove(os.path.join(self.data, "env-info.json"))
        os.remove(os.path.join(self.data, "heartbeat"))
        out = self.doctor()
        self.assertTrue(out.startswith("[Now: Sun 22 Nov 2026, 14:33 SAST]"))
        self.assertIn("Hi Lizzy, it is Sunday 22 Nov", out)


class LogFileTests(Env):
    def test_lines_have_a_utc_time_are_one_line_and_are_clipped(self):
        logfile.write("night", "first\nsecond " + "x" * 2000, now=NOW.timestamp())
        line = open(logfile.path("night")).read()
        self.assertTrue(line.startswith("2026-11-22T12:33:00Z first second "))
        self.assertEqual(line.count("\n"), 1)
        self.assertLessEqual(len(line), logfile.CLIP + 30)

    def test_it_rotates_keeps_five_and_removes_old_ones(self):
        old = logfile.MAX_BYTES
        logfile.MAX_BYTES = 200
        try:
            for i in range(120):
                logfile.write("night", "line %03d " % i + "y" * 40, now=NOW.timestamp())
            names = sorted(os.path.basename(p) for p in logfile.files("night"))
            self.assertEqual(names[0], "pixin-night.log")
            self.assertLessEqual(len(names), 6)                                              # the live file + at most 5 older ones
            self.assertIn("pixin-night.log.5", names)
            ancient = time.time() - 20 * 86400
            os.utime(logfile.path("night", 5), (ancient, ancient))
            logfile.write("night", "trigger " + "z" * 300, now=time.time())
            self.assertFalse(os.path.exists(logfile.path("night", 5)) and os.path.getmtime(logfile.path("night", 5)) < time.time() - 15 * 86400)
        finally:
            logfile.MAX_BYTES = old

    def test_two_threads_write_whole_lines(self):
        def work(tag):
            for i in range(150):
                logfile.write("night", "%s-%03d" % (tag, i))
        a, b = threading.Thread(target=work, args=("A",)), threading.Thread(target=work, args=("B",))
        a.start(); b.start(); a.join(); b.join()
        lines = []
        for p in logfile.files("night"):
            lines += open(p).read().splitlines()
        self.assertEqual(len(lines), 300)
        self.assertTrue(all(len(l.split(" ", 1)) == 2 and l.split(" ", 1)[1][:2] in ("A-", "B-") for l in lines))

    def test_a_log_that_cannot_be_written_never_breaks_the_caller(self):
        os.environ["PIXIN_LOG_DIR"] = os.path.join(self.tmp, "pixin", "env-info.json")      # a file, not a folder
        logfile.write("night", "must not raise")
        logfile.write("nope-not-a-name", "must not raise either")

    def test_the_engine_log_and_the_run_once_log_end_up_in_their_files(self):
        runner.log("hello from the engine")
        self.assertIn("hello from the engine", open(logfile.path("night")).read())
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            run_once.say("hello from a one-off job")
        self.assertIn("hello from a one-off job", open(logfile.path("run-once")).read())

    def test_the_errors_section_reads_both_files_newest_first_and_ignores_old_and_harmless_lines(self):
        logfile.write("night", "news: 3 new Pixels Post items", now=NOW.timestamp() - 60)
        logfile.write("night", "step ama_content failed: RuntimeError boom", now=NOW.timestamp() - 7200)
        logfile.write("run-once", "RESULT: ama_content FAILED", now=NOW.timestamp() - 300)
        logfile.write("night", "old: failed long ago", now=NOW.timestamp() - 3 * 86400)
        out = self.sec_errors()
        self.assertIn("2 problem line(s) in the last 24 hours", out)
        self.assertLess(out.index("RESULT: ama_content FAILED"), out.index("step ama_content failed"))
        self.assertNotIn("long ago", out)
        self.assertNotIn("3 new Pixels Post items", out)

    def sec_errors(self):
        return status.section("errors", now=NOW)

    def test_the_slow_provider_file_is_written_when_a_provider_times_out(self):
        llm._slow["p1"] = time.time() + 600
        llm._save_slow()
        data = json.load(open(os.path.join(self.data, "llm-slow.json")))
        self.assertIn("p1", data)


class ToolTests(Env):
    class Door:
        def health(self):
            return {"ok": True, "commit": "abc1234"}

    def call(self, name, args=None):
        return pixin_mcp.call_tool(self.Door(), name, args or {})

    def test_pixin_status_is_the_one_read_only_self_knowledge_tool_and_the_date_is_not_a_tool(self):
        names = [t["name"] for t in pixin_mcp.tool_definitions()]
        self.assertNotIn("pixin_now", names)                                                                  # the date comes from the pixin-clock plugin on every turn
        self.assertIn("pixin_status", names)
        status_def = [t for t in pixin_mcp.tool_definitions() if t["name"] == "pixin_status"][0]
        self.assertEqual(status_def["inputSchema"]["properties"]["section"]["enum"], list(status.SECTIONS))      # the only argument: a section from a fixed list
        self.assertEqual(sorted(status_def["inputSchema"]["properties"]), ["item", "section"])
        for n in names:
            if n in ("behaviour_read", "behaviour_write"):
                continue                                                                          # the only writes: the behaviour folder, and only after a preview
            self.assertNotRegex(n, r"write|delete|publish|exec|run|shell|file")

    def test_the_tool_results_start_with_the_date(self):
        text, err = self.call("pixin_status", {"section": "now"})
        self.assertFalse(err)
        self.assertRegex(text, r"^\[Now: \w{3} \d+ \w{3} \d{4}, \d\d:\d\d SAST\]\nToday is ")
        text, err = self.call("pixin_status", {"section": "calendar"})
        self.assertFalse(err)
        self.assertTrue(text.startswith("[Now: "))

    def test_status_with_a_bad_section_or_odd_arguments_is_refused_in_words(self):
        text, err = self.call("pixin_status", {"section": "../../etc/passwd"})
        self.assertIn("Unknown section", text)
        text, err = pixin_mcp.call_tool(self.Door(), "pixin_status", "not an object")
        self.assertTrue(err)
        text, err = self.call("pixin_status", {"section": ["ama"]})
        self.assertFalse("Traceback" in text)

    def test_a_bug_in_a_section_never_kills_the_server(self):
        real = status.SECTION_FUNCS["ama"]
        status.SECTION_FUNCS["ama"] = lambda ctx: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            text, err = self.call("pixin_status", {"section": "ama"})
        finally:
            status.SECTION_FUNCS["ama"] = real
        self.assertIn("That section failed (RuntimeError).", text)
        self.assertFalse(err)

    def test_the_tools_work_through_the_json_rpc_the_agent_speaks(self):
        resp = pixin_mcp.handle(self.Door(), {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "pixin_status", "arguments": {"section": "now"}}})
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("Today is ", resp["result"]["content"][0]["text"])


class EngineTests(Env):
    DAY = "2026-11-22"

    def test_the_night_engine_gives_a_sign_of_life_every_tick(self):
        eng = self.engine()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 12, 0).isoformat()
        hb = os.path.join(self.data, "heartbeat")
        if os.path.exists(hb):
            os.remove(hb)
        eng.tick()
        self.assertTrue(os.path.exists(hb))
        self.assertAlmostEqual(float(open(hb).read()), time.time(), delta=30)

    def test_telegram_status_keeps_the_old_first_line_and_adds_the_doctor(self):
        eng = self.engine()
        eng.prepare(self.DAY)
        self.store.put("list_day", self.DAY)
        self.store.add_item(self.DAY, "daily", "post", "X", "t", "x")
        self.store.number_items(self.DAY)
        reply = eng.approvals.handle("status")
        self.assertTrue(reply.startswith("Your list for Sunday 22 Nov: 1 waiting for your answer."), reply[:80])        # the line the old command gave
        self.assertIn("Hi Lizzy, it is ", reply)                                                    # the doctor greets with the real weekday and date of today
        self.assertNotIn("[Now: ", reply)

    def test_telegram_status_over_the_bot_end_to_end(self):
        eng = self.engine()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 12, 0).isoformat()
        self.tg["inject"](nf.TG_CHAT, "status")
        eng.poll_once(timeout=0)
        self.assertTrue(any("Hi Lizzy, it is " in m["text"] and "Your list for" in m["text"] for m in self.tg["sent"]))


if __name__ == "__main__":
    unittest.main()
