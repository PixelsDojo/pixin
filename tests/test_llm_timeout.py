"""The night chain and a provider that hangs: a free model can time out on a very long prompt (an AMA transcript part). It is given up on sooner for long prompts, not asked
again for a while after ONE timeout (the next provider answers at once), and only tried again as a last resort."""
import json
import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import fake_provider  # noqa: E402
import test_night as T  # noqa: E402
from night import llm  # noqa: E402


class Slow(T.Env):
    def setUp(self):
        super().setUp()
        self.saved_llm = (llm.TIMEOUT, llm.LONG_TIMEOUT, llm.LONG_CHARS, llm.SLOW_MINUTES, llm._clock)
        llm.TIMEOUT, llm.LONG_TIMEOUT = 1, 1
        self.now = [1000.0]
        llm._clock = lambda: self.now[0]
        self.slow_log = os.path.join(self.tmp, "p1-slow.jsonl")
        srv = fake_provider.serve(0, key="p1-key-0123456789abcdef", models=["p1-model"], name="p1", log=self.slow_log, delay=3)          # p1 answers after 3 s
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        self.providers["providers"][0]["baseUrl"] = "http://127.0.0.1:%d/v1" % srv.server_address[1]
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump(self.providers, fh)

    def tearDown(self):
        llm.TIMEOUT, llm.LONG_TIMEOUT, llm.LONG_CHARS, llm.SLOW_MINUTES, llm._clock = self.saved_llm
        super().tearDown()

    def p1_hits(self):
        try:
            with open(self.slow_log) as fh:
                return len([l for l in fh.read().splitlines() if l.strip()])
        except OSError:
            return 0

    def test_one_timeout_moves_on_and_the_slow_provider_is_not_asked_again(self):
        logs = []
        t0 = time.time()
        res = llm.complete("sys", "TASK: WRITE\nSLOT: a", log=logs.append)
        self.assertEqual(res["provider"], "p2")
        self.assertLess(time.time() - t0, 2.9)                                                   # it did not wait for p1's 3 s answer
        self.assertTrue(any("p1/p1-model: no answer in 1 s (timed out): not asked again for 30 min" in l for l in logs), logs)
        hits = self.p1_hits()
        self.assertGreaterEqual(hits, 1)
        t1 = time.time()
        res2 = llm.complete("sys", "TASK: WRITE\nSLOT: b")
        self.assertEqual(res2["provider"], "p2")
        self.assertLess(time.time() - t1, 0.9)                                                   # straight to p2: no second wait
        self.assertEqual(self.p1_hits(), hits)                                                   # p1 was not contacted again

    def test_after_the_pause_the_provider_is_tried_again(self):
        llm.complete("sys", "TASK: WRITE\nSLOT: a")
        hits = self.p1_hits()
        self.now[0] += 29 * 60
        llm.complete("sys", "TASK: WRITE\nSLOT: b")
        self.assertEqual(self.p1_hits(), hits)                                                   # 29 minutes: still skipped
        self.now[0] += 2 * 60
        llm.complete("sys", "TASK: WRITE\nSLOT: c")
        self.assertGreater(self.p1_hits(), hits)                                                 # 31 minutes: asked again first (the chain order)

    def test_a_slow_provider_is_the_last_resort_when_nothing_else_answers(self):
        llm.complete("sys", "TASK: WRITE\nSLOT: a")                                              # p1 times out and is marked slow
        os.environ["P2_KEY"] = "wrong-key"                                                       # p2 now fails with HTTP 401
        llm.TIMEOUT = llm.LONG_TIMEOUT = 8                                                       # p1 is slow, not dead: with time it answers
        logs = []
        res = llm.complete("sys", "TASK: WRITE\nSLOT: b", log=logs.append)
        self.assertEqual(res["provider"], "p1")
        self.assertTrue(any("p2/p2-model: HTTP 401" in l for l in logs), logs)

    def test_when_everything_fails_the_error_lists_the_reasons(self):
        os.environ["P2_KEY"] = "wrong-key"
        with self.assertRaises(llm.LLMUnavailable) as ctx:
            llm.complete("sys", "TASK: WRITE\nSLOT: a")
        msg = str(ctx.exception)
        self.assertIn("no model could answer", msg)
        self.assertIn("timed out", msg)
        self.assertIn("HTTP 401", msg)

    def test_other_errors_do_not_mark_a_provider_slow(self):
        os.environ["P2_KEY"] = "wrong-key"
        self.set_chain([("p2", "p2-model"), ("p1", "p1-model")])
        llm.TIMEOUT = llm.LONG_TIMEOUT = 8
        res = llm.complete("sys", "TASK: WRITE\nSLOT: a")
        self.assertEqual(res["provider"], "p1")
        self.assertEqual(llm._slow, {})                                                          # a 401 is not a timeout

    def test_a_long_prompt_gets_the_shorter_timeout(self):
        llm.TIMEOUT, llm.LONG_TIMEOUT, llm.LONG_CHARS = 5, 1, 8000
        self.assertEqual(llm.timeout_for(100), 5)
        self.assertEqual(llm.timeout_for(8000), 5)
        self.assertEqual(llm.timeout_for(8001), 1)
        t0 = time.time()
        llm.complete("sys", "TASK: WRITE\nSLOT: a\n" + "x" * 9000)
        self.assertLess(time.time() - t0, 2.9)                                                   # a long prompt: given up on after 1 s, not 5
        llm._slow.clear()
        t1 = time.time()
        res = llm.complete("sys", "TASK: WRITE\nSLOT: b")                                        # a short one waits the full 5 s, so p1's 3 s answer comes in
        self.assertEqual(res["provider"], "p1")
        self.assertGreater(time.time() - t1, 2.5)

    def test_what_counts_as_a_timeout(self):
        self.assertTrue(llm.is_timeout(socket.timeout("timed out")))
        self.assertTrue(llm.is_timeout(TimeoutError()))
        import urllib.error
        self.assertTrue(llm.is_timeout(urllib.error.URLError(socket.timeout("timed out"))))
        self.assertFalse(llm.is_timeout(ConnectionRefusedError()))
        self.assertFalse(llm.is_timeout(ValueError("bad json")))


if __name__ == "__main__":
    unittest.main()
