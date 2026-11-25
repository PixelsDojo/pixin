"""A small Telegram bot for the daily approval list (own bot, own token; Hermes' built-in Telegram stays OFF). Standard library only.
Only the owner's chat is answered: every update from any other chat is ignored (and counted, never answered). The token is never printed."""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("PIXIN_TELEGRAM_API", "https://api.telegram.org").rstrip("/")
MAX_FILE = 20 * 1024 * 1024      # what a bot may download
LIMIT = 3900            # Telegram's message limit is 4096 characters


class TelegramError(Exception):
    pass


def configured():
    return bool((os.environ.get("PIXIN_TELEGRAM_BOT_TOKEN") or "").strip() and (os.environ.get("PIXIN_TELEGRAM_CHAT_ID") or "").strip())


class Bot:
    def __init__(self, token=None, chat_id=None, opener=None):
        self.token = (token if token is not None else os.environ.get("PIXIN_TELEGRAM_BOT_TOKEN") or "").strip()
        self.chat_id = str((chat_id if chat_id is not None else os.environ.get("PIXIN_TELEGRAM_CHAT_ID") or "")).strip()
        self._open = opener or urllib.request.urlopen

    def _call(self, method, params, timeout=30):
        url = "%s/bot%s/%s" % (API, self.token, method)
        data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        try:
            with self._open(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as err:
            raise TelegramError("Telegram answered HTTP %s for %s" % (err.code, method))
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise TelegramError("Telegram is not reachable (%s)" % type(err).__name__)
        if not body.get("ok"):
            raise TelegramError("Telegram refused %s: %s" % (method, str(body.get("description"))[:120]))
        return body.get("result")

    def send(self, text):
        """Sends text to the owner's chat, split in parts under Telegram's limit at line ends. Returns the number of messages."""
        parts, cur = [], ""
        for line in text.split("\n"):
            if len(cur) + len(line) + 1 > LIMIT and cur:
                parts.append(cur)
                cur = ""
            while len(line) > LIMIT:
                parts.append(line[:LIMIT])
                line = line[LIMIT:]
            cur += line + "\n"
        if cur.strip():
            parts.append(cur)
        for p in parts:
            self._call("sendMessage", {"chat_id": self.chat_id, "text": p.rstrip("\n"), "disable_web_page_preview": "true"})
        return len(parts)

    def messages(self, offset=None, timeout=25):
        """New messages from the owner's chat as dicts: {update_id, chat (None for a stranger), text, caption, document, photos}. A stranger's message has no content
        and is only counted in self.ignored. document: {file_id, name, size, mime} or None; photos: [{file_id, size}] (the largest size of each photo)."""
        res = self._call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": json.dumps(["message"])}, timeout=timeout + 15) or []
        out = []
        self.ignored = getattr(self, "ignored", 0)
        for u in res:
            msg = u.get("message") or {}
            chat = str((msg.get("chat") or {}).get("id", ""))
            if chat != self.chat_id:
                self.ignored += 1
                out.append({"update_id": u["update_id"], "chat": None, "text": "", "caption": "", "document": None, "photos": []})
                continue
            doc = msg.get("document")
            photo = msg.get("photo") or []
            out.append({"update_id": u["update_id"], "chat": chat, "text": msg.get("text") or "", "caption": msg.get("caption") or "",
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


COMMAND = re.compile(r"^\s*(yes|y|no|n|edit|show|note|basic|redo|giveaway|winner|runner-?ups?|voice|posted|list|status|help|run)\b\s*(.*)$", re.I | re.S)


def parse_reply(text):
    """'yes 1 3' -> ('yes', [1, 3]); 'no 2' -> ('no', [2]); 'edit 2: shorter' -> ('edit', [2], 'shorter'); 'yes all'; 'show 2'; 'note 4: text'; 'giveaway 2026-12-12';
    'list'; 'status'; 'help'. Anything else -> ('unknown',)."""
    m = COMMAND.match(text or "")
    if not m:
        return ("unknown",)
    cmd, rest = m.group(1).lower(), m.group(2).strip()
    cmd = {"y": "yes", "n": "no"}.get(cmd, cmd)
    if cmd == "run":
        return ("run", rest.strip().lower())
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
    nums = [int(n) for n in re.findall(r"\d+", rest)]
    return (cmd, nums) if nums else ("unknown",)
