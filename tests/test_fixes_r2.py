"""Fixes release: summary always 40-160 (and the door refusing keeps the item), split prices, OUT providers skipped by every role, chat wording."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
import probe_models  # noqa: E402
import status  # noqa: E402
from night import approvals, llm, rules, sources  # noqa: E402

DAY = "2026-11-24"


class Prices(unittest.TestCase):
    def test_inline_tags_and_nbsp_do_not_split_a_decimal(self):
        for raw in ("Bundle for $0.<b>12</b> each", "Bundle for $0.<span>12</span> each", "Bundle for $0.&nbsp;12 each", "Bundle for $0. 12 each"):
            self.assertIn("$0.12", sources.plain(raw), raw)
        self.assertIn("$1.10", sources.plain("<p>Pack: $1.<em>10</em></p>"))

    def test_sentences_and_block_tags_still_split(self):
        self.assertEqual(sources.plain("<p>Won in 2025. 12 players</p><p>next</p>"), "Won in 2025. 12 players next")
        self.assertEqual(rules._numbers(sources.plain("$0.<b>12</b> and $1.<b>10</b>")), {".12", "1.10"})   # one number each, as the checker normalises them


class Summary(unittest.TestCase):
    BLOCKS = [{"type": "tldr", "text": "Honey comes from bees on your land."}, {"type": "p", "text": "Place a hive and collect after a day."}]

    def test_always_between_40_and_160(self):
        for s in ("", "Short.", "x" * 400, "word " * 80, "A fine summary of exactly the right size, ok."):
            out = rules.fit_summary(s, "Honey", self.BLOCKS)
            self.assertTrue(40 <= len(out) <= 160, (s[:10], len(out)))
        self.assertTrue(40 <= len(rules.fit_summary("", "T", [])) <= 160)
        self.assertTrue(40 <= len(rules.fit_summary("", "", [])) <= 160)

    def test_a_good_summary_is_unchanged(self):
        good = "A guide to honey: where it comes from and how to collect it."
        self.assertEqual(rules.fit_summary(good, "Honey", self.BLOCKS), good)


class DoorRefuses(T.Env):
    def test_a_short_summary_is_repaired_before_sending_and_a_refusal_keeps_the_item(self):
        art = {"title": "Honey", "summary": "Short", "category": "Guides", "difficulty": "Intermediate", "keywords": ["honey"], "blocks": list(Summary.BLOCKS)}
        iid = self.store.add_item(DAY, "wiki_article_1", "wiki_article", "X", "Honey", "gm @pixels_online new article", payload={"article": art})
        self.store.number_items(DAY)
        self.store.put("list_day", DAY)
        sent = []

        def refuse(body):
            sent.append(body)
            e = RuntimeError("invalid draft")
            e.problems = ["summary must be at least 40 characters"]
            raise e
        self.door.create_draft = refuse
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        out = a.handle("yes 1")
        self.assertTrue(40 <= len(sent[0]["summary"]) <= 160)
        self.assertIn("NOT approved yet", out)
        self.assertIn("not lost", out)
        self.assertIn("same yes again", out)
        self.assertEqual(self.store.item(iid)["status"], "pending")


class OutProviders(unittest.TestCase):
    def st(self, name, **kw):
        base = {"name": name, "keyState": "ok", "configured": True, "results": [{"provider": name, "model": name + "-m", "tier": 0, "realOk": True}]}
        base.update(kw)
        return base

    def test_out_providers(self):
        cf = self.st("cloudflare", results=[{"provider": "cloudflare", "model": "@cf/meta/llama-4-scout", "tier": 1, "realOk": True}, {"provider": "cloudflare", "model": "big", "tier": None, "error": "plan-gated"}])
        sts = [self.st("nvidia"), cf, self.st("groq", keyState="rejected"), self.st("empty", results=[])]
        self.assertEqual(probe_models.out_providers(sts, {"nvidia"}), {"cloudflare", "groq", "empty"})
        self.assertEqual(probe_models.out_providers(sts, None), {"groq", "empty"})

    def test_choose_never_puts_an_out_provider_in_a_role_list(self):
        cf = self.st("cloudflare", results=[{"provider": "cloudflare", "model": "@cf/meta/llama-4-scout-17b", "tier": 0, "realOk": True, "realTested": True},
                                            {"provider": "cloudflare", "model": "big", "tier": None, "error": "plan-gated"}])
        sts = [self.st("nvidia"), cf, self.st("gemini")]
        roles = {"chat": {"exclude": ["llama"]}, "writer": {"prefer": ["cloudflare", "nvidia"]}, "checker": {}, "reader": {}}
        sel = probe_models.choose(sts, roles=roles)
        for role in ("chat", "writer", "checker", "reader"):
            self.assertNotIn("cloudflare", {e["provider"] for e in sel["roles"][role]}, role)


class OutAtRuntime(T.Env):
    def test_role_chain_skips_a_provider_that_is_out_now(self):
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "p1", "model": "p1-model"}, "fallbacks": [],
                                     "roles": {"writer": [{"provider": "p2", "model": "p2-model"}, {"provider": "p1", "model": "p1-model"}]}},
                       "providers": [{"name": "p1", "keyState": "ok", "configured": True, "results": [{"model": "p1-model", "tier": 0}]},
                                     {"name": "p2", "keyState": "ok", "configured": True, "results": [{"model": "p2-model", "tier": None, "error": "refused"}]}]}, fh)
        self.assertEqual(llm.role_chain("writer"), [("p1", "p1-model")])


class ChatWording(unittest.TestCase):
    def test_soul_and_manual_and_status(self):
        here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin")
        soul = open(os.path.join(here, "SOUL.md")).read()
        self.assertIn("posted all", soul)
        self.assertIn("Never guess", soul)
        import manual
        self.assertIn("posted all", manual.manual_full() % (1, "x") if "%d" in manual.manual_full() else manual.manual_full())
        self.assertEqual(status.nocode("companion promo 2026-W48"), "companion promo")


if __name__ == "__main__":
    unittest.main()
