"""Phase 3: creator codes, multi-creator event wikis, and @pixelsdojo mention replies."""
import json
import os
import sys
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import creator_codes  # noqa: E402
import test_night as T  # noqa: E402
from night import event_wiki, mentions, rules, store as store_mod, telegram  # noqa: E402

POST_A = {
    "handle": "farmqueen",
    "tid": "101",
    "url": "https://twitter.com/farmqueen/status/101",
    "text": "Farming Festival starts Friday with prizes for the top farmers and a new seed pack in the shop.",
}
POST_B = {
    "handle": "@BuilderBob",
    "tid": "102",
    "url": "https://twitter.com/builderbob/status/102",
    "text": "The Farming Festival starts Friday. Top farmers get prizes. Seed pack is in the shop this weekend.",
}
POST_C = {
    "handle": "quietcat",
    "tid": "103",
    "url": "https://twitter.com/quietcat/status/103",
    "text": "Farming Festival starts Friday. I heard there might be a secret bonus prize for guilds.",
}


def wiki_complete(system, user, **k):
    return {"text": (
        "TITLE: Farming Festival\n"
        "SUMMARY: What creators confirmed about the Farming Festival, with single-source claims flagged.\n"
        "TLDR: The Farming Festival starts Friday with prizes for top farmers.\n"
        "## What creators confirmed\n"
        "The Farming Festival starts Friday with prizes for the top farmers.\n"
        "## Uncertain details\n"
        "A secret bonus prize for guilds is single-source.\n"
    ), "provider": "p1", "model": "p1-model"}


class CodesServer:
    def __init__(self, payload=None, status=200):
        self.payload = payload if payload is not None else {
            "codes": [
                {"handle": "@FarmQueen", "code": "FARMQUEEN", "active": True},
                {"handle": "builderbob", "creator_code": "BUILDBOB", "active": True},
                {"handle": "quietcat", "code": "QUIETCAT", "active": True},
            ]
        }
        self.status = status
        self.hits = 0
        self.auth = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits += 1
                outer.auth.append(self.headers.get("Authorization") or "")
                if self.path.split("?")[0] != "/api/pixin/creator-codes":
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(outer.payload).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class CreatorCodeTests(unittest.TestCase):
    def setUp(self):
        creator_codes.clear_cache()
        self.old = dict(os.environ)

    def tearDown(self):
        creator_codes.clear_cache()
        os.environ.clear()
        os.environ.update(self.old)

    def test_normalize_handle_strips_at_and_lowercases(self):
        self.assertEqual(creator_codes.normalize_handle("@Handle"), "handle")
        self.assertEqual(creator_codes.normalize_handle("FarmQueen"), "farmqueen")
        self.assertEqual(creator_codes.normalize_handle(""), "")

    def test_fetch_cache_and_lookup(self):
        srv = CodesServer()
        try:
            os.environ["PIXELSDOJO_SITE_URL"] = srv.url
            first = creator_codes.fetch_codes()
            self.assertEqual(first["farmqueen"], "FARMQUEEN")
            self.assertEqual(first["builderbob"], "BUILDBOB")
            self.assertEqual(creator_codes.code_for("@FarmQueen", first), "FARMQUEEN")
            hits = srv.hits
            second = creator_codes.fetch_codes()
            self.assertEqual(second, first)
            self.assertEqual(srv.hits, hits)
        finally:
            srv.close()

    def test_fallback_when_endpoint_404s_or_is_unreachable(self):
        srv = CodesServer(status=404)
        try:
            os.environ["PIXELSDOJO_SITE_URL"] = srv.url
            self.assertEqual(creator_codes.fetch_codes(force=True), {})
        finally:
            srv.close()
        creator_codes.clear_cache()
        os.environ["PIXELSDOJO_SITE_URL"] = "http://127.0.0.1:1"
        self.assertEqual(creator_codes.fetch_codes(force=True), {})

    def test_live_creators_wrapper_and_door_token_header(self):
        payload = {
            "ok": True,
            "creators": [
                {"x_handle": "@FarmQueen", "display_name": "Farm Queen", "creator_code": "FARMQUEEN",
                 "platform": "x", "notes": "listed"},
                {"x_handle": "builderbob", "display_name": "Builder Bob", "creator_code": "BUILDBOB",
                 "platform": "x", "notes": ""},
            ],
        }
        parsed = creator_codes.parse_codes(payload)
        self.assertEqual(parsed, {"farmqueen": "FARMQUEEN", "builderbob": "BUILDBOB"})
        srv = CodesServer(payload=payload)
        token = "door-token-0123456789abcdef"
        try:
            os.environ["PIXELSDOJO_SITE_URL"] = srv.url
            os.environ["PIXIN_WIKI_TOKEN"] = token
            got = creator_codes.fetch_codes(force=True)
            self.assertEqual(got["farmqueen"], "FARMQUEEN")
            self.assertEqual(got["builderbob"], "BUILDBOB")
            self.assertEqual(srv.auth[-1], "Bearer " + token)
        finally:
            srv.close()


class EventWikiTests(T.Env):
    DAY = "2026-11-18"

    def test_multi_creator_wiki_credits_every_contributor_and_matching_codes(self):
        codes = {"farmqueen": "FARMQUEEN", "builderbob": "BUILDBOB", "quietcat": "QUIETCAT"}
        made = event_wiki.build_wiki([POST_A, POST_B, POST_C], codes=codes, complete=wiki_complete)
        text = made["text"]
        self.assertIn("Credits & Creator Codes", text)
        self.assertTrue(text.strip().endswith("QUIETCAT") or "creator code QUIETCAT" in text)
        for handle, code in (("farmqueen", "FARMQUEEN"), ("builderbob", "BUILDBOB"), ("quietcat", "QUIETCAT")):
            self.assertIn("@%s" % handle, text)
            self.assertIn(code, text)
        self.assertIn(POST_A["url"], text)
        self.assertTrue(made["checked"]["uncertain"])
        self.assertTrue(any("guild" in (c["text"] or "").lower() or "secret" in (c["text"] or "").lower()
                            for c in made["checked"]["uncertain"]))
        blocks = made["article"]["blocks"]
        self.assertTrue(any(b.get("type") == "h2" and "Credits" in (b.get("text") or "") for b in blocks))
        self.assertEqual(made["article"]["title"], "Farming Festival")

    def test_group_needs_two_creators_and_single_source_is_not_clustered(self):
        clusters = event_wiki.group_posts([POST_A, POST_B, POST_C])
        self.assertEqual(len(clusters), 1)
        self.assertGreaterEqual(len({event_wiki._handle(p) for p in clusters[0]}), 2)
        self.assertEqual(event_wiki.group_posts([POST_A]), [])

    def test_draft_from_store_saves_wiki_article_for_existing_approval_flow(self):
        self.store.add_creator_posts("farmqueen", [{"id": "101", "text": POST_A["text"], "url": POST_A["url"], "likes": 3}])
        self.store.add_creator_posts("builderbob", [{"id": "102", "text": POST_B["text"], "url": POST_B["url"], "likes": 2}])
        ids = event_wiki.draft_from_store(self.store, self.DAY, codes={"farmqueen": "FARMQUEEN", "builderbob": "BUILDBOB"},
                                          complete=wiki_complete)
        self.assertEqual(len(ids), 1)
        item = self.store.item(ids[0])
        self.assertEqual(item["kind"], "wiki_article")
        self.assertTrue((item.get("payload") or {}).get("article"))
        self.assertTrue((item.get("payload") or {}).get("multi_creator"))
        again = event_wiki.draft_from_store(self.store, self.DAY, codes={}, complete=wiki_complete)
        self.assertEqual(again, [])

    def test_single_source_news_wiki_path_is_unchanged(self):
        eng = self.engine()
        eng.prepare(self.DAY)
        topic = {"key": "https://pixelspost.substack.com/p/neon-zone", "title": "The Neon Zone update is here",
                 "text": "The Neon Zone update brings a new area with new quests.", "source_title": "Pixels Post",
                 "link": "https://pixelspost.substack.com/p/neon-zone"}
        wiki_id = eng.make_news_wiki(self.DAY, "news_wiki", topic)
        self.assertTrue(wiki_id)
        item = self.store.item(wiki_id)
        self.assertEqual(item["kind"], "wiki_article")
        self.assertFalse((item.get("payload") or {}).get("multi_creator"))


class MentionTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        self.prompts = []

        def complete(system, user, **k):
            self.prompts.append({"system": system, "user": user})
            lang = "es" if "language is: es" in user else "en"
            if lang == "es":
                text = "Gracias por el aviso. Voy a revisar lo que se puede confirmar del evento."
            else:
                text = "Thanks for the tag. I will check what can be confirmed from the official notes."
            if "LONG" in user:
                text = "word " * 80
            return {"text": text, "provider": "p1", "model": "p1-model"}

        self.complete = complete

    def mention(self, **kw):
        row = {"id": "555", "handle": "traveler", "text": "@pixelsdojo when does the Farming Festival start?",
               "url": "https://twitter.com/traveler/status/555"}
        row.update(kw)
        return row

    def test_one_reply_per_tag_survives_a_second_scan(self):
        a = mentions.handle_mention(self.store, self.mention(), day=self.DAY, complete=self.complete)
        b = mentions.handle_mention(self.store, self.mention(), day=self.DAY, complete=self.complete)
        self.assertEqual(a, "queued")
        self.assertEqual(b, "duplicate")
        rows = self.store.all("SELECT tweet_id, status FROM mention_replies")
        self.assertEqual(len(rows), 1)
        items = [it for it in self.store.items_for(self.DAY) if it["kind"] == "mention_reply"]
        self.assertEqual(len(items), 1)
        counts = mentions.scan(self.store, mentions=[self.mention()], day=self.DAY, complete=self.complete)
        self.assertEqual(counts["duplicate"], 1)
        self.assertEqual(len(self.store.all("SELECT tweet_id FROM mention_replies")), 1)

    def test_self_mention_is_skipped(self):
        status = mentions.handle_mention(
            self.store, self.mention(id="777", handle="pixelsdojo", text="@pixelsdojo hello from myself"),
            day=self.DAY, complete=self.complete)
        self.assertEqual(status, "self")
        self.assertEqual(self.store.items_for(self.DAY), [])

    def test_reply_stays_under_280_and_prompt_matches_language(self):
        spanish = self.mention(id="888", text="@pixelsdojo cuando empieza el festival de la granja? gracias")
        draft = mentions.draft_reply(spanish, complete=self.complete)
        self.assertEqual(draft["language"], "es")
        self.assertIn("SAME language", draft["prompt"])
        self.assertIn("language is: es", draft["prompt"])
        self.assertLess(rules.tweet_len(draft["text"]), 280)
        long_m = self.mention(id="889", text="@pixelsdojo LONG please write a huge answer about the festival")
        long_draft = mentions.draft_reply(long_m, complete=self.complete)
        self.assertLess(rules.tweet_len(long_draft["text"]), 280)
        self.assertLessEqual(len(long_draft["text"]), 279)

    def test_queued_draft_gets_read_yes_no_edit_and_auto_reply_stays_off(self):
        self.assertFalse(mentions.auto_reply_on({}))
        mentions.handle_mention(self.store, self.mention(), day=self.DAY, complete=self.complete)
        item = next(it for it in self.store.items_for(self.DAY) if it["kind"] == "mention_reply")
        self.store.number_items(self.DAY)
        item = self.store.item(item["id"])
        keys = telegram.draft_keyboard(item)
        labels = [b["text"].split()[0] for b in keys["inline_keyboard"][0]]
        self.assertEqual(labels, ["Read", "Yes", "No", "Edit"])
        with open(os.path.join(ROOT, "pixin", "night", "mentions.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("Don't miss out", src)
        self.assertNotIn("Thanks for the tag. I will check this", src)
        self.assertNotRegex(src, r"(?i)canned replies\s*=")
        with open(os.path.join(ROOT, "pixin", "SOUL.md"), encoding="utf-8") as fh:
            soul = fh.read()
        self.assertIn("Cheeky apprentice", soul)
        self.assertIn("calm night scout", soul)
        self.assertIn("quiet min-maxer", soul)
        draft = mentions.draft_reply(self.mention(), complete=self.complete)
        self.assertIn("Cheeky apprentice", draft["system"])

    def test_spam_and_bot_loops_are_skipped(self):
        status = mentions.handle_mention(
            self.store, self.mention(id="999", handle="spambot", text="@pixelsdojo follow back and check my page"),
            day=self.DAY, complete=self.complete)
        self.assertEqual(status, "spam")
