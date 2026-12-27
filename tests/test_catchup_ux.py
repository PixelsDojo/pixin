"""Catch-up Telegram UX: buttons on every draft, and real titles instead of wiki: shop."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals, telegram  # noqa: E402

DAY = "2026-11-16"
SHOP_EVENTS = (
    "This week in Pixels",
    "https://pixelspost.substack.com/p/shop-and-events",
    "Mon, 16 Nov 2026 08:00:00 GMT",
    "<p>New shop bundles are available this week with limited cosmetics and coin packs.</p>"
    "<p>The Farming Festival event starts on Friday with prizes for top farmers.</p>"
    "<p>Land rentals are now open for player housing plots around the map.</p>",
)


def _markup(msg):
    raw = (msg or {}).get("markup") or ""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _button_texts(markup):
    rows = (markup or {}).get("inline_keyboard") or []
    return [b.get("text") or "" for row in rows for b in row]


def _says_tap_read(text):
    return "tap read" in (text or "").lower()


class CatchupTelegramUx(T.Env):
    DAY = DAY

    def _engine_with_shop_events_feed(self):
        self.feedsrv["items"][:] = [SHOP_EVENTS]
        eng = self.engine()
        eng.prepare(self.DAY)
        self.store.put("list_day", self.DAY)
        return eng

    def test_catchup_sends_draft_cards_with_read_yes_no_edit_and_real_titles(self):
        eng = self._engine_with_shop_events_feed()
        self.tg["inject"](nf.TG_CHAT, "catchup")
        self.assertGreaterEqual(eng.poll_once(timeout=0), 1)
        sent = list(self.tg["sent"])
        self.assertTrue(sent, "catchup sent nothing")

        self.assertTrue(any("Catch-up from the last" in m["text"] for m in sent),
                        "missing catch-up summary: %s" % [m["text"][:80] for m in sent])

        drafts = [it for it in self.store.items_for(self.DAY, "pending") if str(it.get("slot") or "").startswith("catchup")]
        self.assertGreaterEqual(len(drafts), 2, "expected catch-up drafts")

        blob = "\n".join(m["text"] for m in sent)
        self.assertNotRegex(blob, r"(?i)wiki:\s*(shop|events|land rentals)\b")
        self.assertNotRegex(blob, r"(?m)^\d+\.\s+news - (shop|events|land rentals)\s*$")
        self.assertTrue(
            any(word in blob.lower() for word in ("shop bundle", "farming festival", "land rental", "honey in pixels")),
            "draft labels stayed generic: %s" % blob)

        numbered = {it["number"]: it for it in drafts if it.get("number")}
        self.assertEqual(len(numbered), len(drafts))
        for n, it in numbered.items():
            cards = [m for m in sent if _markup(m) and any(t.endswith(" %d" % n) for t in _button_texts(_markup(m)))]
            self.assertTrue(cards, "draft %d has no inline keyboard: %s" % (n, [(m["text"][:60], m.get("markup")) for m in sent]))
            texts = _button_texts(_markup(cards[0]))
            for want in ("Read %d" % n, "Yes %d" % n, "No %d" % n, "Edit %d" % n):
                self.assertIn(want, texts, "draft %d missing %s in %s" % (n, want, texts))
            expected = telegram.draft_keyboard(it)
            self.assertEqual(_markup(cards[0]), expected)

        for m in sent:
            if _says_tap_read(m["text"]):
                self.assertTrue(_markup(m), "message says Tap Read without buttons: %s" % m["text"])

        # The live bug was one plain-text catch-up blob with no reply_markup.
        lonely = [m for m in sent if "Catch-up from the last" in m["text"] and "Tap Read" in m["text"] and not m.get("markup")]
        self.assertFalse(lonely, "catch-up still sent a buttonless Tap Read summary: %s" % lonely)

    def test_list_and_morning_summary_never_say_tap_without_buttons(self):
        eng = self._engine_with_shop_events_feed()
        post = self.store.add_item(self.DAY, "daily", "post", "X", "Honey",
                                   "Honey hives are sweet and this line is long enough to keep")
        approvals.render_list(self.store, self.DAY)
        self.tg["sent"].clear()
        self.assertTrue(eng.send_list(self.DAY))
        morning = list(self.tg["sent"])
        self.assertTrue(morning)
        for m in morning:
            if _says_tap_read(m["text"]) or "tap " in m["text"].lower():
                self.assertTrue(_markup(m), "morning list says tap without buttons: %s" % m["text"])
        self.assertTrue(any(_markup(m) for m in morning), "morning list sent no buttons")

        self.tg["sent"].clear()
        self.tg["inject"](nf.TG_CHAT, "list")
        eng.poll_once(timeout=0)
        listed = list(self.tg["sent"])
        self.assertTrue(listed)
        for m in listed:
            if _says_tap_read(m["text"]) or "tap " in m["text"].lower():
                self.assertTrue(_markup(m), "list says tap without buttons: %s" % m["text"])
        pending = [it for it in self.store.number_items(self.DAY) if it.get("status", "pending") == "pending"]
        self.assertTrue(pending)
        self.assertTrue(any(_markup(m) for m in listed), "list sent no inline buttons")
        self.assertTrue(post)


class HeadlineFallback(unittest.TestCase):
    def test_generic_wiki_topic_falls_back_to_article_title(self):
        from night import catchup
        item = {
            "number": 20,
            "kind": "wiki_article",
            "topic": "wiki: shop",
            "text": "New Shop Bundles\nLimited cosmetics are in the shop this week.",
            "payload": {"article": {"title": "New Shop Bundles"}},
        }
        line = catchup.summary_line(item)
        self.assertIn("New Shop Bundles", line)
        self.assertNotIn("wiki: shop", line.lower())
        self.assertTrue(line.startswith("20."))


if __name__ == "__main__":
    unittest.main()
