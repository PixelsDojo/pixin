"""The numbered approval list and the owner's replies ("yes 1 3", "no 2", "edit 2: shorter"). Pure logic: the Telegram bot and the tests both call handle().
Nothing is ever published here: an approved item is recorded in the tracker and its final text is sent back for the owner to post (or, for a wiki
article, a wiki DRAFT is created through the wiki door, which cannot publish)."""
import datetime
import os
import re

from . import calendar, community_roundup, giveaways, ready, rules, telegram, writer

KIND = {"post": "Post", "news": "News post", "wiki_article": "Wiki article + share", "alert": "Alert", "voice_guide": "Voice guide", "question": "Question for you",
        "thread": "Thread", "giveaway": "Giveaway reminder", "dropped": "Dropped"}
HELP = ("Reply with:\n  yes 1 3  (approve those)   yes all\n  no 2  (reject)\n  edit 2: shorter  (I rewrite it and send it back)\n"
        "  show 2  (full text and checks)   list  (today's list again)\n  note 4: <your input>  (for a question)\n  giveaway 2026-12-12  (this month's giveaway date)   giveaway prize: <prize>   giveaway runnerups: <prizes>   giveaway ends 2026-12-19   giveaway   giveaway post  (draft the giveaway post now)\n  winner @handle   runnerup @handle   winner remove @handle   giveaway winners  (draft the winner post now)\n  voice: <post text>  (an example of your voice, one post per message)\n"
        "  basic 2  (too basic: reject it and never use that topic again)   basic: clayum  (add a topic to the never-post list)\n"
        "  posted 14  (you posted it: it leaves 'Ready to post')   posted all  (everything waiting)\n  share N  (the X thread + Facebook post for your article N, made right away; 'share N redo' makes them again)   handle luke @name  (an AMA host's X handle)   ama redo N  (make the thread + wiki draft again)\n  event list   event time 3 17:00  (start time in SAST; with a date: event time 3 2026-11-21 17:00)   event skip 3\n  ama list   ama date 1 2026-11-18  (the day it really aired: YouTube's date can be the day it was scheduled; the recap is made again with it)   ama done 1 2  (already covered, stop reminding)   ama skip 3  (not needed)   transcript: <text> ... transcript done\n"
        "Approved posts are collected in the WebUI file 'Ready to post'.")


def label(item):
    return KIND.get(item["kind"], item["kind"].title())


def render_item(it, full=False):
    flag = "  ⚠ " + "; ".join(it["flags"][:3]) if it["flags"] else ""
    head = "%d. %s · %s%s" % (it["number"], label(it), it["platform"], " ⚠" if it["flags"] else "")
    body = it["text"] if full or len(it["text"]) < 900 else it["text"][:880] + "…"
    lines = [head, body]
    if it["link"] and it["link"] not in it["text"]:
        lines.append(it["link"])
    if it["writer"]:
        lines.append("(written by %s%s)" % (it["writer"], (", checked by %s" % it["checker"]) if it["checker"] else ", NOT checked by a second model"))
    if it["flags"]:
        lines.append("⚠ " + "; ".join(it["flags"]))
    return "\n".join(lines)


def render_list(store, day, header_extra=""):
    items = store.number_items(day)
    dropped = [it["text"] for it in store.items_for(day) if it["status"] == "dropped"]
    title = "Pixin: your list for %s" % calendar.pretty(day)
    if not items:
        return title + "\nNothing needs your yes today.\n" + ("\n".join(dropped) + "\n" if dropped else "") + HELP
    parts = [title + ((" " + header_extra) if header_extra else ""), "%d items" % len(items), ""]
    for it in items:
        parts.append(render_item(it))
        parts.append("")
    for line in dropped:
        parts.append(line)                                    # one unnumbered line each: not a post, nothing to approve
    if dropped:
        parts.append("")
    parts.append(HELP)
    return "\n".join(parts)


class Approvals:
    def __init__(self, store, door=None, day_fn=None, log=None, facts_for=None, ready_path=None):
        self.store, self.door, self.log = store, door, log or (lambda m: None)
        self.ready_path = ready_path
        self.day_fn = day_fn or (lambda: calendar.day_str(calendar.now_sast()))
        self.facts_for = facts_for                  # item -> the facts text used when it was written (for edits), optional
        self.on_giveaway = None                     # 'post' / 'winners': draft the giveaway post now (set by the engine)

    def list_day(self):
        return self.store.get("list_day") or self.day_fn()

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
        if cmd[0] == "help" or cmd[0] == "unknown":
            return ("I did not understand that.\n" if cmd[0] == "unknown" else "") + HELP
        if cmd[0] == "list":
            return render_list(self.store, self.list_day())
        if cmd[0] == "status":
            day = self.list_day()
            items = self.store.items_for(day)
            c = {}
            for it in items:
                c[it["status"]] = c.get(it["status"], 0) + 1
            first = "List for %s: %s." % (calendar.pretty(day), ", ".join("%d %s" % (n, s) for s, n in sorted(c.items())) or "empty")
            try:                                                                  # the doctor: what is wrong and what to do (read-only)
                import status as status_mod
                return first + "\n\n" + status_mod.section("doctor", door=self.door, tracker_path=self.store.path)
            except Exception as err:
                return first + "\n\n(the doctor could not run: %s)" % type(err).__name__
        if cmd[0] == "giveaway":
            self.store.put("giveaway_date", cmd[1])
            giveaways.sync_meta(self.store)
            return "Got it: the giveaway is on %s. I will remind you a week ahead. Send the prize when you have it: giveaway prize: <the prize>  and  giveaway runnerups: <the runner-up prizes>  (optional: giveaway ends YYYY-MM-DD)." % cmd[1]
        if cmd[0] in ("giveaway_prize", "giveaway_runner", "giveaway_end", "giveaway_status", "winner", "runnerup", "winner_remove"):
            return giveaways.handle_command(self.store, cmd, datetime.date.fromisoformat(self.day_fn()))
        if cmd[0] in ("giveaway_post", "giveaway_winners"):
            return self.on_giveaway(cmd[0][len("giveaway_"):]) if self.on_giveaway else "Drafting the giveaway post is not available."
        if cmd[0] == "voice":
            from . import voice
            n = voice.add_example(self.store, cmd[1])
            return "Saved example %d for the voice guide%s." % (n, "" if n >= voice.MIN_EXAMPLES else " (I need at least %d; keep pasting, one per message, as: voice: <post>)" % voice.MIN_EXAMPLES)
        if cmd[0] == "posted":
            return self.posted(cmd[1])
        if cmd[0] in ("yes", "no", "show"):
            return self._each(cmd[0], cmd[1])
        if cmd[0] == "basic":
            return self._basic(cmd[1])
        if cmd[0] == "basicterm":
            self.store.add_too_basic(cmd[1], "owner, by Telegram")
            return "Added '%s' to the too-basic list. I will not post it or suggest it again." % cmd[1]
        if cmd[0] == "edit":
            return self._edit(cmd[1][0], cmd[2])
        if cmd[0] == "note":
            return self._note(cmd[1][0], cmd[2])
        return HELP

    def _each(self, action, numbers):
        replies = []
        items = self._pick(numbers)
        if not items:
            return "I do not have those numbers on today's list. Send list to see it."
        asked = numbers if numbers != "all" else [it["number"] for it in items]
        ready_texts, ready_ids = [], []
        for n, it in zip(asked, items) if numbers != "all" else [(it["number"], it) for it in items]:
            if not it:
                replies.append("%s is not on today's list." % n)
            elif action == "show":
                replies.append(render_item(it, full=True))
            elif it["status"] != "pending":
                replies.append("%d is already %s." % (n, it["status"]))
            elif action == "no":
                self.store.set_status(it["id"], "rejected")
                replies.append("%d rejected. I will not use it." % n)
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
                replies.append("When you have posted: send  posted %s  (or: posted all). It leaves 'Ready to post' and is logged so I know it went out." % " ".join(str(i) for i in ready_ids))
        left = [i for i in self.store.items_for(self.list_day(), "pending")]
        if action != "show" and not left:
            replies.append("That is everything on today's list.")
        return "\n\n".join(replies)

    def _approve(self, n, it):
        if it["kind"] == "question":
            return "%d is a question for you, not something to approve. Answer with: note %d: <your input>" % (n, n), False
        extra = ""
        if it["slot"] in ("community_x", "community_fb"):                      # the thread / Facebook post link to the site page: it is updated FIRST, or nothing is approved
            extra = self._publish_community(it)
            if extra.startswith("The community page"):
                return "%d NOT approved yet: %s" % (n, extra), False
        if it["kind"] == "wiki_article":
            extra = self._create_wiki_draft(it)
            if extra.startswith("The wiki"):
                return "%d NOT approved yet: %s" % (n, extra), False
        if it["kind"] == "voice_guide":
            os.makedirs(os.path.dirname(writer.VOICE_FILE), exist_ok=True)
            with open(writer.VOICE_FILE, "w", encoding="utf-8") as fh:
                fh.write(it["text"].strip() + "\n")
            extra = "The voice guide is saved and will be used for every draft from tonight."
        self.store.set_status(it["id"], "approved")
        lid = self.store.add_ledger(self.list_day(), it["platform"], it["link"], it["topic"], item_id=it["id"])
        if it.get("idea_id"):
            self.store.mark_idea_covered(it["idea_id"], lid)
        if it["kind"] in ("alert", "giveaway", "voice_guide"):
            return "%d approved.%s" % (n, (" " + extra) if extra else ""), False
        return ("%d approved. %s" % (n, extra) if extra else ""), True

    def _publish_community(self, it):
        """Approving a community round-up item: push the approved snapshot to the site's /community-requests page through the wiki door (replaces the page's list), then keep the
        snapshot and the featured ids for next time. Approving the second item pushes the same snapshot again (harmless). -> a line for the reply."""
        payload = it.get("payload") or {}
        snap = payload.get("snapshot")
        if not snap or not self.door:
            return "The community page cannot be updated (the snapshot is missing or the wiki door is not available), so nothing was approved."
        try:
            self.door.publish_state(community_roundup.STATE_KEY, snap)
        except Exception as err:
            return "The community page was refused or unreachable (nothing was approved, try again): %s" % str(err)[:120]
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
            out.append("Marked as posted ✅ (%d): %s. They left 'Ready to post' and are logged in the tracker." % (len(done), "; ".join("#%d %s" % (d["id"], (d["topic"] or d["kind"])[:40]) for d in done)))
        missing = [i for i in ids if i not in got]
        if missing and arg != "all":
            out.append("Not marked: %s (not an approved item that is waiting; the number is the one after # in the file's heading)." % ", ".join("#%d" % i for i in missing))
        stale = len(ready.ready_ids(self.store, include_stale=True)) - len(ready.ready_ids(self.store))
        if arg == "all" and stale:
            out.append("%d older approved item%s stay in 'Not posted' (not deleted): use  posted <number>  for any you did post." % (stale, "" if stale == 1 else "s"))
        try:
            ready.write(self.store, self.ready_path)
        except OSError as err:
            out.append("I could not rewrite the 'Ready to post' file (%s)." % str(err)[:80])
        return "\n".join(out) or "Nothing was marked."

    def _ready_line(self, texts):
        """The one short confirmation. If the file cannot be written, the final texts come here instead (nothing is ever lost)."""
        try:
            ready.write(self.store, self.ready_path)
        except OSError as err:
            return "Approved, but I could not write the 'Ready to post' file (%s). Final text:\n%s" % (str(err)[:80], "\n\n".join(texts))
        return "Ready to post: %d item%s in the WebUI" % (len(texts), "" if len(texts) == 1 else "s")

    def _basic(self, numbers):
        out = []
        for n in numbers:
            it = self.store.by_number(self.list_day(), n)
            if not it:
                out.append("%d is not on today's list." % n)
                continue
            term = re.sub(r"(?i)^wiki tip\s+", "", it["topic"]).strip()
            self.store.add_too_basic(term, "owner: marked too basic on %s" % self.list_day())
            if it["status"] == "pending":
                self.store.set_status(it["id"], "rejected")
            out.append("%d rejected as too basic. '%s' is on the never-post list now." % (n, term))
        return "\n".join(out)

    def _create_wiki_draft(self, it):
        art = (it.get("payload") or {}).get("article")
        if not art or not self.door:
            return "The wiki article draft is missing or the wiki door is not available, so nothing was saved."
        body = dict(art)
        body["idempotency_key"] = "pixin-item-%d" % it["id"]
        try:
            res = self.door.create_draft(body)
        except Exception as err:
            probs = getattr(err, "problems", None) or []
            return "The wiki refused the article draft (nothing was saved): %s %s" % (str(err)[:120], "; ".join(probs[:3]))
        return "Wiki DRAFT saved (not public): %s. Publish it in /admin when you are happy." % res.get("slug")

    def _edit(self, n, instruction):
        it = self.store.by_number(self.list_day(), n)
        if not it:
            return "%d is not on today's list." % n
        it = self.store._decode(it) if isinstance(it.get("flags"), str) else it
        if it["status"] != "pending":
            return "%d is already %s." % (n, it["status"])
        if it["kind"] in ("question", "voice_guide", "alert"):
            return "%d cannot be edited with an instruction: %s" % (n, "answer it with: note %d: <your input>" % n if it["kind"] == "question" else "reject it and tell me what to change")
        try:
            out = writer.edit(it["text"], instruction, self.facts_for(it) if self.facts_for else "", basic_terms=self.store.too_basic_terms())
        except Exception as err:
            return "I could not rewrite %d right now (%s). Try again in a minute." % (n, str(err)[:100])
        self.store.revise(it["id"], out["text"], writer=out["writer"], flags=out["flags"])
        it = self.store.item(it["id"])
        return "%d edited (revision %d). Final text:\n%s%s\nReply yes %d to approve." % (n, it["revision"], it["text"],
                                                                                          ("\n⚠ " + "; ".join(out["flags"])) if out["flags"] else "", n)

    def _note(self, n, text):
        it = self.store.by_number(self.list_day(), n)
        if not it:
            return "%d is not on today's list." % n
        if it.get("idea_id"):
            old = self.store.one("SELECT notes FROM ideas WHERE id = ?", (it["idea_id"],))
            self.store.exec("UPDATE ideas SET notes = ?, needs = NULL WHERE id = ?", ((((old or {}).get("notes") or "") + " " + text).strip(), it["idea_id"]))
        self.store.set_status(it["id"], "answered")
        self.store.put("note_" + self.list_day() + "_" + str(n), text)
        return "Thanks, noted for %d. I will use it tonight." % n
