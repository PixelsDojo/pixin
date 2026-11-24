"""Google Drive, ONE job: after the owner approves a post, save its final text as a .txt file in <root folder>/06 Posts/<platform>/.
Standard library only. Variables: GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN, GDRIVE_ROOT_FOLDER_ID. A missing one means Drive is off: nothing runs, nothing is
reported as an error (the doctor says "not set up" in one line).
Safety: it only creates folders and files UNDER the root folder (every call has the root's folder as the parent or a folder made under it); it never deletes, moves, renames or
lists anything else, and it never reads other files' content. No inventory, no housekeeping. Never prints a secret."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
VARS = ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN", "GDRIVE_ROOT_FOLDER_ID")
POSTS_FOLDER = "06 Posts"
TIMEOUT = 25


class DriveError(Exception):
    pass


def configured(env=None):
    env = os.environ if env is None else env
    return all((env.get(v) or "").strip() for v in VARS)


def missing(env=None):
    env = os.environ if env is None else env
    return [v for v in VARS if not (env.get(v) or "").strip()]


def safe_name(text, limit=120):
    """A Drive-safe file name part: no slashes or control characters, single spaces, cut at a word end."""
    t = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", " ", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip(" .")
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].strip(" .") or t[:limit]
    return t or "post"


def file_name(day, platform, topic):
    return "%s %s post - %s.txt" % (day, safe_name(platform, 30), safe_name(topic, 90))


def _q(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


class Drive:
    def __init__(self, env=None, opener=None, sleep=time.sleep):
        self.env = os.environ if env is None else env
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep
        self._token = None
        self._until = 0.0
        self.root = (self.env.get("GDRIVE_ROOT_FOLDER_ID") or "").strip()

    def _scrub(self, text):
        for v in VARS:
            val = (self.env.get(v) or "").strip()
            if val and len(val) > 5:
                text = text.replace(val, "[" + v + "]")
        if self._token:
            text = text.replace(self._token, "[token]")
        return text

    def _call(self, req, what):
        for attempt in (1, 2):
            try:
                with self.opener(req, timeout=TIMEOUT) as resp:
                    return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace") or "{}")
            except urllib.error.HTTPError as err:
                detail = self._scrub(err.read(300).decode("utf-8", "replace"))
                if err.code in (429, 500, 502, 503, 504) and attempt == 1:
                    self.sleep(3)
                    continue
                raise DriveError("%s: HTTP %d %s" % (what, err.code, " ".join(detail.split())[:160]))
            except (urllib.error.URLError, OSError, ValueError) as err:
                if attempt == 1:
                    self.sleep(3)
                    continue
                raise DriveError("%s: %s" % (what, self._scrub(type(err).__name__ + " " + str(err))[:120]))

    def token(self):
        if self._token and time.time() < self._until:
            return self._token
        body = urllib.parse.urlencode({"client_id": self.env["GDRIVE_CLIENT_ID"].strip(), "client_secret": self.env["GDRIVE_CLIENT_SECRET"].strip(),
                                       "refresh_token": self.env["GDRIVE_REFRESH_TOKEN"].strip(), "grant_type": "refresh_token"}).encode()
        req = urllib.request.Request(TOKEN_URL, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
        res = self._call(req, "Google sign-in")
        if not res.get("access_token"):
            raise DriveError("Google sign-in: no access token in the answer")
        self._token = res["access_token"]
        self._until = time.time() + max(60, int(res.get("expires_in") or 3000) - 120)
        return self._token

    def _api(self, method, url, body=None, headers=None, what="Drive"):
        h = {"Authorization": "Bearer " + self.token()}
        h.update(headers or {})
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        return self._call(req, what)

    def folder(self, parent_id, name):
        """The id of the folder `name` directly under `parent_id` (created when it is missing). Only ever looks inside folders under the root."""
        q = "'%s' in parents and name = '%s' and mimeType = '%s' and trashed = false" % (_q(parent_id), _q(name), FOLDER_MIME)
        res = self._api("GET", API + "/files?" + urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": 5, "spaces": "drive"}), what="Drive folder lookup")
        files = res.get("files") or []
        if files:
            return files[0]["id"]
        made = self._api("POST", API + "/files?fields=id", body=json.dumps({"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}).encode(),
                         headers={"Content-Type": "application/json"}, what="Drive folder create")
        if not made.get("id"):
            raise DriveError("Drive folder create: no id in the answer")
        return made["id"]

    def has_file(self, folder_id, name):
        q = "'%s' in parents and name = '%s' and trashed = false" % (_q(folder_id), _q(name))
        res = self._api("GET", API + "/files?" + urllib.parse.urlencode({"q": q, "fields": "files(id)", "pageSize": 1}), what="Drive file lookup")
        return bool(res.get("files"))

    def save_post(self, day, platform, topic, text):
        """-> the saved file's name. Creates 06 Posts and the platform folder when missing; a file with the same name is left alone (no duplicates, nothing overwritten)."""
        if not self.root:
            raise DriveError("GDRIVE_ROOT_FOLDER_ID is not set")
        posts = self.folder(self.root, POSTS_FOLDER)
        target = self.folder(posts, safe_name(platform, 30))
        name = file_name(day, platform, topic)
        if self.has_file(target, name):
            return name
        boundary = "pixin" + str(int(time.time() * 1000))
        meta = json.dumps({"name": name, "parents": [target], "mimeType": "text/plain"})
        body = ("--%s\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n%s\r\n--%s\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n%s\r\n--%s--" % (boundary, meta, boundary, str(text).strip() + "\n", boundary)).encode("utf-8")
        res = self._api("POST", UPLOAD + "?uploadType=multipart&fields=id", body=body, headers={"Content-Type": "multipart/related; boundary=" + boundary}, what="Drive upload")
        if not res.get("id"):
            raise DriveError("Drive upload: no id in the answer")
        return name


def save_approved(item, day, log=print, drive=None, store=None):
    """Called after the owner approves a post. Never raises, never blocks the approval. -> the file name, or None (Drive off, nothing to save, or it failed: then the reason is in the log
    and in the doctor's line)."""
    if not configured():
        return None
    if item.get("kind") not in ("post", "news", "thread", "wiki_article") or not (item.get("text") or "").strip():
        return None
    key = str(item.get("id"))
    if store is not None and store.seen("drive", key):
        return None
    try:
        name = (drive or Drive()).save_post(day, item.get("platform") or "Post", item.get("topic") or item.get("kind") or "post", item["text"])
        if store is not None:
            store.mark_seen("drive", key)
            store.put("drive_last", json.dumps({"ok": True, "at": time.strftime("%Y-%m-%d %H:%M", time.gmtime()), "name": name}))
        log("drive: saved %s" % name)
        return name
    except Exception as err:
        why = str(err)[:200]
        log("drive: could not save item %s: %s" % (key, why))
        if store is not None:
            store.put("drive_last", json.dumps({"ok": False, "at": time.strftime("%Y-%m-%d %H:%M", time.gmtime()), "why": why}))
        return None
