"""xflux paths fixed (30 Nov): timelines BY HANDLE (never a numeric id), search at /search with a limit, ids kept as strings, the old blocks cleared once, the 25-call cap unchanged."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import creator_feed, xflux  # noqa: E402

DAY = "2026-11-30"


class XfluxFix(T.Env):
    def test_the_night_reads_the_official_timeline_by_handle_and_never_by_id(self):
        eng = self.engine()
        eng.prepare(DAY)
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research(DAY)
        calls = self.xsrv["calls"]
        self.assertIn("/api/v1/users/pixels_online/tweets?limit=20", calls)
        self.assertFalse([c for c in calls if "/users/55/" in c or "/tweets/search" in c], calls)       # the calls that answered 502 on the live API
        self.assertEqual(self.store.one("SELECT COUNT(*) AS c FROM meta WHERE key LIKE 'x_uid:%'")["c"], 0)

    def test_the_old_blocks_are_cleared_once(self):
        self.store.put("x_search_failed", "2026-11-26")                                    # "not tried again for 3 days"
        self.store.put("voice_route", "id")
        self.store.put("voice_xflux_empty", "yes")
        self.store.put("x_uid:pixels_online", "1457538087198728200")                       # a damaged id from before
        self.store.put("x_retry:2026-11-26", "yes")
        self.assertFalse(creator_feed.search_allowed(self.store, "2026-11-27"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(creator_feed.clear_old_blocks(self.store))
        self.assertTrue(creator_feed.search_allowed(self.store, "2026-11-27"))
        self.assertEqual((self.store.get("voice_route"), self.store.get("voice_xflux_empty")), ("", ""))
        self.assertIsNone(self.store.get("x_uid:pixels_online"))
        self.assertIsNone(self.store.get("x_retry:2026-11-26"))
        self.store.put("x_search_failed", "2026-11-30")                                    # a NEW failure after the fix is respected: the clean-up does not run twice
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(creator_feed.clear_old_blocks(self.store))
        self.assertEqual(self.store.get("x_search_failed"), "2026-11-30")

    def test_the_search_fallback_works_again_after_the_timeline_fails(self):
        self.store.put("x_search_failed", "2026-11-29")
        eng = self.engine()
        eng.prepare(DAY)
        eng.xf.timeline = lambda handle, cursor=None, limit=20: (_ for _ in ()).throw(xflux.XfluxError("boom", "http", 502))
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research(DAY, retry=True)
        self.assertTrue([c for c in self.xsrv["calls"] if c.startswith("/api/v1/search?q=from%3Apixels_online")], self.xsrv["calls"])

    def test_the_cap_is_still_25_a_day(self):
        xf = self.xf()
        self.assertEqual(xflux.DAILY_CAP, 25)
        for _ in range(25):
            xf.timeline("pixels_online")
        n = len(self.xsrv["calls"])
        with self.assertRaises(xflux.XfluxError) as cm:
            xf.timeline("pixels_online")
        self.assertEqual(cm.exception.kind, "cap")
        self.assertEqual(len(self.xsrv["calls"]), n)

    def test_ids_in_the_answers_stay_strings(self):
        tweets, _, _ = self.xf().timeline("pixels_online")
        self.assertTrue(all(isinstance(t["id"], str) for t in tweets))
        got = xflux.extract_tweets({"data": [{"id": 1457538087198728201, "text": "a big id as a number"}]})
        self.assertEqual(got[0]["id"], "1457538087198728201")                                # Python keeps the digits; it is stored as text


if __name__ == "__main__":
    unittest.main()
