"""The numbered approval list and the owner's replies ("yes 1 3", "no 2", "edit 2: shorter"). Pure logic: the Telegram bot and the tests both call handle().
An approved item is recorded in the tracker and its final text is sent back for the owner to post (or, for a wiki
article, a wiki DRAFT is created through the wiki door). Publishing that draft happens only after a Telegram Publish tap
or when Auto-publish is on in /admin/pixin."""
import datetime
import json
import os
import re
import threading

from . import calendar, community_roundup, giveaways, lessons, llm, mentions, natural, ready, rules, runjobs, site_publish, telegram, words, writer

KIND = words.KIND_WORDS

# The command menu is long, so it is shown ONLY when she types "help" (all groups) or "help daily" / "help amas" / ... (one group). Everything else ends with one line:
# "Type help for all commands."
HELP_LINE = "Type help for all commands."
GROUPS = [
    ("daily", "Daily list", [
        "yes 1 3  (approve those)    yes all",
        "no 2  (reject it)",
        "show 2  or read 2  (read it in full)    list  (the list again)",
        "edit 2: shorter  (I rewrite it and send it back)",
        "redo 2  (a NEW topic for that post, not a rewrite)",
        "note 4: <your answer>  (when I ask you a question)",
        "basic 2  (too basic: reject it and never use that topic again)    basic: clayum  (never post about a topic)",
        "posted 14  (you posted it)    posted all",
        "voice: <your post>  (an example of your writing; one per message)",
        "status  (is everything OK?)    show dropped  (why I skipped something)",
        "run  (start a job now: see help jobs)"]),
    ("jobs", "Jobs (start something now, no Railway needed)", [
        "run  (the jobs, in plain words)",
        "run night  (all of tonight's work now, then your list)",
        "run ama  (the AMA recap from the transcript you sent)",
        "run ama_fetch  (fetch the latest AMA transcript and draft the recap)",
        "run news  (read the Pixels Post)",
        "catchup  (draft the last few Pixels Post issues again, skipping anything already posted)    catchup 5",
        "run roundup  (a trial of the Saturday community round-up; saves nothing)",
        "Only one job runs at a time. I say Started, then Done."]),
    ("amas", "AMAs", [
        "ama list  (all AMAs I know about)",
        "ama fetch  (get the latest AMA transcript now)",
        "transcript: <text>  then  transcript done  (or send the file)",
        "ama date 1 2026-11-18  (the day it really aired)",
        "ama done 1 2  (already covered)    ama skip 3  (not needed)",
        "ama redo 1  (make the thread and wiki draft again)",
        "handle luke @name  (an AMA host's X handle)    handles  (see them)"]),
    ("events", "Events", [
        "event list  (what is coming up)",
        "event time 3 17:00  (start time, South African time)    event time 3 2026-11-21 17:00",
        "event skip 3  (not needed)"]),
    ("giveaways", "Giveaways", [
        "giveaway 2026-12-12  (the date)    giveaway ends 2026-12-19",
        "giveaway prize: <prize>    giveaway runnerups: <prizes>",
        "giveaway  (how it stands)    giveaway post  (draft the post now)",
        "winner @name    runnerup @name    winner remove @name",
        "giveaway winners  (draft the winner post now)"]),
    ("articles", "Articles", [
        "share 5  (make the X thread and Facebook post for your article 5 now)    share 5 redo",
        "article redo 5  (make the draft again)    article redo 5 full"]),
]


def active_groups():
    """The help text: the behaviour file when it is valid, otherwise the repo text. A bad group keeps its built-in lines."""
    try:
        from . import behaviour
        got = behaviour.help_groups(GROUPS)
    except Exception:
        got = None
    return got or GROUPS


def help_text(which=""):
    """'help' -> every group; 'help daily' (or amas, events, giveaways, articles) -> one group."""
    which = (which or "").strip().lower()
    groups = active_groups()
    chosen = [g for g in groups if which and (g[0] == which or g[1].lower() == which)]
    if which and not chosen:
        return "I do not know that group. Type help, or help daily, help amas, help events, help giveaways or help articles."
    out = []
    for key, title, lines in (chosen or groups):
        out.append("%s (help %s)" % (title, key))
        out += ["  " + l for l in lines]
        out.append("")
    out.append("You can also just type normally, for example: show me the wiki one, or approve both.")
    out.append("Approved posts wait in your 'Ready to post' file in the WebUI.")
    return "\n".join(out)


HELP = help_text()


def label(item):
    """What an item is, in everyday words: 'X post', 'Facebook post', 'X thread', 'Question for you' ..."""
    if item["kind"] == "post":
        return "%s post" % item["platform"] if item["platform"] in ("X", "Facebook") else "Post"
    if item["kind"] == "thread":
        return "%s thread" % item["platform"] if item["platform"] in ("X", "Facebook") else "Thread"
    return KIND.get(item["kind"], item["kind"].title())


def article_plain(article):
    """The wiki draft as plain text: title, summary, then every block. No length cap: Telegram splits a long reply."""
    if not isinstance(article, dict):
        return ""
    out = []
    title = (article.get("title") or "").strip()
    summary = (article.get("summary") or "").strip()
    if title:
        out.append(title)
    if summary:
        out.append(summary)
    for b in article.get("blocks") or []:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind in ("h2", "h3"):
            text = str(b.get("text") or "").strip()
            if text:
                out.append(text)
        elif kind in ("ul", "ol"):
            out += ["- " + str(i) for i in (b.get("items") or []) if str(i).strip()]
        elif kind in ("img", "youtube"):
            cap = str(b.get("caption") or b.get("text") or "").strip()
            if cap:
                out.append(cap)
        elif b.get("text"):
            out.append(str(b["text"]).strip())
    return "\n".join(x for x in out if x)


def _article_of(it):
    payload = it.get("payload") if isinstance(it, dict) else None
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return None
    art = payload.get("article")
    return art if isinstance(art, dict) else None


def render_item(it, full=False):
    """'show N': the whole draft, then the technical details (who wrote it, who checked it, what was flagged).
    A wiki_article stores the article body in payload.article; the text field is often only the title and summary
    (event / news wikis) or the share post (daily wiki slots). Read always shows the full article."""
    head = "%d. %s" % (it["number"], label(it))
    article = _article_of(it)
    article_text = article_plain(article) if article else ""
    text = it.get("text") or ""
    lines = [head]
    if article_text and (full or it.get("kind") == "wiki_article"):
        lines.append(article_text)
        title_summary = ""
        if article:
            title_summary = ((article.get("title") or "") + "\n" + (article.get("summary") or "")).strip()
        share = text.strip()
        if share and share != title_summary and share not in article_text:
            body = share if full or len(share) < 900 else share[:880] + "…"
            lines.append("Share post:")
            lines.append(body)
    else:
        body = text if full or len(text) < 900 else text[:880] + "…"
        lines.append(body)
    if it["link"] and it["link"] not in text and it["link"] not in article_text:
        lines.append(it["link"])
    doubts, notes = words.plain_flags(it["flags"], it.get("number"))
    for d in doubts:
        lines.append("⚠ " + d)
    for n in notes:
        lines.append("Note: " + n)
    if it["writer"]:
        lines.append("Details: written by %s%s" % (it["writer"], (", checked by %s" % it["checker"]) if it["checker"] else ", NOT checked by a second model"))
    if it["flags"]:
        lines.append("Details: " + "; ".join(it["flags"]))
    return "\n".join(lines)


def render_line(it):
    """One plain line for the daily list: number, what it is, the first words. An item with a doubt gets its OWN line under it: the doubt in plain words and how to read it."""
    line = "%d. %s - %s" % (it["number"], label(it), words.preview(it["text"], 80 if it["kind"] == "question" else 60))
    doubts, _notes = words.plain_flags(it["flags"], it["number"])
    if doubts:
        line += "\n   ⚠ %s%s Type show %d to read it." % (doubts[0], "" if len(doubts) == 1 else " (and %d more)" % (len(doubts) - 1), it["number"])
    return line


def render_list(store, day, header_extra=""):
    """The daily list: greeting with weekday and date, at most 6 lines before the items, one numbered plain line per item, and the one closing line. No command menu."""
    items = store.number_items(day)
    dropped = [it for it in store.items_for(day) if it["status"] == "dropped"]
    head = [words.greeting(day)]
    if header_extra:
        head.append(header_extra)
    if not items:
        head.append("Nothing needs your yes today. ✅")
    else:
        head.append("I have %s for you." % words.plural(len(items), "thing"))
        head.append("Type show %d to read one in full, or yes %d to approve it." % (items[0]["number"], items[0]["number"]))
    parts = head + [""]
    for it in items:
        parts.append(render_line(it))
    if dropped:
        parts += ["", "I skipped %s that did not come out right (type show dropped to see why). You do not need to do anything." % words.plural(len(dropped), "idea")]
    parts += ["", HELP_LINE]
    return "\n".join(parts)


class Approvals:
    def __init__(self, store, door=None, day_fn=None, log=None, facts_for=None, ready_path=None):
        self.store, self.door, self.log = store, door, log or (lambda m: None)
        self.ready_path = ready_path
        self.day_fn = day_fn or (lambda: calendar.day_str(calendar.now_sast()))
        self.facts_for = facts_for                  # item -> the facts text used when it was written (for edits), optional
        self.on_giveaway = None                     # 'post' / 'winners': draft the giveaway post now (set by the engine)
        self.on_run = None                          # 'run <job>': start a job now (set by the engine)
        self.on_redo = None                         # 'redo N': a new topic for the same post (set by the engine)
        self.on_catchup = None                      # 'catchup [N]': recent Pixels Post issues (set by the engine)
        self.on_published = None                    # wiki draft went live (set by the engine)
        self.reply_markup = None                    # Telegram buttons for the last reply, if any

    def list_day(self):
        return self.store.get("list_day") or self.day_fn()

    def _show_dropped(self):
        """The technical reasons behind the skipped ideas of today (the plain list only says that something was skipped)."""
        rows = [it for it in self.store.items_for(self.list_day()) if it["status"] == "dropped"]
        if not rows:
            return "Nothing was skipped today."
        out = ["Skipped today (the technical reason after each one):"]
        for it in rows:
            raw = (it.get("payload") or {}).get("reason") or it["text"]
            out.append("- %s: %s" % (words.preview(it["topic"], 60), str(raw)[:240]))
        return "\n".join(out)

    def _pick(self, numbers):
        day = self.list_day()
        if numbers == "all":
            return [it for it in self.store.items_for(day, "pending") if it["number"]]
        out = []
        for n in numbers:
            it = self.store.by_number(day, n)
            out.append(self.store._decode(it) if it and "flags" in it and isinstance(it["flags"], str) else it)
        return out

    def handle(self, text, reply_to=""):
        """-> reply text (one string, possibly long: the bot splits it)."""
        self.reply_markup = None
        cmd = telegram.parse_reply(text)
        if cmd[0] == "help":
            self.store.put("nl_pending", "")
            return help_text(cmd[1] if len(cmd) > 1 else "")
        if cmd[0] == "unknown":
            pending = self._pending_confirm(text)
            if pending is not None:
                return pending
            answered = self._natural_answer(text, reply_to)
            if answered is not None:
                return answered
            return self._natural_command(text)
        self.store.put("nl_pending", "")
        if cmd[0] == "run":
            rest = (cmd[1] or "").strip()
            if rest and not runjobs.lookup(rest):
                pending = self._pending_confirm(text)
                if pending is not None:
                    return pending
                answered = self._natural_answer(text, reply_to)
                if answered is not None:
                    return answered
                return self._natural_command(text)
            return self.on_run(cmd[1]) if self.on_run else "I cannot start jobs right now."
        if cmd[0] == "catchup":
            return self.on_catchup(cmd[1] if len(cmd) > 1 else "") if self.on_catchup else "I cannot catch up the Pixels Post right now."
        if cmd[0] == "redo":
            return self.on_redo(cmd[1]) if self.on_redo else "I cannot make a new post right now."
        if cmd[0] == "showdropped":
            return self._show_dropped()
        if cmd[0] == "list":
            day = self.list_day()
            pending = [it for it in self.store.number_items(day) if it.get("status", "pending") == "pending"]
            self.reply_markup = telegram.item_keyboard(pending)
            return render_list(self.store, day)
        if cmd[0] == "status":
            day = self.list_day()
            items = self.store.items_for(day)
            c = {}
            for it in items:
                c[it["status"]] = c.get(it["status"], 0) + 1
            first = "Your list for %s: %s." % (words.weekday_date(day), ", ".join("%d %s" % (n, words.STATUS_WORDS.get(s, s).replace("already ", "").replace("still ", "")) for s, n in sorted(c.items())) or "empty")
            try:                                                                  # the doctor: what is wrong and what to do (read-only)
                import status as status_mod
                doc = status_mod.section("doctor", door=self.door, tracker_path=self.store.path)
                return first + "\n\n" + "\n".join(l for l in doc.split("\n") if not l.startswith("[Now:"))
            except Exception as err:
                self.log("status could not run: %s" % type(err).__name__)
                return first + "\n\nI could not check my own health just now. Try status again in a minute."
        if cmd[0] == "giveaway":
            self.store.put("giveaway_date", cmd[1])
            giveaways.sync_meta(self.store)
            return "Got it: the giveaway is on %s. I will remind you a week before. When you know the prize, type: giveaway prize: <the prize>" % words.weekday_date(cmd[1])
        if cmd[0] in ("giveaway_prize", "giveaway_runner", "giveaway_end", "giveaway_status", "winner", "runnerup", "winner_remove"):
            return giveaways.handle_command(self.store, cmd, datetime.date.fromisoformat(self.day_fn()))
        if cmd[0] in ("giveaway_post", "giveaway_winners"):
            return self.on_giveaway(cmd[0][len("giveaway_"):]) if self.on_giveaway else "I cannot draft the giveaway post right now."
        if cmd[0] == "voice":
            from . import voice
            n = voice.add_example(self.store, cmd[1])
            return "Saved example %d of how you write%s." % (n, "" if n >= voice.MIN_EXAMPLES else ". I need at least %d. Keep sending them, one per message, like this: voice: <your post>" % voice.MIN_EXAMPLES)
        if cmd[0] == "posted":
            return self.posted(cmd[1])
        if cmd[0] in ("yes", "no", "show"):
            extra = cmd[2] if cmd[0] == "yes" and len(cmd) > 2 else ""
            return self._each(cmd[0], cmd[1], extra)
        if cmd[0] == "basic":
            return self._basic(cmd[1])
        if cmd[0] == "basicterm":
            self.store.add_too_basic(cmd[1], "owner, by Telegram")
            return "Done. I will never post or suggest \"%s\" again." % cmd[1]
        if cmd[0] == "edit":
            return self._edit(cmd[1][0], cmd[2])
        if cmd[0] == "note":
            return self._note(cmd[1][0], cmd[2])
        return HELP

    def _today_pending(self):
        return [it for it in self.store.number_items(self.list_day()) if it.get("status", "pending") == "pending"]

    def _pending_confirm(self, text):
        """A Yes/No while a natural-language action is waiting. Anything else is a new message."""
        raw = (self.store.get("nl_pending") or "").strip()
        if not raw:
            return None
        word = re.sub(r"[^a-z]+", "", (text or "").strip().lower())
        if word in ("yes", "y", "ok", "okay", "approve"):
            return self.confirm_nl(True)
        if word in ("no", "n", "cancel", "stop"):
            return self.confirm_nl(False)
        return None

    def confirm_nl(self, yes):
        """The Yes/No tap (or typed yes/no) after Pixin said what he understood."""
        raw = (self.store.get("nl_pending") or "").strip()
        self.store.put("nl_pending", "")
        if not raw:
            return "Nothing is waiting for a yes or no."
        if not yes:
            return "OK, I left it as it was."
        try:
            data = json.loads(raw)
        except ValueError:
            return "OK, I left it as it was."
        commands = data.get("commands") if isinstance(data, dict) else None
        if not isinstance(commands, list) or not commands:
            return "OK, I left it as it was."
        return self._run_commands(commands)

    def _run_commands(self, commands):
        replies, markup = [], None
        for cmd in commands:
            parsed = telegram.parse_reply(cmd)
            if parsed[0] == "unknown":
                return "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
            replies.append(self.handle(cmd))
            if self.reply_markup:
                markup = self.reply_markup
        self.reply_markup = markup
        return "\n\n".join(r for r in replies if r)

    def _natural_command(self, text):
        """Plain words that are not an exact command and not an answer to a waiting question."""
        items = self._today_pending()
        status, payload = natural.map_message(text, items, log=self.log)
        if status == "unavailable":
            return natural.fallback_message(items)
        if status == "clarify":
            return payload
        if status != "ok":
            return "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
        commands = natural.to_commands(payload)
        if not commands:
            return "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
        if natural.needs_confirm(payload):
            sentence = natural.understand_sentence(payload, items)
            self.store.put("nl_pending", json.dumps({"commands": commands, "sentence": sentence}))
            self.reply_markup = natural.confirm_keyboard()
            return sentence + " Tap Yes to do it, or No to leave it."
        return self._run_commands(commands)

    def _pending_questions(self):
        return [it for it in self.store.items_for(self.list_day(), "pending") if it["kind"] == "question" and it.get("number")]

    def _question_from_reply(self, reply_to):
        m = re.match(r"^\s*(\d+)\.\s+Question\b", reply_to or "", re.I)
        if not m:
            m = re.search(r"(?i)(?:question|answer)\s+(?:for\s+)?(?:number\s+)?(\d+)", reply_to or "")
        if not m:
            return None
        it = self.store.by_number(self.list_day(), int(m.group(1)))
        return it if it and it["kind"] == "question" and it["status"] == "pending" else None

    def _ask_for_answer(self, n):
        self.store.put("pending_answer", str(n))
        it = self.store.by_number(self.list_day(), n)
        preview = words.preview(it["text"], 160) if it else ""
        return "Number %d is a question. Send your answer as a normal message.%s" % (n, ("\n" + preview) if preview else "")

    def _natural_answer(self, text, reply_to=""):
        """Plain text, or a reply to a question, is the answer when a question is waiting. Commands stay commands."""
        raw = (text or "").strip()
        if not raw:
            return None
        if raw.lower() in ("yes", "y", "ok", "okay", "approve"):
            pending = self.store.get("pending_answer")
            qs = self._pending_questions()
            n = int(pending) if pending and str(pending).isdigit() else (qs[0]["number"] if qs else None)
            return self._ask_for_answer(n) if n else None
        target = None
        pending = self.store.get("pending_answer")
        if pending and str(pending).isdigit():
            it = self.store.by_number(self.list_day(), int(pending))
            if it and it["kind"] == "question" and it["status"] == "pending":
                target = it
        if target is None:
            target = self._question_from_reply(reply_to)
        if target is None:
            qs = self._pending_questions()
            first = next((it for it in self.store.items_for(self.list_day(), "pending") if it.get("number")), None)
            if first and first["kind"] == "question":
                target = first
            elif len(qs) == 1 and not any(it["kind"] != "question" for it in self.store.items_for(self.list_day(), "pending")):
                target = qs[0]
        if target is None:
            return None
        self.store.put("pending_answer", "")
        return self._note(target["number"], raw)

    def _each(self, action, numbers, extra=""):
        replies = []
        items = self._pick(numbers)
        if not items:
            return "Those numbers are not on today's list. Type list to see it."
        asked = numbers if numbers != "all" else [it["number"] for it in items]
        ready_texts, ready_ids = [], []
        for n, it in zip(asked, items) if numbers != "all" else [(it["number"], it) for it in items]:
            if not it:
                replies.append("Number %s is not on today's list." % n)
            elif action == "show":
                replies.append(render_item(it, full=True))
                if it.get("kind") != "question" and it.get("status") == "pending":
                    self.reply_markup = telegram.draft_keyboard(it)
            elif it["status"] != "pending":
                replies.append("Number %d is %s." % (n, words.STATUS_WORDS.get(it["status"], it["status"])))
            elif action == "no":
                self.store.set_status(it["id"], "rejected")
                if it.get("kind") == "mention_reply":
                    mentions.reject_reply(self.store, it)
                replies.append("Done. Number %d is rejected and I will not use it." % n)
            elif it["kind"] == "question":
                if extra:
                    replies.append(self._note(n, extra))
                else:
                    replies.append(self._ask_for_answer(n))
            else:
                msg, is_post = self._approve(n, it)
                if is_post:                                               # a post: it goes to the 'Ready to post' file, one short line covers all of them
                    ready_texts.append(it["text"])
                    ready_ids.append(it["id"])
                if msg:
                    replies.append(msg)
        if ready_texts:
            replies.append(self._ready_line(ready_texts))
            if os.environ.get("PIXIN_SEND_FINAL_TEXT", "yes").lower() not in ("no", "0", "off", "false"):
                for t in ready_texts:                                     # until the WebUI file is confirmed to show up: the final text here too, ready to copy
                    replies.append("Final text (copy and post):\n" + t)
                replies.append("After you post, type: posted %s  (or: posted all). Then it leaves your 'Ready to post' file." % " ".join(str(i) for i in ready_ids))
        left = [i for i in self.store.items_for(self.list_day(), "pending")]
        if action != "show" and not left:
            replies.append("That was everything on today's list. 🎉")
        return "\n\n".join(replies)

    def _approve(self, n, it):
        if it["kind"] == "question":
            return self._ask_for_answer(n), False
        extra = ""
        if it["slot"] in ("community_x", "community_fb"):                      # the thread / Facebook post link to the site page: it is updated FIRST, or nothing is approved
            extra = self._publish_community(it)
            if extra.startswith("The community page"):
                return "Number %d is NOT approved yet. %s" % (n, extra), False
        if it["kind"] == "wiki_article":
            extra = self._create_wiki_draft(it)
            if extra.startswith("The wiki"):
                return "Number %d is NOT approved yet. %s" % (n, extra), False
        if it["kind"] == "mention_reply":
            extra = mentions.approve_reply(self.store, it, log=self.log)
            self.store.set_status(it["id"], "approved")
            self.store.add_ledger(self.list_day(), it["platform"], it["link"], it["topic"], item_id=it["id"])
            posted = extra.startswith("Replied on X") or extra.startswith("Already replied")
            return "Done. Number %d is approved. %s" % (n, extra), (not posted)
        if it["kind"] == "voice_guide":
            os.makedirs(os.path.dirname(writer.VOICE_FILE), exist_ok=True)
            with open(writer.VOICE_FILE, "w", encoding="utf-8") as fh:
                fh.write(it["text"].strip() + "\n")
            extra = "I saved your writing style and will use it from tonight."
        self.store.set_status(it["id"], "approved")
        self._save_to_drive(it)
        lid = self.store.add_ledger(self.list_day(), it["platform"], it["link"], it["topic"], item_id=it["id"])
        if it.get("idea_id"):
            self.store.mark_idea_covered(it["idea_id"], lid)
        if it["kind"] in ("alert", "giveaway", "voice_guide"):
            return "Done. Number %d is approved.%s" % (n, (" " + extra) if extra else ""), False
        return ("Done. Number %d is approved. %s" % (n, extra) if extra else ""), True

    def _save_to_drive(self, it):
        """Google Drive (only when its four variables are set): the approved text is saved as a .txt in 06 Posts/<platform>, in the background so the reply is never slow. Never raises."""
        try:
            import gdrive
            if gdrive.configured() and it["kind"] in ("post", "news", "thread", "wiki_article"):
                threading.Thread(target=gdrive.save_approved, args=(dict(it), self.list_day(), self.log, None, self.store), daemon=True).start()
        except Exception as err:
            self.log("drive: not started (%s)" % str(err)[:80])

    def _publish_community(self, it):
        """Approving a community round-up item: push the approved snapshot to the site's /community-requests page through the wiki door (replaces the page's list), then keep the
        snapshot and the featured ids for next time. Approving the second item pushes the same snapshot again (harmless). -> a line for the reply."""
        payload = it.get("payload") or {}
        snap = payload.get("snapshot")
        if not snap or not self.door:
            return "The community page cannot be updated right now, so I approved nothing. Try again in a few minutes. If it keeps happening, type status."
        try:
            self.door.publish_state(community_roundup.STATE_KEY, snap)
        except Exception as err:
            self.log("community page not updated: %s" % str(err)[:160])
            return "The community page did not update, so I approved nothing. Try the same yes again in a few minutes."
        community_roundup.commit(self.store, payload)
        return "The community requests page is updated: %s" % community_roundup.PAGE_URL

    def posted(self, arg):
        """'posted 14 15' / 'posted all': the owner posted these. They leave the 'Ready to post' file and are logged in the ledger (date, platform, topic, link)."""
        if arg == "all":
            ids = ready.ready_ids(self.store)
            if not ids:
                return "Nothing is waiting to be posted."
        else:
            ids = list(arg)
        done = self.store.mark_posted(ids, self.day_fn())
        got = {d["id"] for d in done}
        out = []
        if done:
            out.append("Marked as posted ✅ (%d): %s. They left your 'Ready to post' file." % (len(done), "; ".join("#%d %s" % (d["id"], (d["topic"] or d["kind"])[:40]) for d in done)))
        missing = [i for i in ids if i not in got]
        if missing and arg != "all":
            out.append("I could not find %s waiting to be posted. Use the number after the # in the file's heading." % ", ".join("#%d" % i for i in missing))
        stale = len(ready.ready_ids(self.store, include_stale=True)) - len(ready.ready_ids(self.store))
        if arg == "all" and stale:
            out.append("%d older approved item%s stay in 'Not posted' (nothing is deleted). For any you did post, type: posted <number>" % (stale, "" if stale == 1 else "s"))
        try:
            ready.write(self.store, self.ready_path)
        except OSError as err:
            self.log("could not rewrite the Ready to post file: %s" % str(err)[:80])
            out.append("I could not update your 'Ready to post' file just now. It will be right at the next list.")
        return "\n".join(out) or "Nothing was marked."

    def _ready_line(self, texts):
        """The one short confirmation. If the file cannot be written, the final texts come here instead (nothing is ever lost)."""
        try:
            ready.write(self.store, self.ready_path)
        except OSError as err:
            self.log("could not write the Ready to post file: %s" % str(err)[:80])
            return "Approved, but I could not save your 'Ready to post' file. Here is the final text to copy:\n%s" % "\n\n".join(texts)
        return "Saved in your 'Ready to post' file in the WebUI (%d item%s)." % (len(texts), "" if len(texts) == 1 else "s")

    def _basic(self, numbers):
        out = []
        for n in numbers:
            it = self.store.by_number(self.list_day(), n)
            if not it:
                out.append("Number %d is not on today's list." % n)
                continue
            term = re.sub(r"(?i)^wiki tip\s+", "", it["topic"]).strip()
            self.store.add_too_basic(term, "owner: marked too basic on %s" % self.list_day())
            if it["status"] == "pending":
                self.store.set_status(it["id"], "rejected")
            out.append("Done. Number %d is rejected as too basic, and I will never use \"%s\" again." % (n, term))
        return "\n".join(out)

    def _create_wiki_draft(self, it):
        art = (it.get("payload") or {}).get("article")
        if not art or not self.door:
            return "The wiki cannot take the article right now, so nothing was saved. Try the same yes again in a few minutes."
        body = dict(art)
        body["summary"] = rules.fit_summary(body.get("summary"), body.get("title"), body.get("blocks") or ())     # checked before sending, also for items made before this rule
        body["idempotency_key"] = "pixin-item-%d" % it["id"]
        try:
            res = self.door.create_draft(body)
        except Exception as err:
            probs = getattr(err, "problems", None) or []
            self.log("wiki refused the draft: %s %s" % (str(err)[:120], "; ".join(probs[:3])))
            return ("The wiki did not accept this article, so nothing was saved. It is still on your list, not lost. Type the same yes again in a few minutes to try again. "
                    "If it keeps happening, type status.")
        extra = {"item_id": it["id"], "title": body.get("title") or it.get("topic") or "", "slug": res.get("slug"),
                 "edit_url": "https://www.pixelsdojo.xyz" + (res.get("admin_edit_path") or "/admin")}
        got = site_publish.after_draft(self.door, self.store, res, extra)
        self.reply_markup = got.get("markup")
        if got.get("published") and self.on_published:
            try:
                self.on_published(got.get("info") or {})
            except Exception as err:
                self.log("after wiki publish: %s" % str(err)[:120])
        if got.get("published"):
            return got["note"]
        if got.get("mode") == "approval":
            return got["note"]
        return "Saved as a wiki draft (nobody can see it yet): %s. When you like it, publish it in the admin page." % res.get("slug")

    def _edit(self, n, instruction):
        it = self.store.by_number(self.list_day(), n)
        if not it:
            return "Number %d is not on today's list." % n
        it = self.store._decode(it) if isinstance(it.get("flags"), str) else it
        if it["status"] != "pending":
            return "Number %d is %s." % (n, words.STATUS_WORDS.get(it["status"], it["status"]))
        if it["kind"] in ("question", "voice_guide", "alert"):
            return "I cannot rewrite number %d. %s" % (n, "Answer it like this: note %d: <your answer>" % n if it["kind"] == "question" else "Type no %d and tell me what to change." % n)
        try:
            if it["kind"] == "mention_reply":
                out = mentions.edit_reply(it, instruction)
            else:
                out = writer.edit(it["text"], instruction, self.facts_for(it) if self.facts_for else "", basic_terms=self.store.too_basic_terms(),
                                  platform=it.get("platform") or "X", slot=it.get("slot") or "", kind=it.get("kind") or "")
        except Exception as err:
            self.log("edit %d failed: %s" % (n, str(err)[:100]))
            return "I could not rewrite number %d just now. Nothing changed. Type the same edit again in a minute." % n
        before = it["text"]
        self.store.revise(it["id"], out["text"], writer=out["writer"], flags=out["flags"])
        it = self.store.item(it["id"])
        try:
            lessons.remember(instruction, before, it["text"])
        except Exception as err:
            self.log("style lesson not saved: %s" % str(err)[:80])
        self.reply_markup = telegram.draft_keyboard(it)
        return "Number %d is rewritten. Here it is:\n%s%s\nType yes %d to approve it." % (n, it["text"], ("".join("\n⚠ " + d for d in words.plain_flags(out["flags"])[0])), n)

    def _note(self, n, text):
        it = self.store.by_number(self.list_day(), n)
        if not it:
            return "Number %d is not on today's list." % n
        if it.get("idea_id"):
            old = self.store.one("SELECT notes FROM ideas WHERE id = ?", (it["idea_id"],))
            self.store.exec("UPDATE ideas SET notes = ?, needs = NULL WHERE id = ?", ((((old or {}).get("notes") or "") + " " + text).strip(), it["idea_id"]))
        self.store.set_status(it["id"], "answered")
        self.store.put("note_" + self.list_day() + "_" + str(n), text)
        self.store.put("pending_answer", "")
        return "Thanks, I noted that for number %d and will use it tonight."  % n
