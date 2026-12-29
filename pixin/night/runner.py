"""The night engine: research, drafts, checker, queue files, and the 04:30 SAST Telegram list. Idempotent per day (every step is recorded), so a restart in
the middle of the night resumes instead of repeating. Code fetches; the AI only writes and checks."""
import datetime
import json
import os
import re
import sys
import threading
import time

from . import ama as ama_mod, ama_content, approvals, article_content, article_share, catchup as catchup_mod, docx as docx_mod, creator_feed, creators as creators_mod, calendar, community_roundup, dojo_picks, event_wiki, events as events_mod, logfile, giveaways as giveaways_mod, intake as intake_mod, mentions, news_topics, owner_repost, runjobs, facts as facts_mod, llm, ready, rules, site_publish, sources, store as store_mod, telegram, voice, words, writer, xflux as xflux_mod
from .calendar import SAST
import status as status_mod

LOG_PREFIX = "[pixin-night] "
STEP_TIMES = [("news", 1, 0), ("ama_watch", 1, 10), ("x_research", 1, 20), ("voice_guide", 1, 40), ("slots", 2, 0), ("x_research_retry", 2, 20), ("ama_content", 2, 30), ("extras", 2, 40), ("suggestions", 3, 0), ("queue_files", 3, 20)]
LIST_AT = (4, 30)


def active_steps():
    """The night timetable: the behaviour file when it is valid, otherwise STEP_TIMES. Never raises."""
    try:
        from . import behaviour
        got = behaviour.timetable()
    except Exception:
        got = None
    return got[0] if got else STEP_TIMES


def active_list_at():
    try:
        from . import behaviour
        got = behaviour.timetable()
    except Exception:
        got = None
    return got[1] if got else LIST_AT
WORKSPACE = os.environ.get("PIXIN_QUEUE_DIR", os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "workspace", "pixin-queue"))
MAX_NEWS_EXTRAS = 6
AMA_PROVIDER_RETRIES = 3          # failed nights caused by providers being unavailable, then the transcript is marked used and the report says so


def provider_unavailable(err):
    """True when a draft failed because no second provider could fact-check it (budget, 429, or every other helper down)."""
    t = str(err or "").lower()
    return "no other provider" in t or "could not fact-check" in t or "night budget" in t


def log(msg):
    print(LOG_PREFIX + msg, flush=True)
    logfile.write("night", msg)                    # also on the volume (rotated), so Pixin can read and explain his own log


def clock():
    """Now, as an aware datetime. PIXIN_NIGHT_NOW (an ISO time with offset, for tests) overrides the real clock."""
    fixed = os.environ.get("PIXIN_NIGHT_NOW")
    if fixed:
        return datetime.datetime.fromisoformat(fixed)
    return datetime.datetime.now(datetime.timezone.utc)


def blocks_from_text(text):
    """The article text the writer produced -> the door's structured blocks (h2, h3, p, tldr, ul). No HTML ever."""
    title = summary = ""
    blocks, bullets, para = [], [], []

    def flush_para():
        if para:
            blocks.append({"type": "p", "text": " ".join(para).strip()})
            para.clear()

    def flush_bullets():
        if bullets:
            blocks.append({"type": "ul", "items": list(bullets)})
            bullets.clear()
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r"^(TITLE|SUMMARY|TLDR)\s*:\s*(.+)$", line, re.I)
        if m:
            flush_para(); flush_bullets()
            k, v = m.group(1).upper(), m.group(2).strip()
            if k == "TITLE":
                title = v
            elif k == "SUMMARY":
                summary = v
            else:
                blocks.append({"type": "tldr", "text": v})
        elif line.startswith("### "):
            flush_para(); flush_bullets(); blocks.append({"type": "h3", "text": line[4:].strip()})
        elif line.startswith("## "):
            flush_para(); flush_bullets(); blocks.append({"type": "h2", "text": line[3:].strip()})
        elif re.match(r"^[-*] ", line):
            flush_para(); bullets.append(line[2:].strip())
        elif not line:
            flush_para(); flush_bullets()
        else:
            flush_bullets(); para.append(line)
    flush_para(); flush_bullets()
    return title, summary, blocks


class Engine:
    def __init__(self, store, door=None, xf=None, bot=None, feed_fn=None):
        self.store, self.door, self.xf, self.bot = store, door, xf, bot
        self.feed_fn = feed_fn or sources.pixels_post
        self.feed = []
        self.feed_day = None
        self.facts = None
        self.approvals = approvals.Approvals(store, door, day_fn=lambda: calendar.day_str(calendar.now_sast(clock())), log=log, facts_for=self._facts_for)
        self.approvals.on_giveaway = self.giveaway_now
        self.running_step = ""                                      # the night step that is working right now (a job started from Telegram waits for it)
        self.last_catchup_ids = []
        self.jobs = runjobs.JobRunner(send=self._say, engine_busy=lambda: self.running_step, now=lambda: clock().timestamp(), day_fn=lambda: calendar.day_str(calendar.now_sast(clock())), log=log)
        self.approvals.on_run = self.jobs.handle                    # "run <job>" in Telegram
        self.approvals.on_redo = self.redo_item                      # "redo N" in Telegram
        self.approvals.on_catchup = self.catchup_now                 # "catchup" / "catchup 5" in Telegram
        self.approvals.on_published = self.wiki_published            # a wiki draft went live: store the url and queue shares
        self.intake = intake_mod.Intake(store, bot, log=log, now_fn=lambda: clock().timestamp(), on_transcript=self.on_transcript, on_article=self.on_article, on_change=self.write_ama_file, on_share=self.share_now, on_ama_date=self.ama_set_date,
                                    on_ama_fetch=self.ama_fetch_command, day_fn=lambda: calendar.day_str(calendar.now_sast(clock())))

    def on_transcript(self, row, transcript_id):
        log("ama_content: the transcript of \"%s\" is saved; the weekly check writes the recap the same cycle, otherwise at 02:30 SAST" % row["title"][:60])

    def on_article(self, *a, **k):
        return None

    def _facts_for(self, item):
        return (item.get("payload") or {}).get("facts", "")

    def _say(self, text):
        """A plain message to the owner (used by jobs started from Telegram, from their own thread)."""
        if self.bot:
            self.bot.send(text)

    # ---- alerts go to the owner at once ----
    def alert(self, text):
        log("ALERT: " + text[:160])
        if self.bot:
            try:
                self.bot.send("🔔 " + text)
            except telegram.TelegramError as err:
                log("could not send the alert: %s" % err)

    def prepare(self, day):
        self.store.seed()
        self.xf and setattr(self.xf, "day", day)
        if not self.feed or self.feed_day != day:                  # read again every new day: a service that runs for weeks must see new posts
            try:
                self.feed = self.feed_fn()
                self.feed_day = day
            except Exception as err:
                log("the Pixels Post feed could not be read: %s" % str(err)[:120])
                self.feed = self.feed if self.feed_day else []
        for it in self.feed:
            it["is_event"], it["is_ama"] = sources.is_event(it), sources.is_ama(it)
        self.facts = facts_mod.Facts(self.store, self.door, self.xf, self.feed, day, log)

    # ---- the steps ----
    def step_news(self, day):
        new = [it for it in self.feed if not self.store.seen("feed", it["key"])]
        for it in new:
            self.store.mark_seen("feed", it["key"])
        log("news: %d new Pixels Post items" % len(new))
        self.step_events(day)

    def step_events(self, day):
        """Events announced in the Pixels Post or on @pixels_online (the posts already read tonight, no extra xflux calls): ONE alert listing the new ones, with what Pixin could read
        of the date and the start time and what it needs from the owner."""
        events_mod.detect(self.store, self.feed, datetime.date.fromisoformat(day), log)
        try:
            n = events_mod.send_alerts(self.store, self.bot, log)
            if n:
                log("events: the announcement alert for %d event(s) was sent" % n)
        except telegram.TelegramError as err:
            log("could not send the event alert (tried again at the next step): %s" % err)

    def events_tick(self):
        """The day-of reminder at the start time; also retries an alert that could not be sent."""
        now = calendar.now_sast(clock())
        try:
            events_mod.send_alerts(self.store, self.bot, log)
            events_mod.remind_due(self.store, self.bot, now, log)
        except telegram.TelegramError as err:
            log("events: could not send (tried again in a moment): %s" % err)
        except Exception as err:
            log("events: %s %s" % (type(err).__name__, str(err)[:120]))

    def _publish_once(self, key, value):
        sig = json.dumps(value, sort_keys=True)
        if self.store.get("inbox_sig_" + key) != sig:
            if key == "amas_waiting":
                self.door.publish_amas(value)
            else:
                self.door.publish_state(key, value)
            self.store.put("inbox_sig_" + key, sig)

    def ready_posts(self):
        """What is waiting in 'Ready to post' (for the site's Pixin tab and its 'Mark all as posted' button)."""
        items = {i["id"]: i for i in self.store.approved_posts(60)}
        out = []
        for iid in ready.ready_ids(self.store):
            it = items[iid]
            out.append({"id": iid, "kind": "Facebook post" if it.get("platform") == "Facebook" else ready.KIND.get(it["kind"], "Post"), "topic": (it["topic"] or "")[:80], "day": it["day"]})
        return out

    def open_questions(self):
        """The list's open questions (what 'note N: ...' answers), for the site's Pixin tab."""
        day = self.store.get("list_day")
        if not day:
            return []
        return [{"n": it["number"], "topic": it["topic"][:80], "text": it["text"][:600]} for it in self.store.items_for(day, "pending") if it["kind"] == "question" and it["number"]]

    def sync_inbox(self):
        """The site's /admin Pixin tab: publish what it shows (AMAs waiting, open questions, the creator list; each only when it changed), then collect what the
        owner sent there: transcripts, voice examples, the creator list, answers to questions. Each is handled, confirmed on Telegram in one line, and only then
        deleted from the site's inbox."""
        if not self.door:
            return 0
        rows = self.store.amas()[-30:]                                      # every AMA, newest last: the site lists the waiting ones for a transcript and all of them for a date change
        self._publish_once("amas_waiting", [{"n": r["n"], "title": r["title"], "stream": ama_mod.when_text(r), "link": r["link"] or "", "status": r["status"], "date": ama_mod.sast_day(r)} for r in rows])
        self._publish_once("open_questions", self.open_questions())
        self._publish_once("creators", creators_mod.get(self.store))
        self._publish_once("ready_posts", self.ready_posts())
        got = 0
        for it in (self.door.inbox_pending().get("items") or []):
            kind = it.get("kind") or "transcript"
            try:
                reply, counted = self.handle_inbox_item(kind, it)
            except Exception as err:
                log("inbox: %s item failed: %s %s" % (kind, type(err).__name__, str(err)[:120]))
                continue                                                 # not acknowledged: it is tried again next minute
            got += counted
            self.door.inbox_ack([it["id"]])
            log("inbox: " + reply[:120])
            if self.bot:
                try:
                    self.bot.send(reply)
                except telegram.TelegramError as err:
                    log("could not send: %s" % err)
        return got

    def handle_inbox_item(self, kind, it):
        """-> (the one-line confirmation, 1 if it counted as received). Raises on a real failure so the item stays in the site's inbox."""
        text = it.get("text") or ""
        if kind == "transcript":
            try:
                row = self.store.ama(int(it.get("ref")))
            except (TypeError, ValueError):
                row = None
            if not row:
                return "You sent a transcript from the site for an AMA I no longer know (%s), so I did not use it. Nothing to do unless you meant another AMA: type ama list." % str(it.get("title"))[:80], 0
            self.store.add_chunk("transcript", row["n"], text, "site /admin", self.intake.now())
            reply = self.intake.finish(row, "site /admin")
            self.write_ama_file()
            return reply, 1
        if kind == "ama_date":
            try:
                n = int(it.get("ref"))
            except (TypeError, ValueError):
                return "You sent a date from the site for an AMA I do not know (%s), so I did not use it. Type ama list to see the AMAs I know." % str(it.get("title"))[:80], 0
            day = text.strip()
            why = ama_mod.date_problem(day, self.intake.now())
            if why or not self.store.ama(n):
                return "I did not use the air date from the site. %s" % (why or "I do not have AMA number %d. Type ama list to see them." % n), 0
            return self.ama_set_date(n, day, "the site"), 1
        if kind == "voice":
            posts = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) >= 10]
            before = len(voice.examples(self.store))
            for p in posts:
                voice.add_example(self.store, p)
            total = len(voice.examples(self.store))
            line = "Got your posts ✅ (%d new, %d saved in total)" % (total - before, total)
            if total < voice.MIN_EXAMPLES:
                line += ". I need at least %d to learn how you write." % voice.MIN_EXAMPLES
            elif not os.path.exists(writer.VOICE_FILE) and self.store.get("voice_guide_drafted") != "yes":
                line += ". Tonight I will write up your style, and it will be in your list at 04:30."
            else:
                line += "."
            return line, 1
        if kind == "posted":
            reply = self.approvals.posted("all")
            return ("You pressed \"Mark all as posted\" on the site. " + reply), 1
        if kind == "article":
            return self.receive_article(it), 1
        if kind == "creators":
            handles, bad = creators_mod.parse_list(text)
            creators_mod.save(self.store, handles)
            self.store.put("inbox_sig_creators", "")                       # publish the cleaned list back to the page
            return "Creator list saved ✅ (%d creator%s)%s." % (len(handles), "" if len(handles) == 1 else "s", (". I skipped these because they do not look like handles: " + ", ".join(bad[:5])) if bad else ""), 1
        if kind == "note":
            n = int(it.get("ref"))
            res = self.approvals._note(n, text)
            self.store.put("inbox_sig_open_questions", "")
            return ("Thanks ✅ I noted your answer to number %d." % n) if res.startswith("Thanks") else res, 1
        return "Something came from the site that I did not understand, so I ignored it. Nothing to do. If it was important, send it again."  % (), 0

    def receive_article(self, it):
        """An article from the site's Pixin tab: its text (typed or from the Word file) and its pictures are stored; the editing follows (process_articles)."""
        files = it.get("files") or []
        text = (it.get("text") or "").strip()
        for f in files:
            if str(f.get("mime", "")).endswith("wordprocessingml.document"):
                try:
                    doc = docx_mod.to_text(self.door.inbox_file(f["id"]))
                except ValueError as err:
                    return "I could not read your Word file, so I did not receive the article. Save it again as .docx, or paste the text on the site."
                text = (doc + ("\n\n" + text if text else "")).strip()
        if len(text) < 200:
            return "There is too little text to make an article (only %d characters), so I did not receive it. Please send the full text." % len(text)
        level = next((l for l in article_content.LEVELS if l.lower() == str(it.get("ref") or "").strip().lower()), "")            # the Level chosen on the site's form
        videos = [{"id": str(f.get("name") or ""), "where": (f.get("where") or "").strip(), "caption": (f.get("caption") or "").strip()}
                  for f in files if f.get("mime") == "video/youtube" and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(f.get("name") or ""))]          # only the 11-character video ID
        aid = self.store.add_article(it.get("title") or "", text, [], level=level, videos=videos)
        folder = os.path.join(os.environ.get("PIXIN_DATA_DIR", os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")), "article-images", str(aid))
        images = []
        for n, f in enumerate([f for f in files if str(f.get("mime", "")).startswith("image/")], 1):
            data = self.door.inbox_file(f["id"])                                   # a failure here stops before the ack: it is tried again
            os.makedirs(folder, exist_ok=True)
            name = "%02d-%s" % (n, re.sub(r"[^A-Za-z0-9._-]", "_", f.get("name") or "picture")[:60])
            with open(os.path.join(folder, name), "wb") as fh:
                fh.write(data)
            images.append({"file": name, "name": f.get("name") or name, "mime": f.get("mime"), "where": (f.get("where") or "").strip(), "caption": (f.get("caption") or "").strip()})
        self.store.exec("UPDATE articles SET images = ? WHERE id = ?", (json.dumps(images), aid))
        words = len(text.split())
        return ("Article received ✅ (%d words%s%s%s). I am editing it now: the draft link follows." % (words, (", level %s" % level) if level else "",
                                                                                                       (", %d video%s" % (len(videos), "" if len(videos) == 1 else "s")) if videos else "", (", %d picture%s stored" % (len(images), "" if len(images) == 1 else "s")) if images else "")
                + (" I place them in the draft." if images else ""))

    def next_list_day(self):
        """The day of the next 04:30 list: today if it has not been sent yet, else tomorrow."""
        now = calendar.now_sast(clock())
        d = calendar.day_str(now)
        if (now.hour, now.minute) >= active_list_at() or self.store.step_done(d, "list_sent"):
            return calendar.day_str(now + datetime.timedelta(days=1))
        return d

    def process_articles(self):
        """Edits ONE waiting article, creates the wiki DRAFT, tells the owner the link on Telegram, and puts the X share post in the next list."""
        art = self.store.next_article()
        if not art:
            return False
        self.store.set_article(art["id"], "working")
        say = lambda m, markup=None: self.bot.send(m, reply_markup=markup) if self.bot else None

        def fail(why):
            self.store.set_article(art["id"], "failed", error=why)
            log("article %d failed: %s" % (art["id"], why))
            try:
                say("Article %d: I could not make a clean wiki article (%s). Your text is kept. Say: article redo %d to try again." % (art["id"], why[:200], art["id"]))
            except telegram.TelegramError:
                pass
        if len(art["source"]) > article_content.SOURCE_MAX:
            return fail("it is %d characters; I can edit up to %d in one go, please send it in two parts" % (len(art["source"]), article_content.SOURCE_MAX)) or True
        if not self.door:
            return fail("the wiki door is not set up") or True
        if not self.facts:
            self.prepare(calendar.day_str(calendar.now_sast(clock())))
        try:
            cats = self.facts.categories()
        except Exception:
            cats = []
        related, _ = self.related_and_outline([l for l in art["source"].split("\n") if l.strip()][:12])
        images = art["images"]
        cached = art.get("edited")
        try:
            if cached and art["rev"] > 0:
                # "article redo N": the text stays as it was edited; only the pictures are placed again (with the current rules)
                model = cached.get("model") or {}
                blocks, how = article_content.place_images(cached["base"]["blocks"], images, {int(k): v for k, v in (model.get("pos") or {}).items()}, {int(k): v for k, v in (model.get("caps") or {}).items()},
                                                           art.get("videos") or [])
                made = {"article": dict(cached["base"], blocks=blocks), "how": how, "flags": list(cached.get("flags") or []), "writer": cached.get("writer", ""), "checker": cached.get("checker", "")}
            else:
                made = article_content.make_article(art["title_hint"], art["source"], cats, related, log, blocks_from_text, images=images, level=art.get("level") or "", videos=art.get("videos") or [])
                self.store.set_article_edited(art["id"], {"base": made["base"], "model": made["model"], "writer": made["writer"], "checker": made["checker"], "flags": made["flags"]})
        except (writer.Dropped, llm.LLMUnavailable) as err:
            return fail(str(err)) or True
        placed, picture_note = self.place_pictures(art, made["article"])
        try:
            res = self.door.create_draft(dict(made["article"], idempotency_key="pixin-article-%d-r%d" % (art["id"], art["rev"])))
        except Exception as err:
            probs = getattr(err, "problems", None) or []
            return fail("the wiki refused the draft: %s %s" % (str(err)[:100], "; ".join(probs[:3]))) or True
        site = facts_mod.SITE
        edit_url = site + (res.get("admin_edit_path") or "/admin")
        preview_url = site + (res.get("preview_path") or ("/pages/%s" % res.get("slug")))
        public = "%s/pages/%s" % (site, res.get("slug"))
        result = {"slug": res.get("slug"), "id": res.get("id"), "edit_url": edit_url, "public_url": public, "title": made["article"]["title"], "flags": made["flags"]}
        self.store.set_article(art["id"], "done", result=result)
        extra_bits = []
        if art["rev"]:
            extra_bits.append("The earlier draft stays in /admin: delete it there if you do not need it.")
        if made["flags"]:
            extra_bits.append("⚠ " + "; ".join(made["flags"]))
        if art.get("videos") and made.get("how"):
            extra_bits.append(self.video_summary(art["videos"], made["how"]))
        if picture_note:
            extra_bits.append(picture_note)
            if made.get("how"):
                extra_bits.append(self.placement_summary(art["images"], made["how"]))
        published = site_publish.after_draft(self.door, self.store, res, {"article_id": art["id"], "title": made["article"]["title"],
                                                                          "slug": res.get("slug"), "edit_url": edit_url, "public_url": public})
        markup = published.get("markup")
        if published.get("published"):
            result = dict(result, public_url=published.get("url") or public, published=True)
            self.store.set_article(art["id"], "done", result=result)
            try:
                self.wiki_published(published.get("info") or {"article_id": art["id"], "public_url": result["public_url"]})
            except Exception as err:
                log("article %d shares after publish: %s" % (art["id"], str(err)[:120]))
            msg = "Published ✅%s \"%s\"\n%s\nYou can Unpublish anytime in /admin/pixin." % (
                (" (version %d)" % (art["rev"] + 1)) if art["rev"] else "", made["article"]["title"], result["public_url"])
            share_note = "The X thread and Facebook post will be in your next list (or say: share %d to have them now)." % art["id"]
        else:
            msg = "Draft ready ✅%s \"%s\"\nOpen it in the editor (the Publish button is there): %s\nPreview (you only, while logged in): %s\n(Not public yet.)" % (
                (" (version %d)" % (art["rev"] + 1)) if art["rev"] else "", made["article"]["title"], edit_url, preview_url)
            if published.get("mode") == "approval":
                msg += "\nTap Publish to site to make it public, or Keep as draft."
            share_note = "When you publish it, I make an X thread and a Facebook post for the next list (or say: share %d to have them now)." % art["id"]
        if extra_bits:
            msg += "\n" + "\n".join(extra_bits)
        say(msg + "\n" + share_note, markup)
        log("article %d done: draft %s%s" % (art["id"], res.get("slug"), " published" if published.get("published") else ""))
        return True

    def placement_summary(self, images, how):
        """One line for Telegram: where each picture went and why (so a wrong place can be fixed with a 'where' or a better file name)."""
        words = {"where": "by your 'where'", "label": "by its file name", "model": "where it seemed to fit", "fallback": "before the FAQ (no match)"}
        parts = []
        for n, img in enumerate(images, 1):
            parts.append("%d %s: %s" % (n, (img.get("name") or img.get("file") or "")[:30], words.get(how.get(n), "?")))
        return "Pictures: " + "; ".join(parts) + "."

    def video_summary(self, videos, how):
        """One line for Telegram: where each YouTube video went and why."""
        words = {"where": "by your 'where'", "label": "by its caption", "fallback": "before the FAQ (no match)"}
        return "Videos: " + "; ".join("%d %s: %s" % (n, (v.get("caption") or v["id"])[:30], words.get(how.get("v%d" % n), "?")) for n, v in enumerate(videos, 1)) + "."

    def place_pictures(self, art, article):
        """Uploads the owner's pictures to the site through the door and turns the picture markers into img blocks (in place). -> (how many placed, a line for Telegram)."""
        for b in article["blocks"]:
            if b["type"] == "youtube":
                b.pop("n", None)                                                  # a video block is just {"type": "youtube", "id", "caption"}
        want = [b for b in article["blocks"] if b["type"] == "img"]
        if not want:
            return 0, ("%d picture(s) are stored but could not be placed." % len(art["images"])) if art["images"] else ""
        folder = os.path.join(os.environ.get("PIXIN_DATA_DIR", os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")), "article-images", str(art["id"]))
        keep, placed, failed = [], 0, []
        for b in article["blocks"]:
            if b["type"] != "img":
                keep.append(b)
                continue
            img = art["images"][b["n"] - 1]
            try:
                with open(os.path.join(folder, img["file"]), "rb") as fh:
                    data = fh.read()
                url = self.door.upload_image(data, img.get("mime") or "image/png")["url"]
            except Exception as err:
                failed.append("%s (%s)" % (img.get("name") or img["file"], str(err)[:60]))
                continue
            alt = (b.get("caption") or "").strip()
            if len(alt) < 3:
                alt = ("Screenshot %d: %s" % (b["n"], article["title"]))[:160]
            block = {"type": "img", "src": url, "alt": alt[:160]}
            if (b.get("caption") or "").strip():
                block["caption"] = b["caption"].strip()[:200]
            keep.append(block)
            placed += 1
        article["blocks"] = keep
        note = "%d picture%s placed in the draft." % (placed, "" if placed == 1 else "s")
        if failed:
            note += " NOT placed (they stay stored): " + "; ".join(failed[:3]) + "."
        return placed, note

    # ---- sharing a published article: an X thread + a Facebook post ----
    def make_article_shares(self, art, day):
        """The X thread and the Facebook post for a finished article, as list items of `day`. A part that cannot pass the checks becomes a one-line 'dropped' note. -> [new item ids]"""
        result = art["result"]
        url = result["public_url"]
        title = result.get("title", "")
        for slot in ("article_x_%d" % art["id"], "article_fb_%d" % art["id"], "article_share_%d" % art["id"]):
            self.store.exec("DELETE FROM items WHERE slot = ? AND status IN ('pending', 'dropped')", (slot,))                         # a new round replaces what was not decided
        ids = []
        for slot, kind, platform, make, topic in (("article_x_%d" % art["id"], "thread", "X", article_share.make_thread, "article thread " + title),
                                                   ("article_fb_%d" % art["id"], "post", "Facebook", article_share.make_facebook, "article facebook " + title)):
            try:
                draft = make(art, url, log)
            except (writer.Dropped, writer.TooBasic) as err:
                self.drop(day, slot, topic, "%s: %s" % (platform, err))
                continue
            except llm.LLMUnavailable as err:
                self.drop(day, slot, topic, "%s: no model could write it (%s)" % (platform, str(err)[:100]))
                continue
            ids.append(self.store.add_item(day, slot, kind, platform, topic, draft["text"], link=url, writer=draft["writer"], checker=draft["checker"],
                                           flags=list(draft["flags"]), payload={"facts": article_share.facts_for(art, url)[:3500]}))
        return ids

    def wiki_published(self, info):
        """A wiki draft went live: keep the public url, and for one of her articles queue the X/Facebook shares."""
        info = info or {}
        url = info.get("public_url") or ""
        item_id = info.get("item_id")
        if item_id and url:
            self.store.exec("UPDATE items SET link = ? WHERE id = ?", (url, int(item_id)))
        article_id = info.get("article_id")
        if not article_id:
            return
        art = self.store.article(int(article_id))
        if not art or not art.get("result"):
            return
        result = dict(art["result"], public_url=url or art["result"].get("public_url"), published=True)
        if result.get("shared"):
            self.store.set_article(art["id"], "done", result=result)
            return
        day = self.next_list_day()
        ids = self.make_article_shares(dict(art, result=result), day)
        self.store.set_article(art["id"], "done", result=dict(result, shared=True))
        log("article %d is published: %d share item(s) made for the %s list" % (art["id"], len(ids), day))

    def publish_tap(self, draft_id):
        ok, text, info = site_publish.tap_publish(self.door, self.store, draft_id)
        if ok:
            try:
                self.wiki_published(info)
            except Exception as err:
                log("after wiki publish: %s" % str(err)[:120])
        return text

    def check_published_articles(self):
        """Has the owner published one of her articles? (the door lists Pixin's pages with their status) Then its shares go into the next list."""
        todo = []
        for r in self.store.all("SELECT id FROM articles WHERE status = 'done'"):
            a = self.store.article(r["id"])
            if a and a["result"] and a["result"].get("id") and not a["result"].get("shared"):
                todo.append(a)
        if not todo or not self.door:
            return 0
        status = {d.get("id"): d.get("status") for d in (self.door.list_drafts().get("drafts") or [])}
        made = 0
        for a in todo:
            if status.get(a["result"]["id"]) != "published":
                continue
            day = self.next_list_day()
            ids = self.make_article_shares(a, day)
            self.store.set_article(a["id"], "done", result=dict(a["result"], shared=True))
            made += 1
            log("article %d is published: %d share item(s) made for the %s list" % (a["id"], len(ids), day))
            if self.bot:
                try:
                    self.bot.send("Your article is published ✅ \"%s\". The X thread and Facebook post will be in your next list. Want them now? Type: share %d" % (a["result"].get("title", "")[:80], a["id"]))
                except telegram.TelegramError as err:
                    log("could not send: %s" % err)
        return made

    def check_published_throttled(self, every=600):
        now = time.time()
        if now - getattr(self, "_pub_at", 0) < every:
            return
        self._pub_at = now
        try:
            self.check_published_articles()
        except Exception as err:
            log("article publish check: %s %s" % (type(err).__name__, str(err)[:120]))

    def share_now(self, n):
        """Telegram 'share N': the X thread and the Facebook post for article N, right now, numbered so 'yes N' works at once. -> the reply text"""
        art = self.store.article(n)
        if not art:
            return "I do not have article number %d." % n
        if art["status"] != "done" or not art["result"]:
            return "Article %d is not ready yet. Try again in a few minutes." % n
        if self.bot:
            try:
                self.bot.send("Making the X thread and Facebook post for \"%s\" now. This takes about a minute." % art["result"].get("title", "")[:70])
            except telegram.TelegramError:
                pass
        day = self.store.get("list_day") or calendar.day_str(calendar.now_sast(clock()))
        self.store.put("list_day", day)
        ids = self.make_article_shares(art, day)
        self.store.set_article(art["id"], "done", result=dict(art["result"], shared=True))
        numbers = self.store.append_numbers(day, ids)
        self.write_ready()
        published = True
        try:
            published = any(d.get("id") == art["result"]["id"] and d.get("status") == "published" for d in (self.door.list_drafts().get("drafts") or [])) if self.door else True
        except Exception:
            pass
        parts = []
        for iid in ids:
            it = self.store.item(iid)
            it["number"] = numbers[iid]
            parts.append(approvals.render_item(it))
        dropped = [i["text"] for i in self.store.items_for(day) if i["status"] == "dropped" and i["slot"] in ("article_x_%d" % art["id"], "article_fb_%d" % art["id"])]
        if not parts and not dropped:
            return "I could not make anything this time. Type share %d again in a few minutes." % art["id"]
        tail = "Happy with them? Type: yes %s" % " or yes ".join(str(numbers[i]) for i in ids) if ids else ""
        warn = "" if published else "\nThe article is not published yet. Post these only after you publish it."
        return "\n\n".join(parts + dropped) + ("\n\n" + tail if tail else "") + warn

    def process_articles_throttled(self, every=30):
        now = time.time()
        if now - getattr(self, "_art_at", 0) < every:
            return
        self._art_at = now
        try:
            self.process_articles()
        except Exception as err:
            log("article: %s %s" % (type(err).__name__, str(err)[:160]))

    def sync_inbox_throttled(self, every=60):
        now = time.time()
        if now - getattr(self, "_inbox_at", 0) < every:
            return
        self._inbox_at = now
        try:
            self.sync_inbox()
            self._inbox_err = ""
        except Exception as err:
            msg = "%s %s" % (type(err).__name__, str(err)[:120])
            if msg != getattr(self, "_inbox_err", ""):                                 # a failing door is logged once, not every minute
                log("inbox: %s" % msg)
            self._inbox_err = msg

    def step_ama_content(self, day):
        todo = self.store.all("SELECT * FROM transcripts WHERE used = 0 ORDER BY id")
        if not todo:
            return
        try:
            self.make_ama_content(day, todo[0])
        except Exception as err:                                                  # whatever goes wrong: say so on the list instead of stopping silently
            row = self.store.ama(todo[0]["ama_n"])
            log("ama_content: FAILED: %s %s" % (type(err).__name__, str(err)[:160]))
            self.drop(day, "ama_retry_%d" % todo[0]["ama_n"], "AMA recap " + ((row or {}).get("title") or ""), "the recap failed tonight (%s: %s). Transcript kept: retry tomorrow night, or now PIXIN_RUN_ONCE=ama_content:2" % (
                type(err).__name__, str(err)[:60]))
        if len(todo) > 1:
            log("ama_content: %d more transcript(s) wait for the next night (one a night keeps the free model budgets)" % (len(todo) - 1))

    def make_ama_content(self, day, tr):
        """One transcript -> ONE list item: the X thread (hosts + @pixels_online tagged) and, when it passes the checks, the wiki recap draft in its payload.
        Approving it creates the wiki DRAFT (never public) and puts the thread in 'Ready to post'."""
        row = self.store.ama(tr["ama_n"])
        slot = "ama_recap_%d" % row["n"]
        if self.store.one("SELECT id FROM items WHERE slot = ?", (slot,)):
            self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
            return
        title, when = row["title"], ama_mod.when_text(row, False)
        cache = ama_content.PartCache(self.store, tr["id"])
        notes, info = ama_content.gather_notes(tr["text"], title, log, cache=cache)
        log("ama_content: %d confirmed notes from %d part(s) (%d part(s) unreadable, %d unverified number(s) dropped, %d reused from an earlier run)" % (
            len(notes), info["parts"], info["failed"], info["dropped_numbers"], info.get("reused", 0)))
        if info["failed"] * 2 > info["parts"]:
            log("ama_content: too many parts could not be read by a model tonight; the transcript stays for tomorrow night")
            self.drop(day, "ama_retry_%d" % row["n"], "AMA recap " + title, "no model could read %d of %d parts tonight (free models busy or slow). Transcript and parts read are kept: retry tomorrow night, "
                      "or now PIXIN_RUN_ONCE=ama_content:2" % (info["failed"], info["parts"]))
            return
        if len(notes) < 3:
            self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
            self.store.add_item(day, slot, "question", "—", "AMA recap " + title, "I read the transcript of \"%s\" but did not find 3 things the team clearly confirmed, so I wrote nothing. "
                                "(Plans without a date and hopes are left out on purpose.) Tell me what to cover by typing: note N: <what to say>. Or type: ama redo %d to try again tomorrow." % (title, row["n"]))
            return
        hosts = ama_content.hosts_in(self.store, tr["text"])
        notes_flags = []
        for i, (name, h) in enumerate(hosts):
            if not h:
                h = ama_content.find_handle(self.xf, name, self.store, log)
                hosts[i] = (name, h)
                if not h:
                    notes_flags.append("%s is named in the AMA but his/her X handle is not known, so not tagged. Tell me with: handle %s @name" % (name, name.lower()))
        tags = [h for _, h in hosts if h]
        facts = ama_content.facts_text(title, when, hosts, notes, self.store)
        check_facts = ama_content.checker_facts(facts, tr["text"])            # the checks compare with the notes AND the whole transcript (not only the short notes)
        try:
            draft = ama_content.make_thread(facts, tags, log, basic_terms=self.store.too_basic_terms(), check_facts=check_facts)
        except writer.TooBasic as err:
            self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
            self.drop(day, slot, "AMA recap " + title, "the thread: " + str(err))
            return
        except writer.Dropped as err:
            if provider_unavailable(err):
                retries = int(tr.get("retries") or 0) + 1
                self.store.exec("UPDATE transcripts SET retries = ? WHERE id = ?", (retries, tr["id"]))
                if retries >= AMA_PROVIDER_RETRIES:
                    self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
                    why = ("the thread: %s. Tried %d nights; the retry limit is reached, so this transcript will not be tried again automatically. "
                           "Type ama redo %d to try again." % (err, retries, row["n"]))
                    log("ama_content: fact-check helpers unavailable for AMA %d (%d/%d); transcript marked used" % (row["n"], retries, AMA_PROVIDER_RETRIES))
                    self.drop(day, slot, "AMA recap " + title, why)
                    return
                log("ama_content: fact-check helpers unavailable for AMA %d (%d/%d); transcript kept for tomorrow night" % (row["n"], retries, AMA_PROVIDER_RETRIES))
                self.drop(day, "ama_retry_%d" % row["n"], "AMA recap " + title,
                          "no other provider could fact-check the thread tonight (%s). Transcript kept: retry tomorrow night (%d of %d), or now PIXIN_RUN_ONCE=ama_content:2"
                          % (str(err)[:80], retries, AMA_PROVIDER_RETRIES))
                return
            self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
            self.drop(day, slot, "AMA recap " + title, "the thread: " + str(err))
            return
        except llm.LLMUnavailable as err:
            log("ama_content: no model could write the thread (%s); the transcript stays for tomorrow night" % str(err)[:100])
            self.drop(day, "ama_retry_%d" % row["n"], "AMA recap " + title, "no model could write the thread tonight (%s). Notes kept: retry tomorrow night, or now PIXIN_RUN_ONCE=ama_content:2" % str(err)[:50])
            return
        flags = list(draft["flags"]) + notes_flags
        if info["truncated"]:
            flags.append("the transcript was very long: only the first %d characters were read" % info["chars"])
        if info["failed"]:
            flags.append("%d part(s) of the transcript could not be read tonight" % info["failed"])
        payload = {"facts": facts[:3500]}
        kind = "thread"
        try:
            related, outline = self.related_and_outline(notes)
            made = ama_content.make_article("%s (%s)" % (title, when), facts, related, outline, (self.facts.categories() if self.facts else []), log, blocks_from_text, check_facts=check_facts)
            payload["article"] = made["article"]
            kind = "wiki_article"
            flags.append("approving this also saves the wiki recap DRAFT (not public); the thread's link goes to the AMA list page")
        except (writer.Dropped, llm.LLMUnavailable) as err:
            flags.append("the wiki recap was NOT made (%s)" % str(err)[:140])
            log("ama_content: the wiki recap was not made: %s" % str(err)[:200])
        self.store.exec("UPDATE transcripts SET used = 1 WHERE id = ?", (tr["id"],))
        cache.clear()
        self.store.add_item(day, slot, kind, "X", "AMA recap " + title, draft["text"], link=ama_content.NEWS_PAGE_AMAS, writer=draft["writer"], checker=draft["checker"], flags=flags, payload=payload)
        log("ama_content: the %s for \"%s\" is in the list" % ("thread + wiki draft" if kind == "wiki_article" else "thread", title[:60]))

    def ama_wiki_now(self):
        """The wiki recap draft for every AMA recap on the list that only has its X thread (the article step failed that night). Uses the facts stored with the item and checks against the
        notes and the whole transcript, like the first time. The item keeps its number; approving it then saves the wiki DRAFT (never public). -> (made, failed, lines)"""
        lines, made_n, failed = [], 0, 0
        for r in self.store.all("SELECT * FROM items WHERE slot LIKE 'ama_recap_%' AND status = 'pending' AND kind = 'thread' ORDER BY id"):
            it = self.store._decode(r)
            payload = dict(it.get("payload") or {})
            row = self.store.ama(int(it["slot"].rsplit("_", 1)[1]))
            tr = self.store.transcript(row["transcript_id"]) if row and row.get("transcript_id") else None
            if not payload.get("facts") or not tr:
                failed += 1
                lines.append("number %s: the notes or the transcript of the AMA are no longer stored, so the wiki draft cannot be made (type: ama redo %s)" % (it["number"], row["n"] if row else "N"))
                continue
            facts, title, when = payload["facts"], row["title"], ama_mod.when_text(row, False)
            notes = [l[2:] for l in facts.splitlines() if l.startswith("- ")]
            try:
                related, outline = self.related_and_outline(notes)
                made = ama_content.make_article("%s (%s)" % (title, when), facts, related, outline, (self.facts.categories() if self.facts else []), log, blocks_from_text,
                                                check_facts=ama_content.checker_facts(facts, tr["text"]))
            except (writer.Dropped, llm.LLMUnavailable) as err:
                failed += 1
                lines.append("number %s: the wiki draft could not be made again: %s" % (it["number"], str(err)[:140]))
                continue
            payload["article"] = made["article"]
            flags = [f for f in it["flags"] if "the wiki recap was NOT made" not in f] + ["approving this also saves the wiki recap DRAFT (not public); the thread's link goes to the AMA list page"]
            self.store.exec("UPDATE items SET kind = 'wiki_article', payload = ?, flags = ? WHERE id = ?", (json.dumps(payload), json.dumps(flags), it["id"]))
            made_n += 1
            lines.append("number %s: the wiki recap draft is ready (saved as a draft when you approve it)" % it["number"])
        if not lines:
            lines.append("no AMA recap on the list is missing its wiki draft")
        return made_n, failed, lines

    def related_and_outline(self, notes):
        """Internal-link candidates (published wiki pages that match the notes) and the headings of the previous AMA recap, through the wiki door."""
        related, outline = "", ""
        if not self.door:
            return related, outline
        words = []
        for n in notes[:12]:
            words += [w for w in re.findall(r"[A-Z][a-z]{3,}", n)]
        seen, lines = set(), []
        for w in list(dict.fromkeys(words))[:5]:
            try:
                for r in (self.door.search(w, limit=3).get("results") or []):
                    if r["slug"] not in seen and len(lines) < 6:
                        seen.add(r["slug"])
                        lines.append("%s -> /pages/%s" % (r["title"], r["slug"]))
            except Exception:
                break
        related = "; ".join(lines)
        try:
            page = self.door.page(os.environ.get("PIXIN_AMA_STYLE_PAGE", "ama-recap-11-nov-2026"))
            outline = " / ".join(h["text"] for h in (page.get("headings") or [])[:10])
        except Exception:
            pass
        return related, outline

    def ama_set_date(self, n, day, via="Telegram"):
        """The real air date of AMA n (YouTube's date can be the day the stream was SCHEDULED). Changes the date everywhere (the reminders, the WebUI file, the site's list), the AMA's title if it
        names the old date, and makes the recap thread + wiki draft again with the new date: pending / dropped ones are replaced; ones she already approved stay (the old wiki draft is in /admin,
        she deletes it there; the old thread is not to be posted). A recap she rejected is left alone. -> the reply."""
        row = self.store.ama(n)
        if not row:
            return "I do not have AMA number %d. Type ama list to see them." % n
        old_day = ama_mod.sast_day(row)
        old_text, new_text = ama_mod.set_date(self.store, n, day)
        parts = ["AMA %d now has the date %s (it was %s)." % (n, new_text, old_text)]
        new_title = ama_mod.retitle(row["title"], old_day, day)
        if new_title != row["title"]:
            self.store.set_ama(n, title=new_title)
            parts.append("Its title had the old date, so it is now \"%s\"." % new_title)
        slot = "ama_recap_%d" % n
        made = self.store.all("SELECT id, status FROM items WHERE slot = ? AND status IN ('pending', 'dropped', 'answered', 'approved', 'posted')", (slot,))
        if made and self.store.all("SELECT id FROM transcripts WHERE ama_n = ?", (n,)):
            kept = [i for i in made if i["status"] in ("approved", "posted")]
            self.store.exec("DELETE FROM items WHERE slot = ? AND status IN ('pending', 'dropped', 'answered')", (slot,))
            for i in kept:
                self.store.exec("UPDATE items SET slot = ? WHERE id = ?", ("%s_olddate%d" % (slot, i["id"]), i["id"]))
            self.store.exec("UPDATE transcripts SET used = 0 WHERE ama_n = ?", (n,))
            parts.append("I will write the recap thread and the wiki draft again with the new date tonight at 02:30.")
            if kept:
                parts.append("You already approved the old recap, so it stays. It has the old date: delete its wiki draft in the admin page and do not post its thread.")
        elif not self.store.all("SELECT id FROM transcripts WHERE ama_n = ?", (n,)):
            parts.append("There is no transcript yet. The recap will use this date.")
        self.store.put("inbox_sig_amas_waiting", "")                       # the site's list is published again with the new date
        self.write_ama_file()
        log("ama_date: AMA %d %s -> %s (%s)" % (n, old_text, new_text, via))
        return " ".join(parts)

    def data_fixes(self):
        """One-time repairs of the tracker, each done once (a flag in the tracker). AMA 1: the YouTube feed gave 16 Nov, the day the stream was scheduled; it aired on Wed 18 Nov 2026."""
        if self.store.get("fix_ama1_date_v1"):
            return
        self.store.put("fix_ama1_date_v1", "yes")
        row = self.store.ama(1)
        if not row or (row.get("date_source") or "") == "owner" or ama_mod.sast_day(row) != "2026-11-16":
            log("data fix: AMA 1 needs no date correction")
            return
        self.alert("AMA 1 had the wrong date (the day it was scheduled, not the day it aired). I fixed it to 18 Nov 2026. " + self.ama_set_date(1, "2026-11-18", "a one-time correction"))

    def write_ama_file(self):
        try:
            ama_mod.write_waiting_file(self.store)
        except OSError as err:
            log("could not write the AMA waiting file: %s" % err)

    def step_ama_watch(self, day):
        """Night slot: the real weekly check waits until late morning, after the recording is published."""
        log("ama_watch: skipped until %02d:%02d SAST, after the weekly recording is published" % ama_mod.WATCH_AT)
        self.write_ama_file()

    def weekly_ama_cycle(self, day, feed_fn=None, transcribe_fn=None, now=None):
        """Once a week, after WATCH_AT: detect this week's AMA only, fetch its transcript, write the recap, send the list."""
        if not ama_mod.should_run_weekly_watch(self.store, day):
            log("ama_watch: skipped (weekly AMA check is the day after the %s AMA, from %02d:%02d SAST)" % (
                calendar.DAYS[ama_mod.ama_weekday()], ama_mod.WATCH_AT[0], ama_mod.WATCH_AT[1]))
            self.write_ama_file()
            return False
        ama_mod.purge_old(self.store, log)
        now_utc = now or clock().astimezone(datetime.timezone.utc).replace(tzinfo=None)
        new = ama_mod.detect(self.store, feed_fn=feed_fn, xf=self.xf, now=now_utc, log=log, lookback_days=None, week_day=day, latest_only=True)
        log("ama_watch: %d new AMA/live stream(s)%s; waiting for a transcript: %d" % (len(new), (" (" + "; ".join(new)[:140] + ")") if new else "", len(self.store.amas("waiting"))))
        saved = 0
        try:
            saved = ama_mod.auto_transcribe(self.store, self.intake, day, log=log, transcribe_fn=transcribe_fn)
            if saved:
                log("ama_watch: %d AMA transcript(s) fetched automatically" % saved)
        except Exception as err:
            log("ama_watch: automatic transcript failed: %s %s" % (type(err).__name__, str(err)[:120]))
        row = ama_mod.current_week_latest(self.store, day)
        if row:
            log("ama_watch: this week's AMA %d %s | %s | %s" % (row["n"], row.get("vid") or "", ama_mod.youtube_url(row) or row.get("link") or "", ama_mod.when_text(row)))
        else:
            log("ama_watch: no AMA from this week is on the channel yet")
        made_recap = False
        if row and row.get("transcript_id") and not ama_mod.recap_done(self.store, row):
            try:
                before = self.store.one("SELECT id FROM items WHERE slot = ?", ("ama_recap_%d" % row["n"],))
                self.step_ama_content(day)
                made_recap = bool(self.store.one("SELECT id FROM items WHERE slot = ?", ("ama_recap_%d" % row["n"],))) and not before
            except Exception as err:
                log("ama_watch: the recap could not be made now (%s: %s); the transcript is saved" % (type(err).__name__, str(err)[:120]))
        ama_mod.mark_weekly_watch(self.store, day)
        self.write_ama_file()
        if made_recap or saved:
            self.send_list(day)
        return True

    def ama_fetch_command(self):
        """Telegram 'ama fetch': start the same job as run ama_fetch, without blocking the Telegram poll."""
        reply = self.jobs.handle("amafetch")
        return reply or ""

    def fetch_ama(self, day, draft=True, feed_fn=None, transcribe_fn=None, now=None):
        """Detect the latest YouTube AMA, transcribe it, and optionally write the recap. -> the fetch_latest result."""
        result = ama_mod.fetch_latest(self.store, self.intake, day, feed_fn=feed_fn, xf=self.xf, now=now or clock().astimezone(datetime.timezone.utc).replace(tzinfo=None),
                                      log=log, transcribe_fn=transcribe_fn)
        self.write_ama_file()
        row = result.get("row") or {}
        if draft and result.get("ok") and row.get("transcript_id") and not ama_mod.recap_done(self.store, self.store.ama(row["n"])):
            try:
                self.step_ama_content(day)
            except Exception as err:
                log("ama_fetch: the recap could not be made now (%s: %s); the transcript is saved" % (type(err).__name__, str(err)[:120]))
            row = self.store.ama(row["n"])
            result["row"] = row
            if not ama_mod.recap_done(self.store, row) and not result.get("saved"):
                result["ok"] = False
                result["useful"] = False
                result["message"] = (result.get("message") or "") + " The recap was not made."
        if self.bot and result.get("message"):
            try:
                self.bot.send(result["message"])
            except telegram.TelegramError as err:
                log("ama_fetch: could not send the result: %s" % err)
        return result

    def ama_reminders(self, day, force=False):
        n = ama_mod.send_reminders(self.store, self.bot, day, now=clock().astimezone(datetime.timezone.utc).replace(tzinfo=None), force=force)
        if n:
            log("ama_remind: reminded about %d AMA(s) waiting for a transcript" % n)
        self.write_ama_file()
        return n

    def step_x_research(self, day, retry=False):
        """Official-account news and the creators' posts, read from TIMELINES (xflux's search is unreliable; it stays only as a fallback)."""
        if not (self.xf and self.xf.key):
            log("x_research: no XFLUX_API_KEY, skipped")
            return
        creator_feed.clear_old_blocks(self.store, log)                      # once, after the path fix: forget the old 3-day search block, remembered ids and routes
        tweets, problem, official_ok = [], "", False
        try:
            tweets, used, note = creator_feed.read_timeline(self.xf, self.store, creator_feed.OFFICIAL, with_handle_fallback=True)
            official_ok = True
            log("x_research: read the @%s timeline (%d posts, %d xflux calls)%s" % (creator_feed.OFFICIAL, len(tweets), used, (" " + note) if note else ""))
        except Exception as err:
            if isinstance(err, xflux_mod.XfluxError) and err.kind == "rate_limit":
                log("x_research: xflux rate limit (%s). Stopping X reads for tonight; tomorrow continues from the same creator." % str(err)[:160])
                return
            # a failure on xflux's side (HTTP 5xx, not reachable) is retried ONCE later in the night; a 4xx or the cap is not (it would only burn calls)
            temporary = isinstance(err, xflux_mod.XfluxError) and (err.kind == "network" or (err.kind == "http" and (err.status or 0) >= 500))
            problem = str(err)[:200]
            if temporary and not retry:
                self.store.put("x_retry:" + day, "yes")
                log("x_research: xflux's timeline failed on THEIR side (%s). Will try ONCE more at 02:20 SAST (calls today: %d of %d)" % (problem, self.xf.used_today(), xflux_mod.DAILY_CAP))
            else:
                log("x_research: %s%s" % ("RETRY FAILED too, no more tries tonight: " if retry else "", problem))
        if not tweets and not (self.store.get("x_retry:" + day) == "yes" and not retry) and creator_feed.search_allowed(self.store, day) and self.xf.remaining() > creator_feed.RESERVE + 1:
            try:                                                           # the fallback: search, only if it is not known to be broken
                tweets, _, _ = self.xf.search(os.environ.get("PIXIN_NEWS_QUERY", "from:%s" % creator_feed.OFFICIAL))
                creator_feed.search_worked(self.store)
                log("x_research: the timeline gave nothing, the search fallback gave %d posts" % len(tweets))
            except Exception as err:
                creator_feed.search_failed(self.store, day)
                log("x_research: the search fallback failed too (%s); not tried again for %d days" % (str(err)[:100], creator_feed.SEARCH_RETRY_DAYS))
        added = 0
        for t in tweets:
            if self.store.seen("x-news", t["id"]) or len(t["text"]) < 80 or t["text"].startswith("RT @"):
                continue
            self.store.mark_seen("x-news", t["id"])
            self.feed.append({"key": "x:" + t["id"], "title": re.sub(r"https?://\S+", "", t["text"])[:90].strip(), "link": t["url"], "published": "", "text": t["text"],
                              "is_event": sources.is_event({"title": t["text"]}), "is_ama": False})
            added += 1
        log("x_research%s: %d new posts from the official account (xflux calls today: %d of %d)" % (" (retry)" if retry else "", added, self.xf.used_today(), xflux_mod.DAILY_CAP))
        if added:
            self.step_events(day)                                          # an event announced on X (the Pixels Post step ran earlier tonight)
        if not retry:
            creator_feed.refresh(self.store, self.xf, creators_mod.get(self.store), log)
            try:
                dojo_picks.nominate(self.store, self.door, self.bot, day, log)
            except Exception as err:
                log("dojo picks: %s %s" % (type(err).__name__, str(err)[:120]))
            try:
                event_wiki.draft_from_store(self.store, day, log=log)
            except Exception as err:
                log("event wiki: %s %s" % (type(err).__name__, str(err)[:120]))
        if official_ok:
            try:
                owner_repost.scan(self.store, self.xf, self.door, self.bot, log, now=clock())
            except Exception as err:
                log("owner scan: %s %s" % (type(err).__name__, str(err)[:120]))
            try:
                mentions.scan(self.store, self.xf, bot=self.bot, day=day, log=log)
            except Exception as err:
                log("mentions: %s %s" % (type(err).__name__, str(err)[:120]))

    def step_x_research_retry(self, day):
        if self.store.get("x_retry:" + day) == "yes":
            self.store.put("x_retry:" + day, "done")
            self.step_x_research(day, retry=True)

    def step_voice_guide(self, day):
        if os.path.exists(writer.VOICE_FILE) or self.store.get("voice_guide_drafted") == "yes":
            return
        pasted = voice.examples(self.store)
        posts, calls, problem = [], 0, ""
        if self.xf and self.xf.key and self.store.get("voice_xflux_empty") != "yes":
            posts, calls, problem = voice.study(self.xf, log=log)
            if not posts:
                self.store.put("voice_xflux_empty", "yes")                  # do not spend calls on it every night; the voice_guide job clears this
        total = pasted + posts
        if len(posts) < voice.MIN_POSTS and len(pasted) < voice.MIN_EXAMPLES:
            log("voice_guide: %d posts from xflux and %d pasted examples (%s); not enough yet" % (len(posts), len(pasted), problem or "no posts found"))
            if not self.store.get("voice_asked"):
                self.store.put("voice_asked", "yes")
                self.alert("I could not read your X posts, so I cannot learn how you write yet. Please send me at least %d of your own posts, one per message, like this: voice: <your post>" % voice.MIN_EXAMPLES)
            return
        res = voice.draft_guide(total, log)
        flags = [] if len(total) >= 30 else ["based on only %d posts" % len(total)]
        if pasted:
            flags.append("includes %d example posts pasted by the owner" % len(pasted))
        self.store.add_item(day, "voice_guide", "voice_guide", "—", "voice guide", res["text"], writer="%s/%s" % (res["provider"], res["model"]), flags=flags)
        self.store.put("voice_guide_drafted", "yes")
        log("voice_guide: drafted from %d xflux posts + %d pasted examples (%d xflux calls)" % (len(posts), len(pasted), calls))

    def make_post(self, day, slot, spec, kind="post", needs_tag=True):
        audience = spec.get("audience", "advanced")                                  # the "mid to advanced" rule is only for what Pixin picks himself
        linked = rules.link_allowed(slot)                                            # only themed posts that point to a page get a link (X costs more for it); tips and news have none
        draft = writer.make(slot, spec["instruction"], spec["facts"], needs_tag=needs_tag, log=log, audience=audience, tags=tuple(spec.get("tags") or ()),
                            basic_terms=self.store.too_basic_terms() if audience == "advanced" else None, allow_link=linked,
                            allow_thread=rules.thread_allowed(slot))
        payload = {"facts": spec["facts"][:3500]}
        if spec.get("note"):
            payload["note"] = spec["note"]
        topic = spec["topic"]
        item = self.store.add_item(day, slot, kind, "X", topic, draft["text"], link=spec.get("link", "") if linked else "", writer=draft["writer"], checker=draft["checker"],
                                   flags=draft["flags"] + ([spec["note"]] if spec.get("note") else []), payload=payload, idea_id=spec.get("idea_id"))
        return item, draft

    def news_wiki_spec(self, topic):
        source = topic.get("source_title") or topic.get("title") or "Pixels Post"
        title = topic.get("title") or source
        facts = ("From the Pixels Post (official, confirmed). Issue: %s\nTopic: %s\n%s" % (source, title, (topic.get("text") or "")[:1800]))
        return {"ok": True, "topic": "wiki: " + title, "article_topic": title, "facts": facts, "link": "", "audience": "any",
                "news_key": topic.get("key"), "news_item": topic}

    def make_news_wiki(self, day, slot, topic):
        """One focused wiki draft for one Pixels Post topic. -> item id or None."""
        spec = self.news_wiki_spec(topic)
        try:
            article, res, problems = self.build_article(spec)
        except Exception as err:
            log("news wiki '%s' could not be written: %s" % (str(topic.get("title"))[:60], str(err)[:120]))
            return None
        payload = {"facts": spec["facts"][:3500], "article": article, "news_key": topic.get("key")}
        flags = list(problems)
        text = (article.get("title") or spec["article_topic"]) + "\n" + (article.get("summary") or "")
        return self.store.add_item(day, slot, "wiki_article", "wiki", spec["topic"], text, writer="%s/%s" % (res["provider"], res["model"]),
                                   flags=flags, payload=payload)

    def draft_news_topic(self, day, topic, slot_prefix="news"):
        """One topic -> a focused X post and a focused wiki draft. -> list of item ids."""
        ids = []
        source = topic.get("source_title") or topic.get("title")
        spec = {"audience": "any", "topic": topic["title"], "link": facts_mod.NEWS_PAGE, "news_key": topic["key"],
                "instruction": "Write ONE short news post about THIS topic only. Say it is from the Pixels Post. Stay under 280 characters.",
                "facts": "From the Pixels Post (official, confirmed). Issue: %s\nTopic: %s\n%s" % (source, topic["title"], (topic.get("text") or "")[:1800])}
        try:
            iid, _ = self.make_post(day, slot_prefix, spec, kind="news")
            ids.append(iid)
        except writer.Dropped as err:
            self.drop(day, slot_prefix, topic["title"], err)
            if provider_unavailable(err):
                log("news topic '%s': fact-check helpers unavailable; the topic stays for the next run" % str(topic.get("title"))[:60])
                return ids
        except writer.TooBasic as err:
            log("news topic skipped, beginner material (%s)" % str(err)[:100])
        except llm.LLMUnavailable:
            raise
        wiki_id = self.make_news_wiki(day, slot_prefix + "_wiki", topic)
        if wiki_id:
            ids.append(wiki_id)
        self.store.mark_seen("news-used", topic["key"])
        return ids

    def catchup_now(self, rest=""):
        n = catchup_mod.parse_n(rest)
        if self.bot:
            try:
                self.bot.send("Catching up the last %d Pixels Post issues now. This can take a few minutes." % n)
            except telegram.TelegramError:
                pass
        try:
            return catchup_mod.run(self, n)
        except llm.LLMUnavailable:
            self.last_catchup_ids = []
            return "My writing helpers are busy right now, so the catch-up made nothing. Type catchup again in a few minutes."

    def send_catchup_reply(self, reply):
        """Summary header, then one card per new draft with the same Read / Yes / No / Edit buttons as other drafts."""
        if not self.bot:
            return
        self.bot.send(reply)
        for iid in list(self.last_catchup_ids or []):
            it = self.store.item(iid)
            if not it or not it.get("number"):
                continue
            self.bot.send(catchup_mod.card_text(it), reply_markup=telegram.draft_keyboard(it))

    def drop(self, day, slot, topic, reason, idea_id=None, plain=None):
        """The one-line note for a draft that failed the checks twice. Status 'dropped': never numbered, never approvable, and the slot is not redone."""
        log("slot %s: item dropped, reason: %s (%s)" % (slot, str(reason)[:200], str(topic)[:60]))
        item_id = self.store.add_item(day, slot, "dropped", "—", topic, plain or words.dropped_line(topic, reason, retry=str(slot).startswith("ama_retry")), payload={"reason": str(reason)[:300]}, idea_id=idea_id)
        self.store.set_status(item_id, "dropped")

    def build_article(self, spec):
        prompt = ("TASK: ARTICLE\nWrite a wiki article for Pixels Dojo about: %s. Use ONLY the facts below. Reply in exactly this form:\nTITLE: <title>\nSUMMARY: <40 to 160 characters>\n"
                  "TLDR: <one sentence>\n## <heading>\n<short paragraphs>\n- <short list items>\n(at least two ## headings; headings match the questions players ask; no links except pixelsdojo.xyz)\n\nFACTS:\n%s"
                  % (spec["article_topic"], spec["facts"][:3500]))
        res = llm.complete(writer.system_prompt(), prompt, max_tokens=1400, temperature=0.3, log=log)
        title, summary, blocks = blocks_from_text(res["text"])
        cats = self.facts.categories()
        words = [w for w in re.findall(r"[A-Za-z]+", spec["article_topic"]) if len(w) > 3][:4]
        summary = rules.fit_summary(summary, title or spec["article_topic"], blocks)           # always 40 to 160 characters: the door refuses anything else
        article = {"title": title or spec["article_topic"], "summary": summary, "category": cats[0] if cats else "Guides", "difficulty": "Intermediate",
                   "keywords": words, "blocks": blocks}
        problems = []
        if not (40 <= len(summary) <= 160):
            problems.append("the article summary is %d characters (needs 40 to 160)" % len(summary))
        if sum(1 for b in blocks if b["type"] == "h2") < 1:
            problems.append("the article has no ## heading")
        return article, res, problems

    def step_slots(self, day):
        for s in calendar.slots_for(day):
            slot = s["slot"]
            if slot == "community_roundup":
                if self.store.one("SELECT id FROM items WHERE day = ? AND slot IN ('community_x', 'community_fb', 'hints_or_board')", (day,)):
                    continue                                                    # already made (a restart in the middle of the night): the hub is never asked twice
                if self.store.one("SELECT id FROM items WHERE day = ? AND slot = 'community_roundup'", (day,)):
                    made = False                                                # a note already says the hub was not usable tonight: straight to the hints post
                else:
                    made = self.community_roundup(day)
                if made:
                    continue
                slot = "hints_or_board"                                         # the hub could not be read or had too little: the normal hints post runs instead
            if self.store.one("SELECT id FROM items WHERE day = ? AND slot = ?", (day, slot)):
                continue
            try:
                spec = self.facts.for_slot(slot)
                if not spec["ok"]:
                    if facts_mod.repeat_fallback(self.store, spec["ask"], day):
                        log("slot %s: the same fallback question was asked in the last 7 days, not asking again" % slot)
                        continue
                    self.store.add_item(day, slot, "question", "—", spec["topic"], spec["ask"], idea_id=spec.get("idea_id"))
                    continue
                if slot == "creator_spotlight":
                    try:
                        dojo_picks.nominate(self.store, self.door, self.bot, day, log)
                    except Exception as err:
                        log("dojo picks: %s %s" % (type(err).__name__, str(err)[:120]))
                    try:
                        event_wiki.draft_from_store(self.store, day, log=log)
                    except Exception as err:
                        log("event wiki: %s %s" % (type(err).__name__, str(err)[:120]))
                if slot.startswith("wiki_article"):
                    article, res, problems = self.build_article(spec)
                    ck = writer.ai_check(json.dumps(article)[:2500], spec["facts"], res["provider"], audience=spec.get("audience", "advanced"))
                    item_id, draft = self.make_post(day, slot, dict(spec, instruction="Write ONE post sharing the new wiki article '%s'. Say what players will learn. The article address is not known yet, so do not write a link." % article["title"], link=""),
                                                    kind="wiki_article")
                    flags = problems + ([] if ck["ok"] else ["article check: " + p for p in ck["problems"]])
                    payload = {"facts": spec["facts"][:3500], "article": article}
                    self.store.exec("UPDATE items SET payload = ?, flags = ? WHERE id = ?", (json.dumps(payload), json.dumps(draft["flags"] + flags), item_id))
                else:
                    item_id, draft = self.make_post(day, slot, spec)
                if spec.get("news_key"):
                    self.store.mark_seen("news-used", spec["news_key"])
                    if spec.get("news_item"):
                        self.make_news_wiki(day, slot + "_wiki", spec["news_item"])
            except writer.Dropped as err:
                if spec.get("news_key") and not provider_unavailable(err):
                    self.store.mark_seen("news-used", spec["news_key"])
                elif spec.get("news_key"):
                    log("slot %s: fact-check helpers unavailable; news topic stays for the next run" % slot)
                self.drop(day, slot, spec["topic"], err, spec.get("idea_id"))
            except writer.TooBasic as err:
                log("slot %s: skipped, beginner material (%s)" % (slot, str(err)[:120]))
                if spec.get("slug"):
                    self.store.mark_seen("tip-basic", spec["slug"])          # that wiki page is never used for a daily post again
                if spec.get("news_key"):
                    self.store.mark_seen("news-used", spec["news_key"])
                self.store.add_item(day, slot, "question", "—", "too basic: " + spec["topic"],
                                    "I skipped \"%s\" because it is too basic for your readers. If you want it, type: note N: <a more advanced angle>. If not, do nothing and I will pick something else tomorrow." % spec["topic"], idea_id=spec.get("idea_id"))
            except llm.LLMUnavailable as err:
                log("slot %s: no model could write it (%s); a question goes to the owner instead" % (slot, str(err)[:120]))
                self.store.add_item(day, slot, "question", "—", "could not write " + slot, "My writing helpers were all busy or offline tonight, so I could not write one of your posts. Type list again later, or write it yourself.")
            except Exception as err:
                log("slot %s failed: %s %s" % (slot, type(err).__name__, str(err)[:160]))
                raise

    def community_roundup(self, day):
        """The community requests round-up for a round-up Saturday: an X thread and a Facebook post (two list items), with the snapshot for the site page kept in their payload.
        -> True when at least one of them was made; False when the hints post should run instead (a one-line 'dropped' note says why). See community_roundup.py."""
        slot_x, slot_fb = "community_x", "community_fb"
        topic = "community round-up " + day

        def fallback(reason):
            log("community round-up: %s; the hints post runs instead" % reason)
            self.drop(day, "community_roundup", topic, reason, plain="I could not use the community hub this time, so I wrote my normal Saturday post instead. You do not need to do anything.")
            return False
        try:
            data = community_roundup.fetch(self.store, day, log=log)
        except Exception as err:                                                # whatever goes wrong with the hub must never stop the night
            return fallback("the community hub could not be read (%s: %s)" % (type(err).__name__, str(err)[:80]))
        if data.get("error"):
            return fallback(data["error"])
        self.store.put("community_api_last", day)
        sel = community_roundup.select(self.store, data, day, now=clock())
        if len(sel["top_thread"]) < community_roundup.MIN_TOP:
            return fallback("only %d usable requests to feature (need %d; %d of %d were left out by the content rules or already featured)" % (
                len(sel["top_thread"]), community_roundup.MIN_TOP, sel["excluded"], sel["open_total"]))
        facts = community_roundup.facts_text(sel, self.door, day, log, self.store.too_basic_terms())
        payload = {"facts": facts, "snapshot": community_roundup.page_snapshot(sel, day), "next_state": sel["next_state"], "featured": sel["featured_ids"], "as_of": day}
        ids = []
        for slot, kind, platform, make, what in ((slot_x, "thread", "X", community_roundup.make_thread, "thread"), (slot_fb, "post", "Facebook", community_roundup.make_facebook, "facebook post")):
            try:
                draft = make(facts, log)
            except (writer.Dropped, writer.TooBasic) as err:
                self.drop(day, slot, "community %s %s" % (what, day), "%s: %s" % (platform, err))
                continue
            except llm.LLMUnavailable as err:
                self.drop(day, slot, "community %s %s" % (what, day), "%s: no model could write it (%s)" % (platform, str(err)[:100]))
                continue
            flags = list(draft["flags"]) + (["no 'moved' wording: this is the first round-up, there is no earlier snapshot"] if not sel["baseline"] else []) + [n for n in sel["notes"]]
            ids.append(self.store.add_item(day, slot, kind, platform, "community %s %s" % (what, day), draft["text"], link=community_roundup.PAGE_URL, writer=draft["writer"],
                                           checker=draft["checker"], flags=flags, payload=payload))
        return bool(ids)

    def step_extras(self, day):
        n = 0
        for it in self.facts.fresh_news():
            if n >= MAX_NEWS_EXTRAS:
                break
            if it["is_ama"]:
                continue                                   # AMA threads come with P3a-2 (transcripts)
            try:
                self.draft_news_topic(day, it, slot_prefix="news")
                n += 1
            except llm.LLMUnavailable as err:
                log("news extra: no model (%s)" % str(err)[:100])
                break
        self.giveaway(day)

    def giveaway(self, day):
        """The monthly X giveaway: the reminder (a week ahead, or when the date is set later), the announcement post once the prize is known, the winner post once the owner
        has told Pixin the winner. The owner spins the wheel; Pixin never picks. See giveaways.py."""
        today = datetime.date.fromisoformat(day)
        giveaways_mod.sync_meta(self.store)
        g = giveaways_mod.current(self.store, today)
        if g:
            days = (giveaways_mod.day_of(g) - today).days
            if 0 <= days <= giveaways_mod.REMIND_DAYS and not g["reminded"]:
                self.store.set_giveaway(g["n"], reminded=1)
                when = "a week away" if days == 7 else ("today" if days == 0 else "%d days away" % days)
                if g["prize"]:
                    todo = "I have the prize (%s) and I am writing the giveaway post for your yes." % g["prize"][:120]
                else:
                    todo = ("Please send me the prize by typing: giveaway prize: <the prize>. Runner-up prizes work the same way: giveaway runnerups: <the prizes>. Then I will write the giveaway post for your yes.")
                self.store.add_item(day, "giveaway", "giveaway", "X", "giveaway reminder " + g["date"], "The monthly X giveaway is %s (%s). %s" % (when, giveaways_mod.pretty(g["date"]), todo))
            self.giveaway_posts(day, g, today)
            return
        if today.day <= 3 and not self.store.one("SELECT id FROM items WHERE kind = 'question' AND topic = 'giveaway date' AND day >= ?", ((today - datetime.timedelta(days=25)).isoformat(),)):
            self.store.add_item(day, "giveaway", "question", "—", "giveaway date", "When is this month's X giveaway? Type the date like this: giveaway 2026-12-12. I will remind you a week before.")

    def giveaway_posts(self, day, g, today):
        """The night's automatic drafts (each once per giveaway; a rejected or dropped one is only remade on the owner's command)."""
        days = (giveaways_mod.day_of(g) - today).days
        for which, wanted in (("post", bool(g["prize"]) and 0 <= days <= giveaways_mod.REMIND_DAYS),
                              ("winner", bool(g["prize"]) and any(p == 1 for p, _ in giveaways_mod.winners_of(self.store, g)))):
            if wanted and not self.store.one("SELECT id FROM items WHERE slot = ?", ("giveaway_%s_%d" % (which, g["n"]),)):
                try:
                    self.make_giveaway_item(day, g, which)
                except llm.LLMUnavailable as err:
                    log("giveaway %s: no model could write it tonight (%s); tried again tomorrow night" % (which, str(err)[:100]))

    def make_giveaway_item(self, day, g, which):
        """Writes and checks the giveaway post (which = 'post') or the winner post ('winner'). -> the item id, or None when it failed the checks twice (a one-line note is on the list)."""
        slot = "giveaway_%s_%d" % (which, g["n"])
        spec = giveaways_mod.post_spec(g) if which == "post" else giveaways_mod.winner_spec(g, giveaways_mod.winners_of(self.store, g))
        try:
            item, _ = self.make_post(day, slot, spec)
            return item
        except writer.Dropped as err:
            self.drop(day, slot, spec["topic"], err)
            return None

    def giveaway_now(self, which):
        """Telegram 'giveaway post' / 'giveaway winners': the draft right now, numbered so 'yes N' works at once. -> the reply text"""
        day = self.store.get("list_day") or calendar.day_str(calendar.now_sast(clock()))
        today = datetime.date.fromisoformat(calendar.day_str(calendar.now_sast(clock())))
        giveaways_mod.sync_meta(self.store)
        g = giveaways_mod.current(self.store, today)
        if not g:
            return "I do not know the giveaway date yet. Type the date like this: giveaway 2026-12-12"
        if not g["prize"]:
            return "I need the prize first. Type: giveaway prize: <the prize>"
        if which == "winners":
            which = "winner"
            if not any(p == 1 for p, _ in giveaways_mod.winners_of(self.store, g)):
                return "Tell me the winner first. Type: winner @name  (and runner-ups: runnerup @name)"
        slot = "giveaway_%s_%d" % (which, g["n"])
        if self.store.one("SELECT id FROM items WHERE slot = ? AND status IN ('approved', 'posted')", (slot,)):
            return "That post is already approved. It is in your 'Ready to post' file, so I will not make a second one."
        self.store.exec("DELETE FROM items WHERE slot = ? AND status IN ('pending', 'dropped', 'rejected', 'answered')", (slot,))
        if self.bot:
            try:
                self.bot.send("Writing the giveaway %s now. This takes about a minute." % ("post" if which == "post" else "winner post"))
            except telegram.TelegramError:
                pass
        self.store.put("list_day", day)
        try:
            iid = self.make_giveaway_item(day, g, which)
        except llm.LLMUnavailable as err:
            return "My writing helpers are busy right now, so nothing was written. Type the same command again in a few minutes."
        if iid is None:
            return "\n".join(i["text"] for i in self.store.items_for(day) if i["slot"] == slot and i["status"] == "dropped") or "I could not make the post this time. Type the same command again in a few minutes."
        n = self.store.append_numbers(day, [iid])[iid]
        it = self.store.item(iid)
        it["number"] = n
        self.write_ready()
        return approvals.render_item(it) + "\n\nReply: yes %d (approve; it goes to 'Ready to post')." % n

    # ---- "redo N": a NEW topic for the same post ----
    REDO_SLOTS = ("daily", "hints_or_board", "beginner_tip", "companion_promo", "creator_spotlight")

    def redo_item(self, n):
        """Telegram 'redo N': the same slot and day, a NEW topic (not a rewrite of the same one), written and checked like every post; it takes over number N. -> the reply text"""
        today = calendar.day_str(calendar.now_sast(clock()))
        day = self.store.get("list_day") or today
        it = self.store.by_number(day, n)
        if not it:
            return "Number %d is not on today's list." % n
        if it["status"] != "pending":
            return "Number %d is %s, so I leave it. I can only redo a post that is still waiting." % (n, words.STATUS_WORDS.get(it["status"], it["status"]))
        if it["kind"] != "post" or it["slot"] not in self.REDO_SLOTS:
            return "I cannot pick a new topic for number %d. Type edit %d: <what to change> to rewrite it, or no %d to drop it." % (n, n, n)
        if not self.facts or getattr(self.facts, "day", None) != day:
            self.prepare(day)
        if self.bot:
            try:
                self.bot.send("Looking for a new topic for number %d. This takes about a minute." % n)
            except telegram.TelegramError:
                pass
        for _ in range(3):
            spec = self.facts.new_topic_for_slot(it["slot"], it["topic"])
            if not spec.get("ok"):
                return re.sub(r"note N:", "note %d:" % n, spec.get("ask") or "I could not find another topic.")
            try:
                iid, _d = self.make_post(day, it["slot"], spec)
            except writer.Dropped as err:
                log("redo %d: topic '%s' dropped (%s)" % (n, str(spec.get("topic"))[:60], str(err)[:100]))
                self.facts.skip_topics.add(str(spec.get("topic") or "").lower())
                continue
            except writer.TooBasic as err:
                log("redo %d: topic '%s' skipped, beginner material (%s)" % (n, str(spec.get("topic"))[:60], str(err)[:100]))
                if spec.get("slug"):
                    self.store.mark_seen("tip-basic", spec["slug"])
                self.facts.skip_topics.add(str(spec.get("topic") or "").lower())
                continue
            except llm.LLMUnavailable:
                return "My writing helpers are busy right now, so nothing changed. Number %d is still the old post. Type redo %d again in a few minutes." % (n, n)
            if spec.get("news_key"):
                self.store.mark_seen("news-used", spec["news_key"])
            self.store.replace_number(it["id"], iid)
            self.write_ready()
            new = self.store.item(iid)
            return "Here is a new post for number %d (a different topic):\n%s\n\nReply: yes %d to approve it, redo %d for another topic." % (n, approvals.render_item(new), n, n)
        return "I tried three new topics and none passed my checks. Number %d is still the old post. Type edit %d: <what to change>, or no %d." % (n, n, n)

    # ---- the chat's tool "draft X post": the request comes from the WebUI chat (chat_requests.py), the answer goes back to it and to Telegram ----
    def chat_requests_throttled(self, every=4):
        now = time.time()
        if now - getattr(self, "_chatreq_at", 0) < every:
            return
        self._chatreq_at = now
        try:
            import chat_requests
            data = status_mod.data_dir()
            for req in chat_requests.pending(data)[:1]:
                try:
                    res = self.draft_chat_post(req)
                except Exception as err:
                    log("chat post request failed: %s %s" % (type(err).__name__, str(err)[:120]))
                    res = {"ok": False, "why": "something went wrong on my side; try again in a few minutes"}
                chat_requests.finish(data, req["id"], res)
        except Exception as err:
            log("chat requests: %s %s" % (type(err).__name__, str(err)[:120]))

    def draft_chat_post(self, req):
        """One X post asked for in the chat: topic (facts from the wiki and the game data) or the owner's own text; writer + checker like every post; it is added to the approval list. -> {"ok", "number", "text"} or {"ok": False, "why"}"""
        day = self.store.get("list_day") or calendar.day_str(calendar.now_sast(clock()))
        topic, text = (req.get("topic") or "").strip(), (req.get("text") or "").strip()
        if text:
            facts = text + (("\n\nTopic: " + topic) if topic else "")
            instruction = "Turn the owner's own text into ONE X post in her voice. Keep every fact and number exactly as written; add nothing."
            label = topic or text[:40]
        else:
            facts_list = []
            try:
                r = self.door.lookup(topic) if self.door else {}
                if r.get("found"):
                    facts_list.append("Game data (%s): %s" % ("; ".join("%s: %s" % (s.get("type"), s.get("title")) for s in (r.get("sources") or [])[:3]), r.get("answer", "")))
                for p in ((self.door.search(topic, limit=2).get("results") if self.door else []) or [])[:2]:
                    facts_list.append("Wiki page '%s': %s" % (p.get("title"), (self.door.page(p["slug"]).get("text") or "")[:1200]))
            except Exception as err:
                log("chat post: facts lookup failed: %s" % str(err)[:100])
            facts = "\n\n".join(facts_list)
            if len(facts) < 120:
                return {"ok": False, "why": "I do not have enough facts about \"%s\" in the wiki or the game data. Give me her own text or the facts, and I will write the post from that." % topic[:80]}
            instruction = "Write ONE X post about: %s. Use only the facts." % topic
            label = topic
        spec = {"topic": "chat post: " + label[:80], "facts": facts, "instruction": instruction, "audience": "any", "link": ""}
        try:
            iid, _d = self.make_post(day, "chat_post", spec)
        except writer.Dropped as err:
            log("chat post: dropped (%s)" % str(err)[:120])
            return {"ok": False, "why": "the post did not pass my checks twice, so I made none. Try other words or give her own text."}
        except llm.LLMUnavailable:
            return {"ok": False, "why": "my writing helpers are busy right now; try again in a few minutes"}
        number = self.store.append_numbers(day, [iid])[iid]
        item = self.store.item(iid)
        item["number"] = number
        self.write_ready()
        if self.bot:
            try:
                self.bot.send("From the chat: here is a new X post, number %d.\n%s\n\nReply: yes %d to approve it." % (number, approvals.render_item(item), number))
            except telegram.TelegramError:
                pass
        return {"ok": True, "number": number, "text": item["text"]}

    def step_suggestions(self, day):
        """At most 3 suggested edits to existing pages (summaries first, then thin pages). Each is one plain line to the owner with the morning list; nothing changes until she approves on the site."""
        if not self.door:
            return
        from . import suggest
        lines = suggest.run(self.door, self.store, log, day)
        if lines:
            self.store.put("suggest_lines_" + day, json.dumps(lines))

    def xpost_throttled(self, every=60):
        """Auto-posting to X (only when X_POSTING is on and the X posting variables are set; see xpost.py). Never raises."""
        now = time.time()
        if now - getattr(self, "_xpost_at", 0) < every:
            return
        self._xpost_at = now
        try:
            from . import xpost
            if xpost.tick(self.store, self._say, log):
                self.write_ready()
        except Exception as err:
            log("x post: %s %s" % (type(err).__name__, str(err)[:120]))

    def step_queue_files(self, day):
        write_queue_file(self.store, day)
        self.write_ready()

    def write_ready(self):
        try:
            ready.write(self.store, self.approvals.ready_path)
        except OSError as err:
            log("could not write the Ready to post file: %s" % err)

    # ---- the whole night, resumable ----
    def run_steps(self, day, only_due=True, now=None):
        self.prepare(day)
        for name, h, m in active_steps():
            if self.store.step_done(day, name):
                continue
            if only_due and now is not None and (now.hour, now.minute) < (h, m):
                continue
            self.running_step = name
            try:
                getattr(self, "step_" + name)(day)
                self.store.step(day, name, "done")
            except Exception as err:
                log("step %s failed: %s %s" % (name, type(err).__name__, str(err)[:160]))
                self.store.step(day, name, "failed", "%s %s" % (type(err).__name__, str(err)))
                if only_due:
                    continue
            finally:
                self.running_step = ""

    def send_list(self, day, late=False):
        text = approvals.render_list(self.store, day, "(sent late: I was restarted)" if late else "")
        try:
            from . import behaviour
            notes = behaviour.warning_lines()
        except Exception:
            notes = []
        if notes:
            text += "\n\n" + "\n".join(notes)
        self.store.put("list_day", day)
        write_queue_file(self.store, day)
        self.write_ready()
        if self.bot:
            try:
                pending = [it for it in self.store.number_items(day) if it.get("status", "pending") == "pending"]
                n = self.bot.send(text, reply_markup=telegram.item_keyboard(pending))
                log("the approval list for %s was sent to Telegram (%d message(s))" % (day, n))
            except telegram.TelegramError as err:
                log("could not send the list: %s" % err)
                return False
        else:
            log("Telegram is not set up (PIXIN_TELEGRAM_BOT_TOKEN / PIXIN_TELEGRAM_CHAT_ID): the list is in the queue files only")
        self.store.step(day, "list_sent", "done")
        try:
            for line in json.loads(self.store.get("suggest_lines_" + day, "[]") or "[]"):
                self.bot.send(line) if self.bot else None
            self.store.put("suggest_lines_" + day, "[]")
        except (ValueError, telegram.TelegramError) as err:
            log("could not send the suggestion lines: %s" % str(err)[:100])
        return True

    def tick(self):
        """One look at the clock: run what is due, send the list at 04:30. Safe to call every few seconds."""
        now = calendar.now_sast(clock())
        day = calendar.day_str(now)
        hm = (now.hour, now.minute)
        status_mod.heartbeat()                                                    # a sign of life every tick: the doctor says "not running" when it stops
        if self.jobs.busy():
            pass                                                          # a job started from Telegram is running: the clock waits (the steps are picked up at the next look)
        elif hm >= (1, 0) and hm < active_list_at():
            self.run_steps(day, True, now)
        elif hm >= active_list_at() and not self.store.step_done(day, "list_sent"):
            self.run_steps(day, False, now)                    # anything missed (a restart): catch up first
            list_at = active_list_at()
            self.send_list(day, late=hm > (list_at[0], list_at[1] + 10))
        if not self.jobs.busy() and hm >= ama_mod.WATCH_AT and not self.store.step_done(day, "ama_week"):
            try:
                if ama_mod.should_run_weekly_watch(self.store, day):
                    self.weekly_ama_cycle(day)
                self.store.step(day, "ama_week", "done")
            except Exception as err:
                log("ama_week failed: %s %s" % (type(err).__name__, str(err)[:120]))
                self.store.step(day, "ama_week", "failed", "%s %s" % (type(err).__name__, str(err)))
        if hm >= ama_mod.REMIND_AT and not self.store.step_done(day, "ama_remind"):
            try:
                self.ama_reminders(day)
                self.store.step(day, "ama_remind", "done")
            except Exception as err:
                log("ama_remind failed: %s %s" % (type(err).__name__, str(err)[:120]))
        try:
            self.data_fixes()
        except Exception as err:
            log("data fix: %s %s" % (type(err).__name__, str(err)[:120]))
        self.events_tick()
        self.xpost_throttled()
        self.owner_scan_throttled()
        self.mention_scan_throttled()
        self.chat_requests_throttled()
        self.sync_inbox_throttled()
        self.process_articles_throttled()
        self.check_published_throttled()
        if self.bot:
            for reply in self.intake.flush_quiet():
                try:
                    self.bot.send(reply)
                except telegram.TelegramError as err:
                    log("could not send: %s" % err)

    def owner_scan_throttled(self, every=4 * 3600):
        """Daytime look at the owner's timeline so a tag is not left until the next night. One xflux call, at most every few hours."""
        now = time.time()
        if now - getattr(self, "_owner_scan_at", 0) < every:
            return
        last = self.store.get("owner_scan_at")
        if last:
            try:
                if now - float(last) < every:
                    self._owner_scan_at = now
                    return
            except ValueError:
                pass
        self._owner_scan_at = now
        if not (self.xf and self.xf.key) or self.xf.remaining() <= creator_feed.RESERVE:
            return
        self.store.put("owner_scan_at", str(now))
        try:
            owner_repost.scan(self.store, self.xf, self.door, self.bot, log, now=clock())
        except Exception as err:
            log("owner scan: %s %s" % (type(err).__name__, str(err)[:120]))

    def mention_scan_throttled(self, every=20 * 60):
        """Daytime look at @pixelsdojo mentions so a reply draft is not left until the next night. One xflux search, at most every 20 minutes."""
        now = time.time()
        if now - getattr(self, "_mention_scan_at", 0) < every:
            return
        last = self.store.get("mention_scan_at")
        if last:
            try:
                if now - float(last) < every:
                    self._mention_scan_at = now
                    return
            except ValueError:
                pass
        self._mention_scan_at = now
        if not (self.xf and self.xf.key) or self.xf.remaining() <= creator_feed.RESERVE:
            return
        self.store.put("mention_scan_at", str(now))
        try:
            mentions.scan(self.store, self.xf, bot=self.bot, day=calendar.day_str(calendar.now_sast(clock())), log=log)
        except Exception as err:
            log("mentions: %s %s" % (type(err).__name__, str(err)[:120]))

    def button(self, data):
        """An inline Show / Approve / Skip / Answer / Publish / Repost / Dojo Picks button. Old Yes / No / Edit buttons still work."""
        raw = str(data or "")
        m2 = re.fullmatch(r"(rt|rk):(\d{1,20})", raw)
        if m2:
            kind, tid = m2.group(1), m2.group(2)
            if kind == "rt":
                return owner_repost.tap_repost(self.store, tid, log=log)
            return owner_repost.tap_skip(self.store, tid)
        m3 = re.fullmatch(r"(pf|ps):(\d{1,10})", raw)
        if m3:
            kind, n = m3.group(1), int(m3.group(2))
            if kind == "pf":
                return dojo_picks.tap_feature(self.store, n, self.door)
            return dojo_picks.tap_skip(self.store, n)
        mconfirm = re.fullmatch(r"(cy|cn):(\d{1,10})", raw)
        if mconfirm:
            return self.approvals.confirm_nl(mconfirm.group(1) == "cy")
        m = re.fullmatch(r"([ynesakpd]):(\d{1,10})", raw)
        if not m:
            return "I did not understand that button. Type help to see the commands."
        kind, n = m.group(1), int(m.group(2))
        if kind == "e":
            return "What should I change in number %d? Reply like this: edit %d: shorter" % (n, n)
        if kind == "s":
            return self.approvals.handle("show %d" % n)
        if kind == "a":
            return self.approvals.handle("yes %d" % n)
        if kind == "k":
            now = calendar.now_sast(clock())
            return events_mod.handle(self.store, "event skip %d" % n, now.date(), now) or "I could not skip that event."
        if kind == "p":
            return self.publish_tap(n)
        if kind == "d":
            return site_publish.tap_keep(self.store, n)
        return self.approvals.handle("yes %d" % n if kind == "y" else "no %d" % n)

    def poll_once(self, timeout=25):
        """One round of Telegram: read the owner's replies, answer them."""
        if not self.bot:
            return 0
        offset = int(self.store.get("tg_offset", "0") or 0) or None
        handled = 0
        for msg in self.bot.messages(offset, timeout):
            self.store.put("tg_offset", msg["update_id"] + 1)
            self.approvals.reply_markup = None
            if msg.get("callback_id"):
                try:
                    self.bot.answer_callback(msg["callback_id"], "" if msg["chat"] else "Only the owner can use these buttons.")
                except telegram.TelegramError as err:
                    log("could not answer the button: %s" % err)
                if msg["chat"] is None:
                    continue
                reply = self.button(msg.get("callback_data") or "")
                try:
                    self.bot.send(reply, reply_markup=self.approvals.reply_markup)
                except telegram.TelegramError as err:
                    log("could not send the button reply: %s" % err)
                handled += 1
                continue
            if msg["chat"] is None or not (msg["text"] or msg["document"] or msg["photos"]):
                continue
            reply = self.intake.handle(msg)
            markup = None
            parsed = telegram.parse_reply(msg.get("text") or "")
            if reply is None:
                if not msg["text"]:
                    continue
                reply = self.approvals.handle(msg["text"], reply_to=msg.get("reply_to") or "")
                markup = self.approvals.reply_markup
            if parsed and parsed[0] == "catchup":
                self.send_catchup_reply(reply)
            else:
                self.bot.send(reply, reply_markup=markup)
            handled += 1
        return handled


def write_queue_file(store, day):
    """The backup view: the day's list as a Markdown file in the WebUI's workspace."""
    try:
        os.makedirs(WORKSPACE, exist_ok=True)
        items = store.items_for(day)
        lines = ["# Pixin queue for %s" % calendar.pretty(day), ""]
        for it in items:
            lines += ["## %s. %s · %s  [%s]" % (it["number"] or "-", approvals.label(it), it["platform"], it["status"]), "", it["text"], ""]
            if it["link"]:
                lines += ["Link: " + it["link"], ""]
            if it["flags"]:
                lines += ["WARNING: " + "; ".join(it["flags"]), ""]
            if it["writer"]:
                lines += ["_written by %s, checked by %s_" % (it["writer"], it["checker"] or "nobody"), ""]
        path = os.path.join(WORKSPACE, day + ".md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path
    except OSError as err:
        log("could not write the queue file: %s" % err)
        return None


def make_engine(day=None):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import door_client
    st = store_mod.Store()
    door = door_client.DoorClient() if (os.environ.get("PIXIN_WIKI_TOKEN") or "").strip() else None
    xf = xflux_mod.Xflux(st, day=day or calendar.day_str(calendar.now_sast(clock())))
    bot = telegram.Bot() if telegram.configured() else None
    return Engine(st, door, xf, bot)


def serve():
    """The service loop (s6 service pixin-night): the clock every 20 seconds, Telegram in its own thread. Never exits on an error."""
    if (os.environ.get("PIXIN_NIGHT", "on").strip().lower() in ("off", "0", "no")):
        log("switched off (PIXIN_NIGHT=off)")
        while True:
            time.sleep(3600)
    try:
        from . import behaviour
        behaviour.seed_from_code()
    except Exception as err:
        log("behaviour files were not seeded: %s %s" % (type(err).__name__, str(err)[:120]))
    eng = make_engine()
    if eng.bot:
        try:
            eng.bot.register_commands()
            log("Telegram commands registered")
        except telegram.TelegramError as err:
            log("could not register Telegram commands: %s" % err)
    log("started. Night steps 01:00-03:30 SAST, the list at 04:30 SAST. Telegram: %s. xflux: %s" % ("on" if eng.bot else "off", "on" if eng.xf.key else "off (no XFLUX_API_KEY)"))

    def poll_loop():
        wait = 5
        while True:
            try:
                t0 = time.time()
                if eng.poll_once() == 0 and time.time() - t0 < 2:
                    time.sleep(2)                          # a real long poll lasts ~25 s; this only stops a fast answer from becoming a busy loop
                wait = 5
            except Exception as err:
                log("Telegram poll: %s %s" % (type(err).__name__, str(err)[:120]))
                time.sleep(wait)
                wait = min(wait * 2, 120)
    if not eng.bot:
        log("idle: PIXIN_TELEGRAM_BOT_TOKEN / PIXIN_TELEGRAM_CHAT_ID are not set, so there is nobody to send the list to (no model calls are made). Set both to switch the night engine on.")
        while True:
            time.sleep(3600)
    threading.Thread(target=poll_loop, daemon=True).start()
    while True:
        try:
            eng.tick()
        except Exception as err:
            log("tick: %s %s" % (type(err).__name__, str(err)[:160]))
        time.sleep(20)
