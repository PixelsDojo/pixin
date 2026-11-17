"""A small Telegram bot for the daily approval list (own bot, own token; Hermes' built-in Telegram stays OFF). Standard library only.
Only the owner's chat is answered: every update from any other chat is ignored (and counted, never answered). The token is never printed."""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("PIXIN_TELEGRAM_API", "https://api.telegram.org").rstrip("/")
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

    def updates(self, offset=None, timeout=25):
        """New messages as [(update_id, chat_id, text)]. Everything from another chat is skipped and counted in self.ignored."""
        res = self._call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": json.dumps(["message"])}, timeout=timeout + 15) or []
        out = []
        self.ignored = getattr(self, "ignored", 0)
        for u in res:
            msg = u.get("message") or {}
            chat = str((msg.get("chat") or {}).get("id", ""))
            if chat != self.chat_id:
                self.ignored += 1
                out.append((u["update_id"], None, None))
                continue
            out.append((u["update_id"], chat, msg.get("text") or ""))
        return out


COMMAND = re.compile(r"^\s*(yes|y|no|n|edit|show|note|basic|giveaway|voice|list|status|help)\b\s*(.*)$", re.I | re.S)


def parse_reply(text):
    """'yes 1 3' -> ('yes', [1, 3]); 'no 2' -> ('no', [2]); 'edit 2: shorter' -> ('edit', [2], 'shorter'); 'yes all'; 'show 2'; 'note 4: text'; 'giveaway 2026-12-12';
    'list'; 'status'; 'help'. Anything else -> ('unknown',)."""
    m = COMMAND.match(text or "")
    if not m:
        return ("unknown",)
    cmd, rest = m.group(1).lower(), m.group(2).strip()
    cmd = {"y": "yes", "n": "no"}.get(cmd, cmd)
    if cmd in ("list", "status", "help"):
        return (cmd,)
    if cmd == "voice":
        post = re.sub(r"^[:\-]\s*", "", rest).strip()
        return ("voice", post) if post else ("unknown",)
    if cmd == "giveaway":
        d = re.search(r"\d{4}-\d{2}-\d{2}", rest)
        return ("giveaway", d.group(0)) if d else ("unknown",)
    if cmd == "basic":
        nums = re.fullmatch(r"\d+(?:[\s,]+\d+)*", rest)
        if nums:
            return ("basic", [int(n) for n in re.findall(r"\d+", rest)])
        term = re.sub(r"^[:\-]\s*", "", rest).strip()
        return ("basicterm", term) if term else ("unknown",)
    if cmd in ("edit", "note"):
        m2 = re.match(r"^(\d+)\s*[:\-]?\s*(.+)$", rest, re.S)
        return (cmd, [int(m2.group(1))], m2.group(2).strip()) if m2 else ("unknown",)
    if re.match(r"^all\b", rest, re.I):
        return (cmd, "all")
    nums = [int(n) for n in re.findall(r"\d+", rest)]
    return (cmd, nums) if nums else ("unknown",)
