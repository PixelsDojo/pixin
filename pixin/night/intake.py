"""What the owner sends in Telegram besides the approval commands: AMA transcripts (a .txt/.md/.docx file, or several messages "transcript: ..." ended by
"transcript done"), "ama list" / "ama skip N", and (P3a-2c) articles. handle() returns the reply text, or None when the message is not for this module
(the approval commands then take it). Nothing here publishes anything."""
import re
import time

import datetime

from . import ama, calendar, docx, events, telegram

QUIET_S = 600                  # a transcript sent as messages is finished when nothing new came for 10 minutes (or "transcript done")
TRANSCRIPT_RE = re.compile(r"^\s*transcript\b(?:\s+(\d+)\b)?\s*[:\-]?\s*(.*)$", re.I | re.S)


def file_text(name, data):
    """The text of a file the owner sent: .docx through the Word reader, anything text-like decoded as UTF-8."""
    low = (name or "").lower()
    if low.endswith(".docx") or data[:2] == b"PK":
        return docx.to_text(data)
    for enc in ("utf-8-sig", "utf-16"):                                  # .txt, .md, .srt, .vtt ... anything text-like
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def clean_transcript(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class Intake:
    def __init__(self, store, bot=None, log=None, now_fn=None, on_transcript=None, on_article=None, day_fn=None, on_change=None, on_share=None, on_ama_date=None):
        self.store, self.bot = store, bot
        self.day_fn = day_fn or (lambda: time.strftime("%Y-%m-%d", time.gmtime(self.now())))
        self.log = log or (lambda m: None)
        self.now = now_fn or time.time
        self.on_transcript = on_transcript          # called with (ama row, transcript id) when a transcript is complete (P3a-2b makes the thread + wiki draft)
        self.on_ama_date = on_ama_date              # ama date N YYYY-MM-DD: the real air date; the engine applies it and redoes what was made with the old one
        self.on_share = on_share                    # share N: the X thread + Facebook post for article N, made right away
        self.on_change = on_change or (lambda: None)         # the AMA list changed: the WebUI file 'AMA waiting.md' is rewritten
        self.on_article = on_article                # P3a-2c

    def now_aware(self):
        """Now as an aware SAST datetime (self.now() is a Unix time, which tests may fix)."""
        return datetime.datetime.fromtimestamp(self.now(), calendar.SAST)

    # ---- which AMA ----
    def _which(self, n):
        waiting = self.store.amas("waiting")
        if n:
            row = self.store.ama(n)
            return (row, "") if row else (None, "I have no AMA number %s. Send: ama list" % n)
        if len(waiting) == 1:
            return waiting[0], ""
        if not waiting:
            return None, "I am not waiting for any AMA transcript. If it is for an AMA I have not seen, first send: ama add <title of the AMA>"
        return None, "I am waiting for %d AMA transcripts. Say which one: transcript <number>: <text> (or send the file with the caption: transcript <number>). Send: ama list" % len(waiting)

    def list_text(self):
        rows = self.store.amas()
        if not rows:
            return "I have not seen any AMA or live stream yet (I look at the Pixels YouTube channel every night)."
        return "\n".join("%d. [%s] %s%s" % (r["n"], r["status"], r["title"], (" " + r["link"]) if r["link"] else "") for r in rows)

    def ama_date_command(self, rest):
        """'ama date 1 2026-11-18': the real air date of AMA 1 (YouTube's date can be the day it was scheduled). -> the reply."""
        m = re.match(r"^(\d+)\s+(\d{4}-\d{2}-\d{2})$", rest)
        if not m:
            return "Say it like this: ama date 1 2026-11-18  (the AMA's number from 'ama list', then the day it really aired)."
        n, day = int(m.group(1)), m.group(2)
        why = ama.date_problem(day, self.now())
        if why:
            return why
        if not self.store.ama(n):
            return "I have no AMA number %d. Send: ama list" % n
        return self.on_ama_date(n, day, "Telegram") if self.on_ama_date else "Changing a date is not available."

    def close_amas(self, how, numbers):
        """'ama done 1 2' (already covered: stop reminding, and note it in the tracker so it is never suggested again) or 'ama skip 3' (not needed: stop reminding)."""
        out = []
        for n in numbers:
            row = self.store.ama(n)
            if not row:
                out.append("I have no AMA number %d. Send: ama list" % n)
            elif row["status"] in ("done", "skipped", "got"):
                out.append("AMA %d (\"%s\") is already %s." % (n, row["title"], {"got": "received", "done": "done", "skipped": "skipped"}[row["status"]]))
            elif how == "done":
                self.store.set_ama(n, status="done")
                self.store.add_ledger(self.day_fn(), "AMA", row["link"], row["title"], source="ama done (owner: already covered)")
                out.append("AMA %d marked done (already covered): \"%s\". No more reminders; it is in the tracker." % (n, row["title"]))
            else:
                self.store.set_ama(n, status="skipped")
                out.append("AMA %d skipped (not needed): \"%s\". No more reminders." % (n, row["title"]))
        return "\n".join(out)

    # ---- finishing ----
    def finish(self, row, via):
        pieces = self.store.chunks("transcript", row["n"])
        if not pieces:
            return "There is nothing waiting for AMA %d." % row["n"]
        text = clean_transcript("\n".join(p["text"].strip() for p in pieces))             # a long paste arrives cut into messages: joined in order
        self.store.clear_chunks("transcript", row["n"])
        if len(text) < 200:
            return "That is only %d characters, too short for an AMA transcript, so I did not save it. Send it again." % len(text)
        tid = self.store.add_transcript(row["n"], text, parts=len(pieces), via=via)
        self.log("transcript for AMA %d saved: %d characters from %d piece(s)" % (row["n"], len(text), len(pieces)))
        if self.on_transcript:
            try:
                self.on_transcript(self.store.ama(row["n"]), tid)
            except Exception as err:                                       # the transcript is saved either way
                self.log("making content from the transcript failed: %s %s" % (type(err).__name__, str(err)[:120]))
        return "Transcript received ✅ (AMA %s): \"%s\", %s characters from %d %s." % (ama.when_text(row, False), row["title"], "{:,}".format(len(text)), len(pieces), "piece" if len(pieces) == 1 else "pieces")

    def flush_quiet(self):
        """Transcripts sent as messages: finish the ones that have been quiet for QUIET_S. -> [reply texts] (the caller sends them)."""
        out = []
        for ref, last in self.store.open_chunk_refs("transcript"):
            if self.now() - float(last) >= QUIET_S:
                row = self.store.ama(ref)
                if row:
                    out.append(self.finish(row, "messages"))
        return out

    # ---- one message ----
    def handle(self, msg):
        reply = self._handle(msg)
        if reply is not None:
            try:
                self.on_change()
            except OSError:
                pass
        return reply

    def _handle(self, msg):
        text, caption, doc = (msg.get("text") or "").strip(), (msg.get("caption") or "").strip(), msg.get("document")
        low = text.lower()
        if re.match(r"^events?\b", low):
            now = self.now_aware()
            reply = events.handle(self.store, text, now.date(), now)
            if reply is not None:
                return reply
        if re.match(r"^ama\s+list\b", low):
            return self.list_text()
        m = re.match(r"^ama\s+date\b\s*(.*)$", text, re.I | re.S)
        if m:
            return self.ama_date_command(m.group(1).strip())
        m = re.match(r"^ama\s+(done|skip)\s+(\d+(?:[\s,]+\d+)*)\s*$", low)
        if m:
            return self.close_amas(m.group(1), [int(n) for n in re.findall(r"\d+", m.group(2))])
        m = re.match(r"^share\s+(\d+)(?:\s+(?:redo|again))?\s*$", low)
        if m:
            return self.on_share(int(m.group(1))) if self.on_share else "Sharing is not available."
        m = re.match(r"^article\s+redo\s+(\d+)(\s+full)?\s*$", low)
        if m:
            a = self.store.article(m.group(1))
            if not a:
                return "I have no article number %s." % m.group(1)
            if m.group(2) or not a.get("edited"):
                self.store.exec("UPDATE articles SET edited = NULL WHERE id = ?", (a["id"],))                    # edit the text again from scratch
            self.store.bump_article(a["id"])
            return ("OK, I am making a new draft of article %s now: the text stays as it was edited and the pictures are placed again with the current rules (say 'article redo %s full' to edit the text again too)."
                    % (m.group(1), m.group(1))) if a.get("edited") and not m.group(2) else "OK, I am editing article %s again from scratch now." % m.group(1)
        m = re.match(r"^handles?\s+(\w+)\s+@?(\w{2,15})\s*$", text, re.I)
        if m:
            from . import ama_content
            return "OK: %s is now %s. I tag it in AMA threads." % (m.group(1).capitalize(), ama_content.set_handle(self.store, m.group(1), m.group(2)))
        if re.match(r"^handles\s*$", low):
            from . import ama_content
            return "Host handles I tag: " + ", ".join("%s = %s" % (k.capitalize(), v) for k, v in sorted(ama_content.handles(self.store).items())) + ". Add one with: handle luke @name"
        m = re.match(r"^ama\s+redo\s+(\d+)\s*$", low)
        if m:
            row = self.store.ama(m.group(1))
            if not row or not row.get("transcript_id"):
                return "AMA %s has no transcript yet." % m.group(1)
            self.store.exec("UPDATE transcripts SET used = 0 WHERE id = ?", (row["transcript_id"],))
            self.store.exec("DELETE FROM items WHERE slot = ? AND status IN ('pending', 'dropped')", ("ama_recap_%d" % row["n"],))
            return "OK, I will make the thread and wiki draft again tonight (02:30 SAST) for \"%s\"." % row["title"]
        m = re.match(r"^ama\s+add\s+(.+)$", text, re.I | re.S)
        if m:
            n = self.store.add_ama("manual:" + str(int(self.now())), m.group(1).strip()[:200], "", "", "manual")
            return "Added AMA %s. Now send its transcript." % n
        if re.match(r"^transcript\s+done\b", low):
            ns = [r for r, _ in self.store.open_chunk_refs("transcript")]
            if not ns:
                return "I have no transcript pieces waiting."
            return "\n".join(self.finish(self.store.ama(n), "messages") for n in ns)
        if doc and not re.match(r"^\s*article\b", caption, re.I):
            tm = TRANSCRIPT_RE.match(caption) if caption else None
            row, why = self._which(int(tm.group(1)) if tm and tm.group(1) else None)
            if row is None:
                return why if not (self.on_article and not tm and not self.store.amas("waiting")) else None
            return self._file(doc, row)
        if text:
            tm = TRANSCRIPT_RE.match(text)
            if tm and re.match(r"(?i)^\s*transcript\b", text):
                row, why = self._which(int(tm.group(1)) if tm.group(1) else None)
                if row is None:
                    return why
                body = tm.group(2).strip()
                if not body:
                    return "Send the transcript text after the colon, or send it as a .txt file."
                self.store.add_chunk("transcript", row["n"], body, "text", self.now())
                k = len(self.store.chunks("transcript", row["n"]))
                return "Piece %d saved (%s characters so far). Send the next piece as: transcript: <text>. When it is all there send: transcript done (or wait 10 minutes)." % (
                    k, "{:,}".format(sum(len(p["text"]) for p in self.store.chunks("transcript", row["n"]))))
        return None

    def _file(self, doc, row):
        if not self.bot:
            return "Telegram is not available for downloading the file."
        try:
            data = self.bot.download(doc["file_id"])
            text = file_text(doc["name"], data)
        except (telegram.TelegramError, ValueError) as err:
            return "I could not read that file: %s. Please send it as a .txt (or paste the text as messages: transcript: ...)." % str(err)[:160]
        self.store.add_chunk("transcript", row["n"], text, "file", self.now())
        return self.finish(row, "file " + (doc["name"] or "")[:60])
