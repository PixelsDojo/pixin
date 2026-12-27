"""A small Telegram bot for the daily approval list (own bot, own token; Hermes' built-in Telegram stays OFF). Standard library only.
Only the owner's chat is answered: every update from any other chat is ignored (and counted, never answered). The token is never printed."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("PIXIN_TELEGRAM_API", "https://api.telegram.org").rstrip("/")
MAX_FILE = 20 * 1024 * 1024      # what a bot may download
LIMIT = 3900            # Telegram's message limit is 4096 characters
SEND_BACKOFF = (2, 5, 15)       # seconds, after a transient send failure
COMMANDS = (
    ("list", "Today's approval list"),
    ("show", "Read one item, for example /show 2"),
    ("yes", "Approve, for example /yes 1"),
    ("no", "Reject, for example /no 2"),
    ("edit", "Ask for a rewrite, for example /edit 2"),
    ("posted", "Mark as posted, for example /posted 14"),
    ("status", "Is everything OK?"),
    ("help", "All commands"),
    ("ama", "AMA commands, for example /ama list"),
    ("event", "Events, for example /event list"),
    ("run", "Start a job, for example /run night"),
    ("catchup", "Catch up recent Pixels Post issues"),
)


class TelegramError(Exception):
    def __init__(self, message, status=None, retryable=False, wait=None):
        super().__init__(message)
        self.status, self.retryable, self.wait = status, retryable, wait


def configured():
    return bool((os.environ.get("PIXIN_TELEGRAM_BOT_TOKEN") or "").strip() and (os.environ.get("PIXIN_TELEGRAM_CHAT_ID") or "").strip())


class Bot:
    def __init__(self, token=None, chat_id=None, opener=None, sleep=None, log=None):
        self.token = (token if token is not None else os.environ.get("PIXIN_TELEGRAM_BOT_TOKEN") or "").strip()
        self.chat_id = str((chat_id if chat_id is not None else os.environ.get("PIXIN_TELEGRAM_CHAT_ID") or "")).strip()
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep or time.sleep
        self._log = log or (lambda m: None)

    def _scrub(self, text):
        text = str(text or "")
        if self.token:
            text = text.replace(self.token, "[token]")
        return " ".join(text.split())

    def _call(self, method, params, timeout=30):
        url = "%s/bot%s/%s" % (API, self.token, method)
        data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        try:
            with self._open(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as err:
            raw = ""
            try:
                raw = err.read(500).decode("utf-8", "replace")
            except Exception:
                raw = ""
            reason = self._scrub("HTTP %s %s" % (err.code, raw))[:220]
            retryable = err.code == 429 or 500 <= err.code <= 599
            wait = _retry_after(err, raw) if err.code == 429 else None
            raise TelegramError("Telegram answered %s for %s" % (reason, method), err.code, retryable, wait)
        except urllib.error.URLError as err:
            reason = self._scrub("%s: %s" % (type(err).__name__, getattr(err, "reason", err)))[:220]
            raise TelegramError("Telegram is not reachable (%s)" % reason, None, True, None)
        except OSError as err:
            reason = self._scrub("%s: %s" % (type(err).__name__, err))[:220]
            raise TelegramError("Telegram is not reachable (%s)" % reason, None, True, None)
        except ValueError as err:
            raise TelegramError("Telegram answered something that is not JSON (%s)" % type(err).__name__, None, False, None)
        if not body.get("ok"):
            raise TelegramError("Telegram refused %s: %s" % (method, self._scrub(body.get("description"))[:120]))
        return body.get("result")

    def _send_part(self, params):
        """One sendMessage, retried on a transient failure. The reason (not only the class name) is logged."""
        attempt = 0
        while True:
            try:
                return self._call("sendMessage", params)
            except TelegramError as err:
                if not err.retryable or attempt >= len(SEND_BACKOFF):
                    raise
                wait = SEND_BACKOFF[attempt]
                if err.status == 429 and err.wait is not None:
                    wait = min(max(err.wait, 0), 60)
                self._log("Telegram send failed (%s); retrying in %s s" % (err, wait))
                self._sleep(wait)
                attempt += 1

    def send(self, text, reply_markup=None):
        """Sends text to the owner's chat, split in parts under Telegram's limit at line ends. A failed part is retried, and later parts are still sent.
        Returns the number of messages. Raises TelegramError if any part could not be sent; the message names the reason and how many parts went out."""
        parts, cur = [], ""
        for line in (text or "").split("\n"):
            if len(cur) + len(line) + 1 > LIMIT and cur:
                parts.append(cur)
                cur = ""
            while len(line) > LIMIT:
                parts.append(line[:LIMIT])
                line = line[LIMIT:]
            cur += line + "\n"
        if cur.strip():
            parts.append(cur)
        markup = json.dumps(reply_markup) if isinstance(reply_markup, dict) else reply_markup
        sent, failed = 0, []
        for i, p in enumerate(parts):
            params = {"chat_id": self.chat_id, "text": p.rstrip("\n"), "disable_web_page_preview": "true"}
            if markup and i == len(parts) - 1:
                params["reply_markup"] = markup
            try:
                self._send_part(params)
                sent += 1
            except TelegramError as err:
                failed.append((i + 1, str(err)))
                self._log("Telegram part %d of %d was not sent: %s" % (i + 1, len(parts), err))
        if failed:
            raise TelegramError("sent %d of %d parts; failed: %s" % (sent, len(parts), "; ".join("part %d (%s)" % pair for pair in failed)))
        return sent

    def register_commands(self):
        """Tells Telegram the owner's command menu. A failure is the caller's to log; it does not stop the bot."""
        payload = json.dumps([{"command": c, "description": d[:256]} for c, d in COMMANDS])
        return self._call("setMyCommands", {"commands": payload})

    def answer_callback(self, callback_id, text=""):
        """Stops the button spinner. text is the small toast Telegram shows (optional)."""
        return self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": (text or "")[:180]})

    def messages(self, offset=None, timeout=25):
        """New messages from the owner's chat as dicts: {update_id, chat (None for a stranger), text, caption, document, photos}. A stranger's message has no content
        and is only counted in self.ignored. document: {file_id, name, size, mime} or None; photos: [{file_id, size}] (the largest size of each photo)."""
        res = self._call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": json.dumps(["message", "callback_query"])}, timeout=timeout + 15) or []
        out = []
        self.ignored = getattr(self, "ignored", 0)
        for u in res:
            cq = u.get("callback_query")
            if cq:
                msg = cq.get("message") or {}
                chat = str((msg.get("chat") or {}).get("id", ""))
                blank = {"update_id": u["update_id"], "text": "", "caption": "", "document": None, "photos": [],
                         "callback_id": str(cq.get("id") or ""), "callback_data": str(cq.get("data") or "") if chat == self.chat_id else ""}
                if chat != self.chat_id:
                    self.ignored += 1
                    out.append(dict(blank, chat=None))
                else:
                    out.append(dict(blank, chat=chat))
                continue
            msg = u.get("message") or {}
            chat = str((msg.get("chat") or {}).get("id", ""))
            if chat != self.chat_id:
                self.ignored += 1
                out.append({"update_id": u["update_id"], "chat": None, "text": "", "caption": "", "document": None, "photos": [], "reply_to": ""})
                continue
            doc = msg.get("document")
            photo = msg.get("photo") or []
            replied = msg.get("reply_to_message") or {}
            out.append({"update_id": u["update_id"], "chat": chat, "text": normalize_command(msg.get("text") or ""), "caption": msg.get("caption") or "",
                        "callback_id": None, "callback_data": "", "reply_to": replied.get("text") or replied.get("caption") or "",
                        "document": {"file_id": doc["file_id"], "name": doc.get("file_name") or "", "size": int(doc.get("file_size") or 0), "mime": doc.get("mime_type") or ""} if doc else None,
                        "photos": [{"file_id": max(photo, key=lambda x: x.get("file_size") or 0)["file_id"], "size": int(max(photo, key=lambda x: x.get("file_size") or 0).get("file_size") or 0)}] if photo else []})
        return out

    def updates(self, offset=None, timeout=25):
        """New messages as [(update_id, chat_id, text)]. Everything from another chat is skipped and counted in self.ignored."""
        return [(m["update_id"], m["chat"], m["text"]) for m in self.messages(offset, timeout)]

    def download(self, file_id, max_bytes=MAX_FILE):
        """The bytes of a file the owner sent (bots may download up to 20 MB). Raises TelegramError with a plain reason."""
        info = self._call("getFile", {"file_id": file_id}) or {}
        path = info.get("file_path")
        if not path:
            raise TelegramError("Telegram gave no file path (the file may be over the 20 MB bot limit)")
        if int(info.get("file_size") or 0) > max_bytes:
            raise TelegramError("the file is larger than %d MB" % (max_bytes // (1024 * 1024)))
        req = urllib.request.Request("%s/file/bot%s/%s" % (API, self.token, path))
        try:
            with self._open(req, timeout=60) as resp:
                data = resp.read(max_bytes + 1)
        except (urllib.error.URLError, OSError) as err:
            raise TelegramError("the file could not be downloaded (%s)" % type(err).__name__)
        if len(data) > max_bytes:
            raise TelegramError("the file is larger than %d MB" % (max_bytes // (1024 * 1024)))
        return data


def _retry_after(err, body):
    """Seconds Telegram asked us to wait, from the header or the JSON body. None when it did not say."""
    raw = None
    try:
        raw = err.headers.get("Retry-After") if err.headers else None
    except Exception:
        raw = None
    if raw is None:
        try:
            params = (json.loads(body or "{}").get("parameters") or {})
            raw = params.get("retry_after")
        except (ValueError, AttributeError):
            raw = None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


SLASH = re.compile(r"^\s*/([A-Za-z][A-Za-z0-9_]*)(?:@[A-Za-z][A-Za-z0-9_]*)?(?:\s+|$)([\s\S]*)$")


def normalize_command(text):
    """'/yes@bot 1 3' and '/yes 1 3' become 'yes 1 3'. Other text is unchanged."""
    m = SLASH.match(text or "")
    if not m:
        return text or ""
    rest = m.group(2).strip()
    return (m.group(1).lower() + ((" " + rest) if rest else "")).strip()


DRAFT_KINDS = ("post", "news", "thread", "wiki_article", "giveaway", "voice_guide", "alert", "mention_reply")
PREVIEW_CUT = 60


def is_truncated(item):
    """True when the list line cannot show the whole draft."""
    text = (item or {}).get("text") or ""
    return len(text) > PREVIEW_CUT or (item or {}).get("kind") == "wiki_article"


def draft_keyboard(item):
    """Read / Yes / No / Edit for one actionable draft. Questions never get these buttons."""
    n = (item or {}).get("number")
    if not n or (item or {}).get("kind") == "question":
        return None
    row = []
    if is_truncated(item) or not (item or {}).get("text"):
        row.append({"text": "Read %d" % n, "callback_data": "s:%d" % n})
    row += [{"text": "Yes %d" % n, "callback_data": "y:%d" % n},
            {"text": "No %d" % n, "callback_data": "n:%d" % n},
            {"text": "Edit %d" % n, "callback_data": "e:%d" % n}]
    return {"inline_keyboard": [row]}


def item_keyboard(items):
    """Read / Yes / No / Edit for a draft, Answer / Skip for a question. Never Yes/No/Edit on a question or suggestion.
    callback_data stays short (Telegram's limit is 64 bytes)."""
    rows = []
    for it in items or []:
        n = it.get("number")
        if not n:
            continue
        kind = it.get("kind") or "post"
        if kind == "question":
            rows.append([{"text": "Answer %d" % n, "callback_data": "a:%d" % n},
                         {"text": "Skip %d" % n, "callback_data": "n:%d" % n}])
        elif kind in ("suggestion", "suggest"):
            continue
        else:
            one = draft_keyboard(dict(it, kind=kind, number=n))
            if one:
                rows.extend(one["inline_keyboard"])
        if len(rows) >= 30:
            break
    return {"inline_keyboard": rows} if rows else None


def publish_keyboard(draft_id):
    """1-tap Publish to site / Keep as draft for a wiki draft."""
    n = int(draft_id)
    return {"inline_keyboard": [[{"text": "Publish to site", "callback_data": "p:%d" % n},
                                 {"text": "Keep as draft", "callback_data": "d:%d" % n}]]}


def repost_keyboard(tweet_id):
    """1-tap Repost now / Skip for an owner post that tagged Pixin. Tweet ids can be 19 digits."""
    tid = str(tweet_id)
    return {"inline_keyboard": [[{"text": "Repost now", "callback_data": "rt:%s" % tid},
                                 {"text": "Skip", "callback_data": "rk:%s" % tid}]]}


def pick_keyboard(nom_id):
    """1-tap Feature on Dojo Picks / Skip."""
    n = int(nom_id)
    return {"inline_keyboard": [[{"text": "Feature on Dojo Picks", "callback_data": "pf:%d" % n},
                                 {"text": "Skip", "callback_data": "ps:%d" % n}]]}


def event_keyboard(rows):
    """Skip button for each new event alert. Event numbers are not list numbers."""
    keys = []
    for r in rows or []:
        n = r.get("n")
        if n:
            keys.append([{"text": "Skip %d" % n, "callback_data": "k:%d" % n}])
        if len(keys) >= 30:
            break
    return {"inline_keyboard": keys} if keys else None


COMMAND = re.compile(r"^\s*(yes|y|ok|okay|approve|no|n|skip|edit|show|read|note|basic|redo|giveaway|winner|runner-?ups?|voice|posted|list|status|help|run|catchup)\b\s*(.*)$", re.I | re.S)


def parse_reply(text):
    """'yes 1 3' -> ('yes', [1, 3]); 'no 2' -> ('no', [2]); 'edit 2: shorter' -> ('edit', [2], 'shorter'); 'yes all'; 'show 2'; 'note 4: text'; 'giveaway 2026-12-12';
    'list'; 'status'; 'help'. Natural variants: approve 1, skip 1, ok 1, show #2, yes 1: <answer>. A leading /command or /command@botname is accepted.
    Anything else -> ('unknown',)."""
    text = normalize_command(text)
    m = COMMAND.match(text or "")
    if not m:
        return ("unknown",)
    cmd, rest = m.group(1).lower(), m.group(2).strip()
    cmd = {"y": "yes", "ok": "yes", "okay": "yes", "approve": "yes", "n": "no", "skip": "no"}.get(cmd, cmd)
    if cmd == "no" and re.match(r"(?i)^event\b", rest):
        return ("unknown",)
    if cmd == "run":
        return ("run", rest.strip().lower())
    if cmd == "catchup":
        return ("catchup", rest.strip())
    if cmd == "read":
        cmd = "show"
    if cmd == "help":
        return ("help", rest.lower().rstrip("?.! ")) if rest else ("help",)
    if cmd in ("list", "status"):
        return (cmd,)
    if cmd == "show" and re.fullmatch(r"(?i)dropped|skipped", rest):
        return ("showdropped",)
    if cmd == "voice":
        post = re.sub(r"^[:\-]\s*", "", rest).strip()
        return ("voice", post) if post else ("unknown",)
    if cmd == "giveaway":
        if not rest or re.match(r"(?i)^status\s*$", rest):
            return ("giveaway_status",)
        m2 = re.match(r"(?is)^prize\s*[:\-]?\s*(.+)$", rest)
        if m2:
            return ("giveaway_prize", m2.group(1).strip())
        m2 = re.match(r"(?is)^runner[\s-]*ups?(?:\s+prizes?)?\s*[:\-]?\s*(.+)$", rest)
        if m2:
            return ("giveaway_runner", m2.group(1).strip())
        m2 = re.match(r"(?i)^ends?\s*[:\-]?\s*(\d{4}-\d{2}-\d{2})\s*$", rest)
        if m2:
            return ("giveaway_end", m2.group(1))
        if re.match(r"(?i)^post\s*$", rest):
            return ("giveaway_post",)
        if re.match(r"(?i)^winners\s*$", rest):
            return ("giveaway_winners",)
        d = re.search(r"\d{4}-\d{2}-\d{2}", rest)
        return ("giveaway", d.group(0)) if d else ("unknown",)
    if cmd in ("winner", "runnerup", "runnerups", "runner-up", "runner-ups"):
        remove = re.match(r"(?i)^(?:remove|delete|undo)\b\s*(.*)$", rest)
        toks = [t for t in re.split(r"[\s,]+", (remove.group(1) if remove else rest).strip()) if t]
        if not toks or not all(re.fullmatch(r"@?[A-Za-z0-9_]{1,15}", t) for t in toks):
            return ("unknown",)                                         # prose is not a handle list
        if not all(t.startswith("@") for t in toks) and len(toks) > 1:
            return ("unknown",)                                         # several names must each start with @ ("winner won big" is prose)
        handles = [t.lstrip("@") for t in toks]
        if remove:
            return ("winner_remove", handles)
        return ("winner" if cmd == "winner" else "runnerup", handles)
    if cmd == "basic":
        nums = re.fullmatch(r"\d+(?:[\s,]+\d+)*", rest)
        if nums:
            return ("basic", [int(n) for n in re.findall(r"\d+", rest)])
        term = re.sub(r"^[:\-]\s*", "", rest).strip()
        return ("basicterm", term) if term else ("unknown",)
    if cmd == "redo":
        m2 = re.fullmatch(r"#?(\d+)", rest)
        return ("redo", int(m2.group(1))) if m2 else ("unknown",)
    if cmd in ("edit", "note"):
        m2 = re.match(r"^(\d+)\s*[:\-]?\s*(.+)$", rest, re.S)
        return (cmd, [int(m2.group(1))], m2.group(2).strip()) if m2 else ("unknown",)
    if re.match(r"^all\b", rest, re.I):
        return (cmd, "all")
    nums = [int(n) for n in re.findall(r"\d+", rest.replace("#", " "))]
    if not nums:
        return ("unknown",)
    if cmd == "yes":
        leftover = re.sub(r"[#\d\s,]+", " ", rest).strip(" :-")
        if leftover:
            return (cmd, nums, leftover)
    return (cmd, nums)
