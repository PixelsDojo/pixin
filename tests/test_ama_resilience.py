"""The AMA recap must never stop silently. A stopped job carries on from the parts it already read, a model that cannot answer is said on the list (with what happens next),
the job says plainly what came out, and the one-off job gets an hour (20 minutes stopped it before the recap was made)."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from test_ama_content import BODY  # noqa: E402
from night import ama_content, llm  # noqa: E402
import run_once  # noqa: E402


class Killed(BaseException):
    """A job that is stopped in the middle (a restart, the time limit)."""


class Env(T.Env):
    DAY = "2026-11-21"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.saved_chunk = ama_content.CHUNK_CHARS
        ama_content.CHUNK_CHARS = 400                                              # a long transcript: several parts
        self.store.add_ama("v1", "Pixels AMA with the team - Nov 18", "https://www.youtube.com/watch?v=v1", "2026-11-17 22:00:00", "youtube", date_source="owner")
        self.tid = self.store.add_transcript(1, BODY * 4, 1, "test")
        self.eng = self.engine()
        self.eng.prepare(self.DAY)
        self.logs = []

    def tearDown(self):
        ama_content.CHUNK_CHARS = self.saved_chunk
        super().tearDown()

    def run_step(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.eng.step_ama_content(self.DAY)
        self.logs.append(buf.getvalue())
        return buf.getvalue()

    def items(self, prefix):
        return [i for i in self.store.items_for(self.DAY) if i["slot"].startswith(prefix)]

    def cached(self):
        return self.store.all("SELECT key FROM meta WHERE key LIKE ?", ("ama_notes:%d:%%" % self.tid,))


class Resume(Env):
    def test_a_stopped_job_carries_on_from_the_parts_it_already_read(self):
        real = llm.complete
        calls = []

        def dying(system, user, **kw):
            if "TASK: AMA_NOTES" in user:
                calls.append(1)
                if len(calls) == 3:
                    raise Killed()                                                  # stopped while reading part 3
            return real(system, user, **kw)
        llm.complete = dying
        try:
            with self.assertRaises(Killed):
                self.run_step()
        finally:
            llm.complete = real
        self.assertEqual(len(self.cached()), 2)                                     # parts 1 and 2 were kept as they came in
        self.assertEqual(self.items("ama_recap"), [])
        counted = []

        def counting(system, user, **kw):
            if "TASK: AMA_NOTES" in user:
                counted.append(1)
            return real(system, user, **kw)
        llm.complete = counting
        try:
            out = self.run_step()
        finally:
            llm.complete = real
        self.assertIn("notes from an earlier run reused", out)
        self.assertEqual(out.count("notes from an earlier run reused"), 2)
        n_parts = len(ama_content.chunk_text(ama_content.clean(BODY * 4))[0])
        self.assertEqual(len(counted), n_parts - 2)                                 # only the parts not yet read were asked
        self.assertEqual(len(self.items("ama_recap")), 1)
        self.assertEqual(self.cached(), [])                                         # done: the kept parts are cleared
        self.assertIn("2 reused from an earlier run", out)

    def test_each_part_is_logged_with_its_time_and_provider(self):
        out = self.run_step()
        self.assertRegex(out, r"part 1 of \d+ read by p\d in \d+ s")

    def test_a_changed_transcript_never_reuses_old_notes(self):
        cache = ama_content.PartCache(self.store, self.tid)
        cache.put(1, 3, "part text", "- old note")
        self.assertEqual(cache.get(1, 3, "part text"), "- old note")
        self.assertIsNone(cache.get(1, 3, "part text changed"))
        self.assertIsNone(cache.get(2, 3, "part text"))


class NoSilentStops(Env):
    def test_when_the_models_cannot_read_the_parts_the_list_says_so_and_the_transcript_is_kept(self):
        real = llm.complete
        llm.complete = lambda system, user, **kw: (_ for _ in ()).throw(llm.LLMUnavailable("no model could answer (p1: timed out; p2: HTTP 429)"))
        try:
            out = self.run_step()
        finally:
            llm.complete = real
        self.assertIn("too many parts could not be read", out)
        note = self.items("ama_retry_1")
        self.assertEqual((len(note), note[0]["status"]), (1, "dropped"))
        self.assertIn("no model could read 8 of 8 parts", note[0]["payload"]["reason"])               # the technical reason is kept
        self.assertIn("try again tomorrow night", note[0]["text"])                                   # the plain line says what happens next
        self.assertIn("You do not need to do anything", note[0]["text"])
        self.assertNotIn("PIXIN_RUN_ONCE", note[0]["text"])
        self.assertEqual(self.store.transcript(self.tid)["used"], 0)               # kept for the next run
        self.assertEqual(self.items("ama_recap"), [])
        # tomorrow the models answer: the note does not block the recap
        self.run_step()
        self.assertEqual(len(self.items("ama_recap")), 1)

    def test_when_the_thread_cannot_be_written_the_list_says_so(self):
        real = ama_content.make_thread
        ama_content.make_thread = lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("no model could answer"))
        try:
            self.run_step()
        finally:
            ama_content.make_thread = real
        note = self.items("ama_retry_1")
        self.assertEqual(len(note), 1)
        self.assertIn("no model could write the thread", note[0]["payload"]["reason"])
        self.assertIn("try again tomorrow night", note[0]["text"])
        self.assertEqual(self.store.transcript(self.tid)["used"], 0)

    def test_an_unexpected_error_is_a_note_on_the_list_not_a_silent_stop(self):
        real = ama_content.hosts_in
        ama_content.hosts_in = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            out = self.run_step()
        finally:
            ama_content.hosts_in = real
        self.assertIn("ama_content: FAILED: RuntimeError boom", out)
        note = self.items("ama_retry_1")
        self.assertIn("RuntimeError: boom", note[0]["payload"]["reason"])
        self.assertIn("I kept everything", note[0]["text"])
        self.assertIn("try again tomorrow night", note[0]["text"])

    def test_if_condensing_fails_the_first_notes_are_used_and_the_recap_is_still_made(self):
        real = ama_content.condense
        ama_content.condense = lambda notes, log=print: (_ for _ in ()).throw(llm.LLMUnavailable("busy"))
        try:
            out = self.run_step()
        finally:
            ama_content.condense = real
        self.assertIn("could not be condensed by any model", out)
        self.assertEqual(len(self.items("ama_recap")), 1)


class JobOutcome(Env):
    def run_job(self):
        import night_job
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = night_job.job_ama_content(self.eng, self.DAY)
        return code, buf.getvalue()

    def test_success_says_the_recap_is_in_the_list(self):
        code, out = self.run_job()
        self.assertEqual(code, 0)
        self.assertIn("the recap is in the list: reply yes", out)
        self.assertIn("transcripts waiting to be used: 1", out)

    def test_no_transcript_says_what_to_check(self):
        self.store.exec("UPDATE transcripts SET used = 1")
        code, out = self.run_job()
        self.assertEqual(code, 1)
        self.assertIn("NOTHING WAS MADE: no transcript is waiting", out)
        self.assertIn("'ama list'", out)

    def test_a_failure_is_named_with_the_note_from_the_list(self):
        real = llm.complete
        llm.complete = lambda system, user, **kw: (_ for _ in ()).throw(llm.LLMUnavailable("no model could answer"))
        try:
            code, out = self.run_job()
        finally:
            llm.complete = real
        self.assertEqual(code, 1)
        self.assertIn("NO RECAP WAS MADE", out)
        self.assertIn("NOTE ON THE LIST: no model could read", out)


class TimeLimit(unittest.TestCase):
    def test_the_ama_job_gets_an_hour_and_the_others_keep_twenty_minutes(self):
        self.assertEqual(run_once.JOB_TIMEOUTS["ama_content"], 3600)
        self.assertEqual(run_once.JOB_TIMEOUT, 1200)
        self.assertGreaterEqual(run_once.JOB_TIMEOUTS["night_now"], 2400)

    def test_run_job_uses_the_jobs_own_limit(self):
        saved, saved_py = dict(run_once.JOBS), run_once.PY
        run_once.PY = sys.executable
        try:
            run_once.JOBS["ama_content"] = [["-c", "import time\nfor i in range(3):\n    print('line', i, flush=True)\n    time.sleep(0.6)\n"]]
            run_once.JOB_TIMEOUTS["ama_content"], old = 1, run_once.JOB_TIMEOUTS["ama_content"]
            code, last = run_once.run_job("ama_content")
            run_once.JOB_TIMEOUTS["ama_content"] = old
            self.assertEqual(code, 124)                                                           # stopped at ITS limit (1 s here), not the default 20 minutes
        finally:
            run_once.JOBS.clear()
            run_once.JOBS.update(saved)
            run_once.PY = saved_py


if __name__ == "__main__":
    unittest.main()
