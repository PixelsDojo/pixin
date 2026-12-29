"""Every X post ends with the configurable code line (default: use code: DOJO)."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from night import rules  # noqa: E402

CODE = "use code: DOJO"
LONG_URL = "https://www.pixelsdojo.xyz/pages/a-very-long-address-that-goes-on-and-on-and-on"


class CodeLineConfig(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("PIXIN_X_CODE_LINE", None)

    def test_the_default_line_is_use_code_dojo(self):
        os.environ.pop("PIXIN_X_CODE_LINE", None)
        self.assertEqual(rules.x_code_line(), CODE)

    def test_the_owner_can_change_the_line_with_one_setting(self):
        os.environ["PIXIN_X_CODE_LINE"] = "use code: FARM"
        out = rules.normalize("Land rentals are open. @pixels_online", allow_thread=False, allow_link=False)
        self.assertTrue(out.rstrip().endswith("use code: FARM"), out)
        self.assertNotIn(CODE, out)

    def test_an_empty_setting_turns_the_line_off(self):
        os.environ["PIXIN_X_CODE_LINE"] = ""
        out = rules.normalize("Land rentals are open. @pixels_online", allow_thread=False, allow_link=False)
        self.assertNotIn("use code:", out)
        self.assertTrue(out.rstrip().endswith("@pixels_online"), out)


class CodeLineOnPosts(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("PIXIN_X_CODE_LINE", None)

    def test_a_short_post_ends_with_the_code_line(self):
        out = rules.normalize("Land rentals are open for player housing. @pixels_online", allow_thread=False, allow_link=False)
        self.assertTrue(out.rstrip().endswith(CODE), out)
        self.assertEqual(out.lower().count(CODE.lower()), 1)
        self.assertIn("@pixels_online", out)
        self.assertLessEqual(rules.tweet_len(out), 280)
        self.assertEqual(rules.rule_check(out, allow_thread=False), [])

    def test_a_post_at_the_limit_is_trimmed_and_keeps_the_tag_the_link_and_the_code_line(self):
        # Fill the tweet so that adding the code line would pass 280. X counts the URL as 23.
        body = "Farm news. " + ("Players water crops and collect honey. " * 8)
        raw = body + " @pixels_online " + LONG_URL
        self.assertGreater(rules.tweet_len(raw) + 1 + len(CODE), 280)
        self.assertEqual(rules.tweet_len("x " + LONG_URL), 2 + 23)
        out = rules.normalize(raw, allow_thread=False, allow_link=True)
        self.assertLessEqual(rules.tweet_len(out), 280, out)
        self.assertTrue(out.rstrip().endswith(CODE), out)
        self.assertIn("@pixels_online", out)
        self.assertIn(LONG_URL, out)
        self.assertEqual(out.lower().count(CODE.lower()), 1)
        self.assertEqual(rules.rule_check(out, allow_thread=False), [])
        # the kept body is still the start of the original, not a rewrite
        self.assertTrue(out.startswith("Farm news."), out)

    def test_a_thread_gets_the_code_line_once_on_the_last_tweet(self):
        long = "@pixels_online " + " ".join("Sentence number %d tells you one more thing about farming." % i for i in range(12)) + " " + LONG_URL
        out = rules.normalize(long, allow_thread=True, allow_link=True)
        tweets = rules.split_thread(out)
        self.assertGreater(len(tweets), 1)
        self.assertTrue(all(rules.tweet_len(t) <= 280 for t in tweets), tweets)
        for t in tweets[:-1]:
            self.assertNotIn(CODE, t, t)
        self.assertTrue(tweets[-1].rstrip().endswith(CODE), tweets[-1])
        self.assertEqual(out.lower().count(CODE.lower()), 1)
        self.assertIn(LONG_URL, tweets[-1])
        self.assertTrue(tweets[0].rstrip().endswith("@pixels_online") or "@pixels_online" in tweets[0])
        self.assertEqual(rules.rule_check(out), [])

    def test_the_code_line_is_not_duplicated_when_the_model_already_wrote_it(self):
        raw = "Land rentals are open for player housing. @pixels_online\nuse code: DOJO"
        out = rules.normalize(raw, allow_thread=False, allow_link=False)
        self.assertEqual(out.lower().count(CODE.lower()), 1, out)
        self.assertTrue(out.rstrip().endswith(CODE), out)
        mixed = "Land rentals are open. Use Code: DOJO today. @pixels_online"
        kept = rules.normalize(mixed, allow_thread=False, allow_link=False)
        self.assertEqual(kept.lower().count(CODE.lower()), 1, kept)
        self.assertTrue(kept.rstrip().endswith(CODE), kept)
        thread = "Hook for the AMA. @pixels_online\n---\nThe recap continues. use code: DOJO\n---\nRead more. use code: DOJO"
        tout = rules.normalize(thread, allow_thread=True, allow_link=False)
        tweets = rules.split_thread(tout)
        self.assertEqual(tout.lower().count(CODE.lower()), 1, tout)
        self.assertTrue(tweets[-1].rstrip().endswith(CODE), tweets[-1])
        for t in tweets[:-1]:
            self.assertNotIn(CODE, t.lower())

    def test_facebook_posts_do_not_get_the_code_line(self):
        raw = "A longer Facebook post about the wiki article. " * 12
        link = "https://www.pixelsdojo.xyz/pages/honey"
        out = rules.fb_normalize(raw, link)
        self.assertNotIn(CODE, out)
        self.assertTrue(out.endswith(link))
        skipped = rules.normalize(raw, platform="Facebook")
        self.assertNotIn(CODE, skipped)

    def test_posting_adds_the_line_to_an_old_draft_and_still_fits_280(self):
        old = "gm @pixels_online " + ("water crops daily. " * 20)
        self.assertGreater(rules.tweet_len(old), 250)
        posted = rules.prepare_x_text(old, allow_thread=False)
        self.assertTrue(posted.rstrip().endswith(CODE), posted)
        self.assertLessEqual(rules.tweet_len(posted), 280, posted)
        self.assertEqual(posted.lower().count(CODE.lower()), 1)
        already = "gm @pixels_online water crops.\nuse code: DOJO"
        self.assertEqual(rules.prepare_x_text(already, allow_thread=False).lower().count(CODE.lower()), 1)


if __name__ == "__main__":
    unittest.main()
