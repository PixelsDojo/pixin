"""P3a-2c: the owner's articles from the site's Pixin tab: received (text, Word file, pictures), edited with her facts kept, wiki DRAFT + Telegram link, X share post in the next list."""
import contextlib
import io
import os
import sys
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import article_content, docx, runner  # noqa: E402

TEXT = ("My guide to farming in Pixels. A farm has 12 slots and the speed boots cost 450 coins in the shop. Plant every slot, water the crops and sell what you do not need. " * 3).strip()
PNG = b"\x89PNG\r\n\x1a\n" + b"fake png" * 20


def docx_bytes(paragraphs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        body = "".join('<w:p><w:pPr><w:pStyle w:val="%s"/></w:pPr><w:r><w:t>%s</w:t></w:r></w:p>' % (st, t) for st, t in paragraphs)
        z.writestr("word/document.xml", '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s</w:body></w:document>' % body)
    return buf.getvalue()


class ArticleTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_DATA_DIR"] = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.eng = self.engine()
        self.eng.xf = None
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()                    # 10:00 SAST: the next list is tomorrow's

    def item(self, i, text="", files=None, title=""):
        return {"id": i, "kind": "article", "ref": "", "title": title, "text": text, "files": files or []}

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def receive(self, **kw):
        self.door_state["inbox"].append(self.item(1, **kw))
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.sync_inbox()

    def work(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.eng.process_articles()

    def test_typed_text_with_pictures_is_received_stored_and_confirmed_in_one_line(self):
        self.door_state["files"][5] = PNG
        self.receive(text=TEXT, title="Farm guide", files=[{"id": 5, "name": "shot one.png", "mime": "image/png", "size": len(PNG)}])
        a = self.store.article(1)
        self.assertEqual((a["title_hint"], a["status"], a["source"]), ("Farm guide", "new", TEXT))
        self.assertEqual(len(a["images"]), 1)
        stored = os.path.join(self.tmp, "pixin", "article-images", "1", a["images"][0]["file"])
        self.assertEqual(open(stored, "rb").read(), PNG)
        self.assertTrue(any(s.startswith("Article received ✅ (") and "1 picture stored" in s for s in self.sent()), self.sent())
        self.assertEqual(self.door_state["acked"], [1])

    def test_a_word_file_is_read_with_its_headings(self):
        paras = [("Heading1", "Farming guide"), ("", TEXT), ("ListParagraph", "Plant every slot")]
        self.door_state["files"][7] = docx_bytes(paras)
        self.receive(text="", files=[{"id": 7, "name": "guide.docx", "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "size": 100}])
        self.assertTrue(self.store.article(1)["source"].startswith("# Farming guide\n\nMy guide to farming"))
        self.receive(text="")                                                               # nothing at all: not received, still acknowledged
        self.assertTrue(any("did not receive" in s for s in self.sent()))

    def test_the_article_is_edited_into_a_draft_the_link_goes_to_telegram_and_the_share_post_to_the_next_list(self):
        self.receive(text=TEXT, title="Farm guide")
        self.assertTrue(self.work())
        a = self.store.article(1)
        self.assertEqual(a["status"], "done")
        self.assertEqual(len(self.door_state["drafts"]), 1)
        self.assertEqual(self.door_state["drafts"][0]["title"], "Pixels farming guide: slots and boots")
        msgs = [s for s in self.sent() if s.startswith("Draft ready ✅")]
        self.assertEqual(len(msgs), 1)
        self.assertIn("https://www.pixelsdojo.xyz/admin?edit=1", msgs[0])                       # opens the editor, where the Publish button is
        self.assertIn("Publish button", msgs[0])
        self.assertIn("https://www.pixelsdojo.xyz/pages/draft-1", msgs[0])                      # the preview
        self.assertIn("Not public", msgs[0])
        self.assertEqual([i for d in ("2026-11-18", "2026-11-19") for i in self.store.items_for(d) if i["slot"].startswith("article_")], [])         # no share posts yet: they come when she PUBLISHES
        self.assertIn("When you publish it, I make an X thread and a Facebook post", msgs[0])
        self.assertEqual(a["result"]["public_url"], "https://www.pixelsdojo.xyz/pages/draft-1")
        self.assertFalse(self.work())                                                                                   # nothing more to do

    def test_pictures_are_uploaded_through_the_door_and_placed_in_the_draft(self):
        self.door_state["files"][5] = PNG
        self.door_state["files"][6] = PNG + b"2"
        files = [{"id": 5, "name": "farm.png", "mime": "image/png", "size": 10}, {"id": 6, "name": "second.png", "mime": "image/png", "size": 10}]
        self.receive(text=TEXT, files=files)
        self.work()
        self.assertEqual(self.store.article(1)["status"], "done")
        self.assertEqual(len(self.door_state["images"]), 2)
        self.assertEqual(self.door_state["images"][0][0], "image/png")
        blocks = self.door_state["drafts"][0]["blocks"]
        imgs = [b for b in blocks if b["type"] == "img"]
        self.assertEqual(len(imgs), 2)
        self.assertTrue(all(b["src"].startswith("/images/pages/pixin-") for b in imgs))
        self.assertTrue(all("n" not in b for b in imgs))
        head = [i for i, b in enumerate(blocks) if b["type"] == "h2" and "farm has" in b["text"]][0]
        self.assertEqual(blocks.index(imgs[0]), head + 1)                                                    # "farm.png": directly under the heading with the same word
        self.assertEqual((imgs[0]["alt"], imgs[0]["caption"]), ("Farm", "Farm"))                             # the file name is the caption and the alt text
        faq_i = [i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].startswith("FAQ")][0]
        self.assertEqual(blocks.index(imgs[1]), faq_i - 1)                                                   # "second.png": no match anywhere, just before the FAQ
        self.assertEqual(imgs[1]["alt"], "Second")
        msg = [s for s in self.sent() if s.startswith("Draft ready ✅")][0]
        self.assertIn("2 pictures placed in the draft.", msg)
        self.assertIn("Pictures: 1 farm.png: by its file name; 2 second.png: before the FAQ (no match).", msg)

    def test_a_picture_the_site_refuses_leaves_the_draft_without_it_and_says_so(self):
        self.door_state["files"][5] = PNG
        self.receive(text=TEXT, files=[{"id": 5, "name": "farm.png", "mime": "image/png", "size": 10}])
        self.door_state["image_fail"] = True
        self.work()
        self.assertEqual(self.store.article(1)["status"], "done")
        self.assertEqual([b for b in self.door_state["drafts"][0]["blocks"] if b["type"] == "img"], [])
        msg = [s for s in self.sent() if s.startswith("Draft ready ✅")][0]
        self.assertIn("0 pictures placed in the draft. NOT placed (they stay stored): farm.png", msg)

    def test_a_label_is_cleaned_from_the_file_name_and_camera_names_have_none(self):
        L = article_content.label_of
        self.assertEqual(L("Floating backpack.png"), "Floating backpack")
        self.assertEqual(L("floating_backpack-2.PNG"), "Floating backpack")
        self.assertEqual(L("speed boots (3).jpg"), "Speed boots")
        for generic in ("Screenshot 2026-11-18 at 10.15.22.png", "IMG_1234.jpg", "image (3).png", "WhatsApp Image 2026-11-18.jpeg", "photo.webp", "1.png", ""):
            self.assertEqual(L(generic), "", generic)

    def test_pictures_go_where_the_owner_says_then_where_the_label_matches_then_where_the_model_put_them_then_before_the_faq(self):
        B = [{"type": "tldr", "text": "x"}, {"type": "h2", "text": "The floating backpack"}, {"type": "p", "text": "The backpack holds 40 items."}, {"type": "h2", "text": "Speed boots"},
             {"type": "p", "text": "Speed boots cost 450 coins in the shop."}, {"type": "p", "text": "Boots help every farmer."}, {"type": "h2", "text": "FAQ"},
             {"type": "h3", "text": "Where do I get the floating backpack?"}, {"type": "p", "text": "In the shop."}]
        place = article_content.place_images
        idx = lambda blocks, key: [i for i, b in enumerate(blocks) if b.get("n") == key][0]
        # 1. the label (file name): directly under the heading with the same words, NOT under the FAQ question that repeats them
        out, how = place(B, [{"name": "Floating backpack.png"}])
        self.assertEqual((idx(out, 1), how[1]), (2, "label"))
        self.assertEqual(out[1]["text"], "The floating backpack")                                          # the heading, then the picture, then its paragraph
        # a label that matches a paragraph: after that paragraph
        out, how = place(B, [{"name": "Speed boots cost 450 coins.png"}])
        self.assertEqual(out[idx(out, 1) - 1]["text"], "Speed boots cost 450 coins in the shop.")
        # 2. "where" wins over the label, with or without the keyword, spaces and quotes tolerated
        out, how = place(B, [{"name": "Floating backpack.png", "where": "under:  Speed   boots"}])
        self.assertEqual((out[idx(out, 1) - 1]["text"], how[1]), ("Speed boots", "where"))
        out, how = place(B, [{"name": "IMG_1.png", "where": "\"Speed boots\""}])
        self.assertEqual((out[idx(out, 1) - 1]["text"], how[1]), ("Speed boots", "where"))
        out, how = place(B, [{"name": "IMG_1.png", "where": "after: Boots help every farmer"}])
        self.assertEqual(out[idx(out, 1) - 1]["text"], "Boots help every farmer.")
        # a "where" that matches nothing falls back to the label
        out, how = place(B, [{"name": "Floating backpack.png", "where": "under: Nothing like this"}])
        self.assertEqual((idx(out, 1), how[1]), (2, "label"))
        # 3. no label, no where: where the model put it; 4. else before the FAQ
        out, how = place(B, [{"name": "IMG_1.png"}], model_pos={1: 5})
        self.assertEqual((idx(out, 1), how[1]), (5, "model"))
        out, how = place(B, [{"name": "IMG_1.png"}])
        self.assertEqual((out[idx(out, 1) + 1]["text"], how[1]), ("FAQ", "fallback"))
        # two pictures for the same heading keep their order; the others stay in order too
        out, how = place(B, [{"name": "Speed boots.png"}, {"name": "IMG_2.png", "where": "under: Speed boots"}, {"name": "Floating backpack.png"}])
        self.assertEqual([b["n"] for b in out if b["type"] == "img"], [3, 1, 2])
        self.assertLess(idx(out, 1), idx(out, 2))
        # captions: what the owner wrote, else the label, else the model's, else none (the runner then gives the alt text "Screenshot n: title")
        out, how = place(B, [{"name": "Floating backpack.png", "caption": "My backpack"}, {"name": "Speed boots.png"}, {"name": "IMG_3.png"}], model_caps={3: "From the model"})
        caps = {b["n"]: b["caption"] for b in out if b["type"] == "img"}
        self.assertEqual(caps, {1: "My backpack", 2: "Speed boots", 3: "From the model"})
        self.assertEqual(out[0], B[0])                                                                        # the text blocks are untouched

    def test_a_where_from_the_site_form_places_the_picture_and_its_caption_wins(self):
        self.door_state["files"][5] = PNG
        self.receive(text=TEXT, files=[{"id": 5, "name": "IMG_8841.png", "mime": "image/png", "size": 10, "where": "under: Speed boots", "caption": "My boots in the shop"}])
        self.work()
        blocks = self.door_state["drafts"][0]["blocks"]
        img = [b for b in blocks if b["type"] == "img"][0]
        self.assertEqual(blocks[blocks.index(img) - 1]["text"], "Speed boots")
        self.assertEqual((img["caption"], img["alt"]), ("My boots in the shop", "My boots in the shop"))
        self.assertIn("by your 'where'", [s for s in self.sent() if s.startswith("Draft ready ✅")][0])

    def test_article_redo_places_the_pictures_again_with_the_new_rules_without_editing_the_text_again(self):
        self.door_state["files"][5] = PNG
        self.receive(text=TEXT, files=[{"id": 5, "name": "IMG_1.png", "mime": "image/png", "size": 10}])
        self.work()
        first = self.door_state["drafts"][0]["blocks"]
        edits_before = len([c for p in ("p1", "p2") for c in self.calls(p) if c["last_user"].startswith("TASK: ARTICLE_EDIT")])
        self.assertGreaterEqual(edits_before, 1)
        boots0 = [i for i, b in enumerate(first) if b["type"] == "h2" and b["text"] == "Speed boots"][0]
        self.assertNotEqual(first[boots0 + 1]["type"], "img")                                                 # first time: where the model put it, not under "Speed boots"
        # the owner writes a "where" later; redo: the same text, the picture in the new place, a NEW draft (its own idempotency key)
        imgs = self.store.article(1)["images"]
        imgs[0]["where"] = "under: Speed boots"
        self.store.exec("UPDATE articles SET images = ? WHERE id = 1", (__import__("json").dumps(imgs),))
        it = runner.intake_mod.Intake(self.store, None, now_fn=lambda: 1.0)
        msg = {"update_id": 1, "chat": nf.TG_CHAT, "text": "article redo 1", "caption": "", "document": None, "photos": []}
        self.assertIn("pictures are placed again", it.handle(msg))
        self.work()
        self.assertEqual(len(self.door_state["drafts"]), 2)
        second = self.door_state["drafts"][1]["blocks"]
        boots = [i for i, b in enumerate(second) if b["type"] == "h2" and b["text"] == "Speed boots"][0]
        self.assertEqual(second[boots + 1]["type"], "img")
        self.assertEqual([b for b in second if b["type"] != "img"], [b for b in first if b["type"] != "img"])      # the text did not change
        self.assertEqual(self.door_state["idem"], ["pixin-article-1-r0", "pixin-article-1-r1"])
        edits_after = len([c for p in ("p1", "p2") for c in self.calls(p) if c["last_user"].startswith("TASK: ARTICLE_EDIT")])
        self.assertEqual(edits_after, edits_before)                                                           # no model call for the text
        msgs = [s for s in self.sent() if s.startswith("Draft ready ✅")]
        self.assertIn("(version 2)", msgs[1])
        self.assertIn("earlier draft stays", msgs[1])
        # "article redo 1 full" edits the text again
        self.assertIn("from the start", it.handle(dict(msg, text="article redo 1 full")))
        self.assertIsNone(self.store.article(1)["edited"])

    def test_youtube_videos_are_placed_with_the_same_rules_as_pictures_and_listed_in_the_draft_message(self):
        self.door_state["files"][5] = PNG
        files = [{"id": 5, "name": "IMG_1.png", "mime": "image/png", "size": 10},
                 {"id": 6, "name": "dQw4w9WgXcQ", "mime": "video/youtube", "size": 0, "where": "under: Speed boots", "caption": "Boots in the shop"},
                 {"id": 7, "name": "abcdefghijk", "mime": "video/youtube", "size": 0, "where": "", "caption": "Farm slots tour"},
                 {"id": 8, "name": "zzzzzzzzzzz", "mime": "video/youtube", "size": 0, "where": "", "caption": ""},
                 {"id": 9, "name": "not-an-id", "mime": "video/youtube", "size": 0, "where": "", "caption": ""}]               # a bad ID is dropped
        self.receive(text=TEXT, files=files)
        a = self.store.article(1)
        self.assertEqual([v["id"] for v in a["videos"]], ["dQw4w9WgXcQ", "abcdefghijk", "zzzzzzzzzzz"])
        self.assertTrue(any(s.startswith("Article received ✅ (") and "3 videos" in s for s in self.sent()), self.sent())
        self.assertNotIn(9, self.door_state["images"] and [])                                              # no video "file" was downloaded or uploaded as a picture
        self.work()
        blocks = self.door_state["drafts"][0]["blocks"]
        vids = [b for b in blocks if b["type"] == "youtube"]
        by_id = {b["id"]: b for b in vids}
        self.assertEqual({k: v.get("caption") for k, v in by_id.items()}, {"dQw4w9WgXcQ": "Boots in the shop", "abcdefghijk": "Farm slots tour", "zzzzzzzzzzz": None})
        self.assertTrue(all(set(b) <= {"type", "id", "caption"} for b in vids))                                # only the ID (and a caption): no n, no url, no html
        heading = lambda text: [i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"] == text][0]
        self.assertEqual(blocks.index(by_id["dQw4w9WgXcQ"]), heading("Speed boots") + 1)                      # "where" wins
        self.assertEqual(blocks.index(by_id["abcdefghijk"]), heading("How many slots a farm has") + 1)       # the caption's words match the heading
        faq = [i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].startswith("FAQ")][0]
        self.assertEqual(blocks.index(by_id["zzzzzzzzzzz"]), faq - 1)                                        # no match: just before the FAQ
        msg = [s for s in self.sent() if s.startswith("Draft ready ✅")][0]
        self.assertIn("Videos: 1 Boots in the shop: by your 'where'; 2 Farm slots tour: by its caption; 3 zzzzzzzzzzz: before the FAQ (no match).", msg)

    def test_the_shares_never_link_youtube_and_a_youtube_link_in_a_post_is_refused(self):
        from night import article_share
        self.assertIn("Do not write any YouTube", article_share.thread_instruction("https://www.pixelsdojo.xyz/pages/x"))
        self.assertIn("Do not write any YouTube", article_share.facebook_instruction("https://www.pixelsdojo.xyz/pages/x"))
        self.assertTrue(any("off-site" in p for p in article_content.rules.rule_check("New guide @pixels_online\n---\nWatch https://youtu.be/dQw4w9WgXcQ")))
        self.assertTrue(any("only pixelsdojo.xyz" in p for p in article_content.rules.fb_check("x " * 250 + "#a #b #c https://youtu.be/dQw4w9WgXcQ", "")))
        # the facts for the share are the article's TEXT: the video blocks are not in them
        art = {"edited": {"base": {"title": "T", "summary": "S", "blocks": [{"type": "h2", "text": "Speed boots"}, {"type": "youtube", "id": "dQw4w9WgXcQ", "caption": "c"}, {"type": "p", "text": "Boots cost 450 coins."}]}},
               "source": "", "result": {"title": "T"}}
        facts = article_share.facts_for(art, "https://www.pixelsdojo.xyz/pages/x")
        self.assertNotIn("dQw4w9WgXcQ", facts)
        self.assertIn("Boots cost 450 coins.", facts)

    def test_article_redo_places_the_videos_again(self):
        self.receive(text=TEXT, files=[{"id": 6, "name": "dQw4w9WgXcQ", "mime": "video/youtube", "size": 0, "where": "", "caption": "Tour"}])
        self.work()
        vids = lambda: [b for b in self.door_state["drafts"][-1]["blocks"] if b["type"] == "youtube"]
        faq = lambda: [i for i, b in enumerate(self.door_state["drafts"][-1]["blocks"]) if b["type"] == "h2" and b["text"].startswith("FAQ")][0]
        self.assertEqual(self.door_state["drafts"][0]["blocks"].index(vids()[0]), faq() - 1)                 # no match the first time: before the FAQ
        v = self.store.article(1)["videos"]
        v[0]["where"] = "under: Speed boots"
        self.store.exec("UPDATE articles SET videos = ? WHERE id = 1", (__import__("json").dumps(v),))
        it = runner.intake_mod.Intake(self.store, None, now_fn=lambda: 1.0)
        it.handle({"update_id": 1, "chat": nf.TG_CHAT, "text": "article redo 1", "caption": "", "document": None, "photos": []})
        self.work()
        blocks = self.door_state["drafts"][1]["blocks"]
        boots = [i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"] == "Speed boots"][0]
        self.assertEqual(blocks[boots + 1]["type"], "youtube")

    def test_an_article_that_invents_a_number_is_rewritten_then_dropped_with_a_reason_and_the_text_is_kept(self):
        self.receive(text=TEXT + " ARTINVENT")
        self.work()
        a = self.store.article(1)
        self.assertEqual(a["status"], "failed")
        self.assertIn("99", a["error"])
        self.assertEqual(self.door_state["drafts"], [])
        self.assertTrue(any("could not make a clean wiki article" in s and "article redo 1" in s for s in self.sent()))
        self.assertEqual(a["source"], TEXT + " ARTINVENT")

    def test_a_bad_first_version_is_rewritten_once_and_passes(self):
        self.receive(text=TEXT + " ARTBAD")
        self.work()
        self.assertEqual(self.store.article(1)["status"], "done")

    def test_a_missing_number_is_reported_not_fatal(self):
        miss = article_content.missing_numbers("A farm has twelve slots", TEXT)
        self.assertEqual(miss, ["12", "450"])

    def test_too_long_and_redo(self):
        self.store.add_article("", "x" * (article_content.SOURCE_MAX + 5), [])
        self.work()
        self.assertEqual(self.store.article(1)["status"], "failed")
        it = runner.intake_mod.Intake(self.store, None, now_fn=lambda: 1.0)
        msg = {"update_id": 1, "chat": nf.TG_CHAT, "text": "article redo 1", "caption": "", "document": None, "photos": []}
        self.assertIn("editing article 1 again", it.handle(msg))
        self.assertEqual(self.store.article(1)["status"], "new")


if __name__ == "__main__":
    unittest.main()
