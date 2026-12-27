"""Dojo Picks: list/create through the door, multilingual scoring, English summaries, duplicate skip, 1-tap Feature/Skip."""
import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import door_client  # noqa: E402
import fake_door  # noqa: E402
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import creators, dojo_picks  # noqa: E402


def fake_complete(system, user, **k):
    post = user.split("POST:\n", 1)[-1]
    lang = dojo_picks.detect_language(post)
    if lang == "en":
        summary = "The creator shared a Pixels tip."
    else:
        summary = "The creator shared a Pixels guide in another language."
    return {"text": json.dumps({"language": lang, "english_summary": summary})}


class DoorPickTests(unittest.TestCase):
    def setUp(self):
        self.srv, self.state, self.url = fake_door.make()
        self.client = door_client.DoorClient(self.url, fake_door.TOKEN)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_list_picks_falls_back_when_the_route_is_missing(self):
        self.state["picks_missing"] = True
        self.assertEqual(self.client.list_picks(), {"picks": []})

    def test_list_and_create_pick(self):
        self.state["settings"] = {"publish_mode": "approval"}
        self.assertEqual(self.client.list_picks()["picks"], [])
        got = self.client.create_pick("https://x.com/farmqueen/status/1", "farmqueen", "tip", "en", "A farm tip.",
                                      47, "2026-11-16 to 2026-11-22", True, "telegram")
        self.assertTrue(got["ok"])
        self.assertEqual(got["url"], "https://www.pixelsdojo.xyz/tweets")
        rows = self.client.list_picks()["picks"]
        self.assertEqual(rows[0]["tweet_username"], "farmqueen")
        self.assertEqual(rows[0]["approved_by"], "telegram")

    def test_create_pick_is_refused_in_approval_mode_when_approved_by_auto(self):
        self.state["settings"] = {"publish_mode": "approval"}
        with self.assertRaises(door_client.DoorError) as cm:
            self.client.create_pick("https://x.com/a/status/1", "a", approved_by="auto")
        self.assertEqual(cm.exception.status, 403)


class ScoreTests(T.Env):
    DAY = "2026-11-18"

    def add(self, handle, tid, text, likes=10, created="2026-11-17T09:00:00Z"):
        self.store.add_creator_posts(handle, [{"id": tid, "text": text, "likes": likes, "created_at": created,
                                               "url": "https://twitter.com/%s/status/%s" % (handle, tid)}])

    def test_non_english_posts_are_kept_and_get_an_english_summary(self):
        self.add("FarmQueen", "11", "Guia da fazenda: plante as sementes e regue todos os dias para crescer mais rapido", likes=40)
        lang, summary = dojo_picks.describe(
            "Guia da fazenda: plante as sementes e regue todos os dias para crescer mais rapido", complete=fake_complete)
        self.assertEqual(lang, "pt")
        self.assertIn("Pixels", summary)
        rows = dojo_picks.candidates(self.store, self.door, self.DAY)
        self.assertEqual(rows[0]["tid"], "11")

    def test_giveaways_spam_and_already_featured_urls_are_skipped(self):
        self.add("FarmQueen", "21", "Giveaway! RT to win a rare pet and follow me and like this post please friends", likes=900)
        self.add("BuilderBob", "22", "Walkthrough of the new winter event quests and the rewards for finishing them", likes=50)
        self.door_state["settings"] = {"publish_mode": "approval"}
        self.door_state["picks"] = [{"tweet_url": "https://twitter.com/BuilderBob/status/22", "tweet_username": "BuilderBob"}]
        self.add("QuietCat", "23", "Quick tip: water the greenhouse crops twice when the heat event is running", likes=30)
        rows = dojo_picks.candidates(self.store, self.door, self.DAY)
        ids = [r["tid"] for r in rows]
        self.assertNotIn("21", ids)
        self.assertNotIn("22", ids)
        self.assertIn("23", ids)

    def test_language_codes_for_common_creator_languages(self):
        self.assertEqual(dojo_picks.detect_language("Ang mga tip para sa mga bagong manlalaro sa Pixels"), "tl")
        self.assertEqual(dojo_picks.detect_language("Una guia para la granja y el consejo de hoy"), "es")
        self.assertEqual(dojo_picks.detect_language("Tips untuk ladang dan permainan Pixels yang baru"), "id")
        self.assertEqual(dojo_picks.detect_language("A short farming tip for Pixels players this week"), "en")


class NominateAndTapTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()
        creators.save(self.store, ["FarmQueen"])
        self.store.add_creator_posts("FarmQueen", [{
            "id": "77001", "text": "Look at my amazing farm layout in Pixels, 30 hours of work and a full walkthrough of the paths!",
            "likes": 321, "created_at": "2026-11-16T09:00:00Z", "url": "https://twitter.com/FarmQueen/status/77001"}])
        self.eng = self.engine()

    def nominate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return dojo_picks.nominate(self.store, self.door, self.bot(), self.DAY, complete=fake_complete)

    def test_approval_mode_sends_feature_and_skip_buttons(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        info = self.nominate()
        self.assertEqual(info["handle"], "FarmQueen")
        msg = self.tg["sent"][-1]
        self.assertIn("@FarmQueen", msg["text"])
        self.assertIn("Language:", msg["text"])
        self.assertIn("English summary:", msg["text"])
        self.assertIn("77001", msg["text"])
        markup = json.loads(msg["markup"])
        self.assertEqual([b["text"] for b in markup["inline_keyboard"][0]], ["Feature on Dojo Picks", "Skip"])

    def test_feature_button_posts_the_pick_and_returns_the_live_url(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        info = self.nominate()
        self.tg["queue"].append({"update_id": 910, "callback_query": {"id": "cb-pf", "data": "pf:%d" % info["id"],
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.poll_once(timeout=0)
        self.assertEqual(len(self.door_state["picks"]), 1)
        self.assertEqual(self.door_state["picks"][0]["approved_by"], "telegram")
        self.assertTrue(any("https://www.pixelsdojo.xyz/tweets" in m["text"] for m in self.tg["sent"]))

    def test_skip_button_does_not_create_a_pick(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        info = self.nominate()
        reply = self.eng.button("ps:%d" % info["id"])
        self.assertIn("Skipped", reply)
        self.assertEqual(self.door_state.get("picks") or [], [])

    def test_auto_mode_posts_with_approved_by_auto(self):
        self.door_state["settings"] = {"publish_mode": "auto"}
        info = self.nominate()
        self.assertEqual(info["status"], "featured")
        self.assertEqual(self.door_state["picks"][0]["approved_by"], "auto")
        self.assertTrue(any("https://www.pixelsdojo.xyz/tweets" in m["text"] for m in self.tg["sent"]))

    def test_missing_picks_route_does_not_crash_nomination(self):
        self.door_state["picks_missing"] = True
        self.door_state["settings"] = {"publish_mode": "approval"}
        info = self.nominate()
        self.assertEqual(info["tid"], "77001")


if __name__ == "__main__":
    unittest.main()
