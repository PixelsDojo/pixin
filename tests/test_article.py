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
        self.assertTrue(any(s.startswith("Article received ✅ (") and "1 picture stored" in s and "placed once the picture upload" in s for s in self.sent()), self.sent())
        self.assertEqual(self.door_state["acked"], [1])

    def test_a_word_file_is_read_with_its_headings(self):
        paras = [("Heading1", "Farming guide"), ("", TEXT), ("ListParagraph", "Plant every slot")]
        self.door_state["files"][7] = docx_bytes(paras)
        self.receive(text="", files=[{"id": 7, "name": "guide.docx", "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "size": 100}])
        self.assertTrue(self.store.article(1)["source"].startswith("# Farming guide\n\nMy guide to farming"))
        self.receive(text="")                                                               # nothing at all: not received, still acknowledged
        self.assertTrue(any("NOT received" in s for s in self.sent()))

    def test_the_article_is_edited_into_a_draft_the_link_goes_to_telegram_and_the_share_post_to_the_next_list(self):
        self.receive(text=TEXT, title="Farm guide")
        self.assertTrue(self.work())
        a = self.store.article(1)
        self.assertEqual(a["status"], "done")
        self.assertEqual(len(self.door_state["drafts"]), 1)
        self.assertEqual(self.door_state["drafts"][0]["title"], "Pixels farming guide: slots and boots")
        msgs = [s for s in self.sent() if s.startswith("Draft ready ✅")]
        self.assertEqual(len(msgs), 1)
        self.assertIn("https://www.pixelsdojo.xyz/admin/pages/1/edit", msgs[0])
        self.assertIn("Not public", msgs[0])
        share = [i for i in self.store.items_for("2026-11-19") if i["slot"] == "article_share_1"]                      # 10:00: the next list is tomorrow's
        self.assertEqual(len(share), 1)
        self.assertEqual(share[0]["kind"], "post")
        self.assertTrue(any("AFTER you publish" in f for f in share[0]["flags"]))
        self.assertEqual(a["result"]["public_url"], "https://www.pixelsdojo.xyz/pages/draft-1")
        self.assertFalse(self.work())                                                                                   # nothing more to do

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
