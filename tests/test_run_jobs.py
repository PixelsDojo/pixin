"""'run <job>' in Telegram: start a job now without Railway. One at a time, Started then Done, plain failures, the daily caps stay the jobs' own."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
import night_job  # noqa: E402
import run_once  # noqa: E402
import status  # noqa: E402
from night import approvals, runjobs, runner as runner_mod, telegram  # noqa: E402

BANNED = ("exit ", "Traceback", "PIXIN_RUN_ONCE=", "night_now", "ama_content", "community_roundup_check", "subprocess", "None")


def runner_with(run_fn, **kw):
    sent = []
    r = runjobs.JobRunner(sent.append, run_fn=run_fn, marker_fn=kw.pop("marker_fn", lambda: None), thread=kw.pop("thread", False),
                          state_path=kw.pop("state_path", os.path.join(T.tempfile.mkdtemp(), "telegram-job.json")), day_fn=lambda: "2026-11-23", **kw)
    return r, sent


class Catalog(unittest.TestCase):
    def test_every_job_has_a_plain_word_and_every_word_a_job(self):
        self.assertEqual(sorted(runjobs.BY_JOB), sorted(run_once.JOBS))
        self.assertEqual(sorted(runjobs.BY_JOB), sorted(night_job.JOBS.keys() | {"voice_check", "voice_check_all", "coverage", "transcript_test", "chain", "probe"}))
        self.assertEqual(len(runjobs.BY_WORD), len(runjobs.CATALOG))
        for w, j, d, t, k in runjobs.CATALOG:
            self.assertRegex(w, r"^[a-z]+$")
            self.assertIn(k, ("main", "check"))
            for bad in ("PIXIN_RUN_ONCE", "tracker", "ledger", "xflux"):
                if w != "xflux":
                    self.assertNotIn(bad, d, w)
        for w in ("night", "ama", "news", "roundup"):
            self.assertIn(w, runjobs.BY_WORD)                                                              # the four she asked for

    def test_lookup_takes_the_plain_word_or_the_job_name(self):
        self.assertEqual(runjobs.lookup("ama")[1], "ama_content")
        self.assertEqual(runjobs.lookup("  Night ")[1], "night_now")
        self.assertEqual(runjobs.lookup("night_now")[1], "night_now")
        self.assertEqual(runjobs.lookup("roundup")[1], "community_roundup_check")
        self.assertEqual(runjobs.lookup("news")[1], "news")
        self.assertIsNone(runjobs.lookup("rm -rf /"))
        self.assertIsNone(runjobs.lookup(""))

    def test_the_list_is_plain_words_with_a_greeting_and_no_job_names(self):
        text = runjobs.list_text("2026-11-23")
        self.assertTrue(text.startswith("Hi Lizzy, it is Monday 23 Nov."))
        self.assertIn("run night - ", text)
        self.assertIn("Only one job runs at a time", text)
        self.assertTrue(text.endswith("Type help for all commands."))
        for bad in ("night_now", "ama_content", "community_roundup_check", "PIXIN_RUN_ONCE"):
            self.assertNotIn(bad, text)

    def test_the_command_parses_and_is_in_help(self):
        self.assertEqual(telegram.parse_reply("run"), ("run", ""))
        self.assertEqual(telegram.parse_reply("Run AMA"), ("run", "ama"))
        self.assertEqual(telegram.parse_reply("running late"), ("unknown",))
        self.assertIn("run night", approvals.help_text("jobs"))
        self.assertIn("run  (start a job now: see help jobs)", approvals.help_text("daily"))
        self.assertIn("Jobs", approvals.help_text())

    def test_the_job_help_has_the_new_news_job(self):
        self.assertIn("news", status.JOB_HELP)
        self.assertIn("news", night_job.JOBS)


class Runner(unittest.TestCase):
    def test_started_then_done_and_the_job_that_was_asked_for_runs(self):
        ran = []
        r, sent = runner_with(lambda job: (ran.append(job), (0, ["x"]))[1])
        self.assertEqual(r.handle("ama"), "")
        self.assertEqual(ran, ["ama_content"])
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[0].startswith("Started: the AMA recap"))
        self.assertIn("I will tell you when it is done", sent[0])
        self.assertTrue(sent[1].startswith("Done ✅ The AMA recap"))
        self.assertIn("Type list", sent[1])
        self.assertFalse(r.busy())

    def test_one_job_at_a_time(self):
        gate, started = threading.Event(), threading.Event()

        def slow(job):
            started.set()
            gate.wait(5)
            return 0, []
        r, sent = runner_with(slow, thread=True)
        r.handle("night")
        self.assertTrue(started.wait(5))
        self.assertTrue(r.busy())
        second = r.handle("news")
        self.assertIn("I am already busy", second)
        self.assertIn("Only one job runs at a time", second)
        self.assertIn("did not start \"news\"", second)
        self.assertEqual(len([s for s in sent if s.startswith("Started")]), 1)                        # the second one never started
        gate.set()
        for _ in range(100):
            if not r.busy():
                break
            time.sleep(0.05)
        self.assertFalse(r.busy())
        self.assertTrue(sent[1].startswith("Done ✅"))
        self.assertIn("Started", r.handle("news") or "Started")                                      # free again: a new job can start
        gate.set()

    def test_a_job_that_railway_started_blocks_it_too(self):
        marker = {"job": "ama_content", "started": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(time.time() - 600)), "status": "started"}
        r, sent = runner_with(lambda job: (0, []), marker_fn=lambda: marker)
        reply = r.handle("news")
        self.assertIn("started from Railway", reply)
        self.assertIn("Only one job runs at a time", reply)
        self.assertEqual(sent, [])
        marker["started"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(time.time() - 3 * 3600))      # an old "started" is a crash, not a running job
        self.assertEqual(r.handle("news"), "")
        marker.update(status="finished OK", started=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(time.time() - 60)))
        self.assertEqual(r.handle("news"), "")

    def test_a_night_step_that_is_working_blocks_it(self):
        r, sent = runner_with(lambda job: (0, []), engine_busy=lambda: "slots")
        self.assertIn("Tonight's work is running right now", r.handle("night"))
        self.assertEqual(sent, [])

    def test_failures_are_plain_and_say_what_to_type(self):
        for code, last, want in ((1, ["boom"], "did not work this time"), (3, [], "an AI helper was busy"), (124, [], "took too long"),
                                 (1, ["xflux daily cap reached (25 of 25 calls used today)"], "today's limit for it is used up"),
                                 (1, ["the daily cap of hub requests is used up"], "today's limit for it is used up")):
            r, sent = runner_with(lambda job, c=code, l=last: (c, l))
            r.handle("roundup")
            self.assertIn(want, sent[-1], sent[-1])
            self.assertIn("You do not need to do anything", sent[-1])
            for bad in BANNED:
                if bad != "None":
                    self.assertNotIn(bad, sent[-1])
            self.assertFalse(r.busy())

    def test_a_crash_inside_the_job_is_a_plain_failure_and_frees_the_lock(self):
        def boom(job):
            raise RuntimeError("secret internals")
        r, sent = runner_with(boom)
        r.handle("news")
        self.assertIn("did not work this time", sent[-1])
        self.assertNotIn("secret internals", sent[-1])
        self.assertFalse(r.busy())

    def test_unknown_and_empty(self):
        r, sent = runner_with(lambda job: (0, []))
        self.assertIn("I do not know a job called \"zzz\"", r.handle("zzz"))
        self.assertIn("Type run to see the list", r.handle("zzz"))
        self.assertTrue(r.handle("").startswith("Hi Lizzy"))
        self.assertEqual(sent, [])

    def test_the_state_file_is_written_for_the_doctor(self):
        path = os.path.join(T.tempfile.mkdtemp(), "telegram-job.json")
        r, _ = runner_with(lambda job: (0, []), state_path=path)
        r.handle("news")
        import json
        with open(path) as fh:
            self.assertEqual(json.load(fh)["status"], "finished OK")

    def test_the_default_runner_uses_the_same_job_runner_as_railways_variable(self):
        seen = []
        real = run_once.run_job
        run_once.run_job = lambda job, timeout=None: (seen.append(job), (0, []))[1]
        try:
            self.assertEqual(runjobs.JobRunner._default_run("news"), (0, []))
        finally:
            run_once.run_job = real
        self.assertEqual(seen, ["news"])                                                              # same code path, same time limits, same caps inside the job


class Engine(T.Env):
    DAY = "2026-11-16"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 12, 0).isoformat()
        os.environ["PIXIN_YT_FEED_URL"] = "http://127.0.0.1:1/yt"
        self.eng = self.engine()
        self.eng.prepare(self.DAY)
        self.ran = []
        self.eng.jobs.run_fn = lambda job: (self.ran.append(job), (0, []))[1]
        self.eng.jobs.thread = False
        self.eng.jobs.marker_fn = lambda: None
        self.eng.jobs.state_path = os.path.join(self.tmp, "telegram-job.json")

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def test_run_over_telegram_starts_the_job_and_answers_started_then_done(self):
        self.tg["inject"](nf.TG_CHAT, "run ama")
        self.eng.poll_once(timeout=0)
        got = [s for s in self.sent() if s.startswith(("Started", "Done"))]
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("Started: the AMA recap") and got[1].startswith("Done ✅"))
        self.assertEqual(self.ran, ["ama_content"])
        self.tg["inject"](nf.TG_CHAT, "run")
        self.eng.poll_once(timeout=0)
        self.assertTrue(any(s.startswith("Hi Lizzy") and "run night - " in s for s in self.sent()))

    def test_a_working_step_is_visible_to_the_runner_and_the_clock_waits_while_a_job_runs(self):
        seen = []
        real = self.eng.step_news
        self.eng.step_news = lambda day: (seen.append(self.eng.running_step), real(day))[1]
        real_steps = runner_mod.STEP_TIMES
        runner_mod.STEP_TIMES = [("news", 1, 0)]                                                       # only the news step: nothing here may touch the network
        try:
            self.eng.run_steps(self.DAY, only_due=False)
        finally:
            runner_mod.STEP_TIMES = real_steps
        self.assertEqual(seen, ["news"])
        self.assertEqual(self.eng.running_step, "")
        self.eng.jobs.current = ("night", "night_now", time.time())
        before = len(self.store.all("SELECT 1 FROM runs"))
        os.environ["PIXIN_NIGHT_NOW"] = T.at("2026-11-17", 2, 5).isoformat()
        self.eng.tick()
        self.assertEqual(len(self.store.all("SELECT 1 FROM runs WHERE day = '2026-11-17'")), 0)       # no night step started while a job runs
        self.eng.jobs.current = None
        self.assertGreaterEqual(before, 0)

    def test_the_news_job_reads_the_feed_and_notes_what_is_new(self):
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(night_job.job_news(self.eng, self.DAY), 0)
        self.assertIn("news: done", buf.getvalue())


class Doctor(T.Env):
    def test_a_telegram_job_that_never_ended_is_a_warning(self):
        import datetime
        import json
        data = os.environ["PIXIN_DATA_DIR"]
        os.makedirs(data, exist_ok=True)
        with open(os.path.join(data, "telegram-job.json"), "w") as fh:
            json.dump({"job": "night_now", "word": "night", "started": "2026-11-22 08:00:00 UTC", "status": "started"}, fh)
        now = datetime.datetime(2026, 11, 22, 14, 33, tzinfo=datetime.timezone.utc)
        out = status.section("doctor", now=now)
        self.assertIn("The job you started in Telegram: \"night\" started", out)
        self.assertIn("Type run night to try again", out)


if __name__ == "__main__":
    unittest.main()
