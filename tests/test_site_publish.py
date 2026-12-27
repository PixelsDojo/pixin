"""1-tap Telegram wiki publish, Auto-publish, and off-mode fallback. No hard-coded example posts."""
import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals, site_publish, telegram  # noqa: E402

TEXT = ("My guide to farming in Pixels. A farm has 12 slots and the speed boots cost 450 coins in the shop. Plant every slot, water the crops and sell what you do not need. " * 3).strip()
ARTICLE = {"title": "Honey in Pixels", "summary": "How honey works in Pixels and where players can find it every single day.", "category": "Farming",
           "difficulty": "Beginner", "keywords": ["honey"], "blocks": [{"type": "h2", "text": "Where"}, {"type": "p", "text": "Find bees."}]}


class SitePublishTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_DATA_DIR"] = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()
        self.eng = self.engine()
        self.eng.xf = None
        self.a = self.eng.approvals
        self.store.put("list_day", self.DAY)

    def sent(self):
        return list(self.tg["sent"])

    def texts(self):
        return [m["text"] for m in self.sent()]

    def receive_article(self):
        self.door_state["inbox"].append({"id": 1, "kind": "article", "ref": "", "title": "Farm guide", "text": TEXT, "files": []})
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.sync_inbox()
            self.eng.process_articles()

    def markup_of(self, pred):
        for m in self.sent():
            if pred(m["text"]):
                return json.loads(m["markup"]) if m.get("markup") else None
        return None

    def test_off_mode_keeps_the_draft_link_and_does_not_publish(self):
        self.door_state["settings"] = {"publish_mode": "off", "daily_publish_limit": 5}
        self.receive_article()
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        msg = [s for s in self.texts() if s.startswith("Draft ready")][0]
        self.assertIn("Not public yet", msg)
        self.assertNotIn("Tap Publish to site", msg)
        self.assertIsNone(self.markup_of(lambda t: t.startswith("Draft ready")))
        self.assertFalse(any(c[0] == "POST" and str(c[1]).endswith("/publish") for c in self.door_state["calls"]))

    def test_missing_settings_route_falls_back_to_off(self):
        self.receive_article()
        self.assertEqual(site_publish.mode_of(self.door), "off")
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        self.assertTrue(any(s.startswith("Draft ready") and "Not public yet" in s for s in self.texts()))

    def test_approval_mode_sends_publish_and_keep_buttons(self):
        self.door_state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        self.receive_article()
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        msg = [s for s in self.texts() if s.startswith("Draft ready")][0]
        self.assertIn("https://www.pixelsdojo.xyz/admin?edit=1", msg)
        self.assertIn("Tap Publish to site", msg)
        markup = self.markup_of(lambda t: t.startswith("Draft ready"))
        buttons = markup["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in buttons], ["Publish to site", "Keep as draft"])
        self.assertEqual([b["callback_data"] for b in buttons], ["p:1", "d:1"])
        self.assertEqual(telegram.publish_keyboard(1)["inline_keyboard"][0][0]["text"], "Publish to site")

    def test_publish_tap_makes_the_page_live_and_queues_shares_with_the_live_url(self):
        self.door_state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        self.receive_article()
        self.tg["queue"].append({"update_id": 800, "callback_query": {"id": "cb-pub", "data": "p:1",
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.poll_once(timeout=0)
        self.assertEqual(self.door_state["drafts"][0]["status"], "published")
        live = "https://www.pixelsdojo.xyz/pages/draft-1"
        self.assertTrue(any("Published" in s and live in s for s in self.texts()), self.texts())
        art = self.store.article(1)
        self.assertEqual(art["result"]["public_url"], live)
        self.assertTrue(art["result"].get("shared"))
        shares = [i for i in self.store.items_for("2026-11-19") if i["slot"] in ("article_x_1", "article_fb_1")]
        self.assertEqual(len(shares), 2)
        self.assertTrue(all(live in (i["text"] + " " + (i.get("link") or "")) for i in shares))
        posted = [c for c in self.door_state["calls"] if c[0] == "POST" and str(c[1]).endswith("/publish")]
        self.assertEqual(posted[-1][2]["approved_by"], "telegram")

    def test_keep_as_draft_tap_leaves_the_page_unpublished(self):
        self.door_state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        self.receive_article()
        reply = self.eng.button("d:1")
        self.assertIn("Kept as a draft", reply)
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        self.assertFalse(any(c[0] == "POST" and str(c[1]).endswith("/publish") for c in self.door_state["calls"]))
        self.assertEqual([i for d in ("2026-11-18", "2026-11-19") for i in self.store.items_for(d) if i["slot"].startswith("article_")], [])

    def test_auto_mode_publishes_at_once_and_shares_use_the_live_url(self):
        self.door_state["settings"] = {"publish_mode": "auto", "daily_publish_limit": 5}
        self.receive_article()
        self.assertEqual(self.door_state["drafts"][0]["status"], "published")
        live = "https://www.pixelsdojo.xyz/pages/draft-1"
        msg = [s for s in self.texts() if s.startswith("Published")][0]
        self.assertIn(live, msg)
        self.assertIn("Unpublish anytime in /admin/pixin", msg)
        posted = [c for c in self.door_state["calls"] if c[0] == "POST" and str(c[1]).endswith("/publish")]
        self.assertEqual(posted[-1][2]["approved_by"], "auto")
        art = self.store.article(1)
        self.assertEqual(art["result"]["public_url"], live)
        shares = [i for i in self.store.items_for("2026-11-19") if i["slot"] in ("article_x_1", "article_fb_1")]
        self.assertEqual(len(shares), 2)
        self.assertTrue(all(live in (i["text"] + " " + (i.get("link") or "")) for i in shares))

    def test_approving_a_wiki_article_in_approval_mode_offers_the_publish_buttons(self):
        self.door_state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        w = self.store.add_item(self.DAY, "wiki_article_1", "wiki_article", "X", "Honey wiki article", "gm @pixels_online new article",
                                payload={"article": ARTICLE, "facts": "x"})
        approvals.render_list(self.store, self.DAY)
        n = self.store.item(w)["number"]
        reply = self.a.handle("yes %d" % n)
        self.assertIn("Tap Publish to site", reply)
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        buttons = self.a.reply_markup["inline_keyboard"][0]
        self.assertEqual([b["callback_data"] for b in buttons], ["p:1", "d:1"])
        live = self.eng.button("p:1")
        self.assertIn("https://www.pixelsdojo.xyz/pages/draft-1", live)
        self.assertEqual(self.store.item(w)["link"], "https://www.pixelsdojo.xyz/pages/draft-1")

    def test_publish_errors_are_explained_and_the_draft_stays(self):
        self.door_state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        self.receive_article()
        for code, needle in ((403, "did not allow publishing"), (404, "could not find that draft"), (429, "publish limit")):
            self.door_state["publish_fail"] = (code, "no")
            reply = self.eng.button("p:1")
            self.assertIn(needle, reply)
            self.assertEqual(self.door_state["drafts"][0]["status"], "draft")

    def test_existing_list_buttons_still_work(self):
        self.store.add_item(self.DAY, "daily", "post", "X", "Honey", "Honey hives are sweet and this line is long enough to keep")
        approvals.render_list(self.store, self.DAY)
        n = self.store.items_for(self.DAY, "pending")[0]["number"]
        self.assertIn("Honey", self.eng.button("s:%d" % n))
        self.assertEqual(telegram.parse_reply("approve 1"), ("yes", [1]))
        self.assertEqual(telegram.parse_reply("skip 1"), ("no", [1]))


if __name__ == "__main__":
    unittest.main()
