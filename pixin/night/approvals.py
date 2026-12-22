"""The numbered approval list and the owner's replies ("yes 1 3", "no 2", "edit 2: shorter"). Pure logic: the Telegram bot and the tests both call handle().
Nothing is ever published here: an approved item is recorded in the tracker and its final text is sent back for the owner to post (or, for a wiki
article, a wiki DRAFT is created through the wiki door, which cannot publish)."""
import datetime
import os
import re
import threading

from . import calendar, community_roundup, giveaways, ready, rules, telegram, words, writer

KIND = words.KIND_WORDS

# The command menu is long, so it is shown ONLY when she types "help" (all groups) or "help daily" / "help amas" / ... (one group). Everything else ends with one line:
# "Type help for all commands."
HELP_LINE = "Type help for all commands."
GROUPS = [
    ("daily", "Daily list", [
        "yes 1 3  (approve those)    yes all",
        "no 2  (reject it)",
        "show 2  (read it in full)    list  (the list again)",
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
        "run news  (read the Pixels Post)",
        "run roundup  (a trial of the Saturday community round-up; saves nothing)",
        "Only one job runs at a time. I say Started, then Done."]),
    ("amas", "AMAs", [
        "ama list  (all AMAs I know about)",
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


def render_item(it, full=False):
    """'show N': the whole draft, then the technical details (who wrote it, who checked it, what was flagged)."""
    head = "%d. %s" % (it["number"], label(it))
    body = it["text"] if full or len(it["text"]) < 900 else it["text"][:880] + "…"
    lines = [head, body]
    if it["link"] and it["link"] not in it["text"]:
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


def auto_approve_on(env=None):
    env = os.environ if env is None else env
    return (env.get("PIXIN_AUTO_APPROVE") or "").strip().lower() in ("on", "1", "true", "yes")


CHECKED_KINDS = ("post", "news", "thread", "wiki_article")


def auto_approve_checked(store, day, door=None, log=None):
    """Hands-off: fact-checked posts go to Ready to post / xpost. Wiki items become drafts; publish only if the door allows it.
    -> plain notes for the daily summary."""
    log = log or (lambda m: None)
    notes = []
    store.number_items(day)
    helper = Approvals(store, door, day_fn=lambda: day, log=log)
    for it in list(store.items_for(day, "pending")):
        if it["kind"] not in CHECKED_KINDS:
            continue
        if not it.get("checker"):
            notes.append("Need you: \"%s\" was not fact-checked." % (it.get("topic") or "")[:60])
            continue
        n = it.get("number") or 0
        try:
            msg, _is_post = helper._approve(n, it)
        except Exception as err:
            notes.append("Need you: could not queue \"%s\" (%s)." % ((it.get("topic") or "")[:50], type(err).__name__))
            continue
        if it["kind"] == "wiki_article" and door:
            payload = (store.item(it["id"]) or {}).get("payload") or it.get("payload") or {}
            draft_id = ((payload.get("draft") or {}) if isinstance(payload.get("draft"), dict) else {}).get("id")
            published = None
            if hasattr(door, "try_publish_draft") and draft_id:
                try:
                    published = door.try_publish_draft(draft_id)
                except Exception as err:
                    log("wiki publish: %s" % str(err)[:100])
                    published = None
            if published:
                notes.append("Wiki published: %s" % (it.get("topic") or "")[:60])
            else:
                notes.append("Wiki draft saved: %s" % (it.get("topic") or "")[:60])
        log("auto-approve: %s" % (msg or it.get("topic") or "")[:120])
    return notes


def render_daily_summary(store, day, extra_notes=None):
    """One short 04:30 message: what went to X, wiki changes, events/AMAs, and only what still needs Lizzy."""
    items = store.items_for(day)
    approved = [it for it in items if it["status"] in ("approved", "posted") and it["kind"] in CHECKED_KINDS]
    posted = [it for it in items if it["status"] == "posted"]
    questions = [it for it in items if it["kind"] == "question" and it["status"] == "pending"]
    dropped = [it for it in items if it["status"] == "dropped"]
    lines = [words.greeting(day), "Hands-off summary for today."]
    if posted:
        lines.append("Posted to X: %s." % "; ".join((it.get("topic") or "")[:40] for it in posted[:3]))
    elif approved:
        lines.append("Queued for X: %s." % "; ".join((it.get("topic") or "")[:40] for it in approved[:3]))
    else:
        lines.append("No X posts queued today.")
    wiki = [it for it in approved if it["kind"] == "wiki_article"]
    if wiki:
        lines.append("Wiki: %s." % "; ".join((it.get("topic") or "")[:40] for it in wiki[:3]))
    try:
        events = store.events() if hasattr(store, "events") else []
    except Exception:
        events = []
    open_events = [e for e in events if (e.get("status") or "open") == "open"]
    amas = []
    try:
        amas = store.amas("waiting")
    except Exception:
        amas = []
    if open_events or amas:
        bits = []
        if open_events:
            bits.append("%d event%s" % (len(open_events), "" if len(open_events) == 1 else "s"))
        if amas:
            bits.append("%d AMA%s waiting for a transcript" % (len(amas), "" if len(amas) == 1 else "s"))
        lines.append("Found: %s." % ", ".join(bits))
    need = []
    for q in questions[:3]:
        need.append((q.get("text") or q.get("topic") or "")[:80])
    if dropped:
        need.append("%d idea%s skipped after checks." % (len(dropped), "" if len(dropped) == 1 else "s"))
    for n in extra_notes or []:
        if n.lower().startswith("need you"):
            need.append(n)
    if need:
        lines.append("Need you: " + " ".join(need)[:240])
    else:
        lines.append("Nothing needs you today.")
    return "\n".join(lines)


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

    def handle(self, text):
        """-> reply text (one string, possibly long: the bot splits it)."""
        cmd = telegram.parse_reply(text)
        if cmd[0] == "help":
            return help_text(cmd[1] if len(cmd) > 1 else "")
        if cmd[0] == "unknown":
            return "Sorry, I did not get that. Type help to see what you can say."
        if cmd[0] == "run":
            return self.on_run(cmd[1]) if self.on_run else "I cannot start jobs right now."
        if cmd[0] == "redo":
            return self.on_redo(cmd[1]) if self.on_redo else "I cannot make a new post right now."
        if cmd[0] == "showdropped":
            return self._show_dropped()
        if cmd[0] == "list":
            if auto_approve_on():
                return render_daily_summary(self.store, self.list_day())
            return render_list(self.store, self.list_day())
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
            return self._each(cmd[0], cmd[1])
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

    def _each(self, action, numbers):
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
            elif it["status"] != "pending":
                replies.append("Number %d is %s." % (n, words.STATUS_WORDS.get(it["status"], it["status"])))
            elif action == "no":
                self.store.set_status(it["id"], "rejected")
                replies.append("Done. Number %d is rejected and I will not use it." % n)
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
            return "Number %d is a question, not a post. Answer it like this: note %d: <your answer>" % (n, n), False
        extra = ""
        if it["slot"] in ("community_x", "community_fb"):                      # the thread / Facebook post link to the site page: it is updated FIRST, or nothing is approved
            extra = self._publish_community(it)
            if extra.startswith("The community page"):
                return "Number %d is NOT approved yet. %s" % (n, extra), False
        if it["kind"] == "wiki_article":
            extra = self._create_wiki_draft(it)
            if extra.startswith("The wiki"):
                return "Number %d is NOT approved yet. %s" % (n, extra), False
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
            out = writer.edit(it["text"], instruction, self.facts_for(it) if self.facts_for else "", basic_terms=self.store.too_basic_terms())
        except Exception as err:
            self.log("edit %d failed: %s" % (n, str(err)[:100]))
            return "I could not rewrite number %d just now. Nothing changed. Type the same edit again in a minute." % n
        self.store.revise(it["id"], out["text"], writer=out["writer"], flags=out["flags"])
        it = self.store.item(it["id"])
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
        return "Thanks, I noted that for number %d and will use it tonight."  % n
