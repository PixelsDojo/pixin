"""Client for the Pixels Dojo wiki door (/api/pixin/*). Standard library only.

The ONLY way Pixin reads the wiki and the game data, and the way he writes drafts. Publishing a draft is a separate
door call, used only after the owner taps Publish on Telegram or turns on Auto-publish in /admin/pixin.
The door itself (routes/pixin-door.js in the site repo) still forces new pages to status=draft and refuses status/author
fields on create. This client adds nothing that could weaken those create rules.

Environment (names only; values are never printed, logged or put into an error message):
  PIXIN_WIKI_TOKEN      the door's bearer token (the same value is set on the site service)
  PIXIN_WIKI_BASE_URL   http://<site-service>.railway.internal:<site PORT>  (private network)
                        or https://www.pixelsdojo.xyz  (the public fallback; also the default)
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://www.pixelsdojo.xyz"
USER_AGENT = "pixin-wiki-client/1"
TIMEOUT = 25


class DoorError(Exception):
    """A readable failure. Never contains the token."""

    def __init__(self, message, status=None, problems=None, kind="error", retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after
        self.status = status
        self.problems = problems or []
        self.kind = kind          # error | not_configured | unreachable | unauthorized | refused | rate_limited | warming


def clean_token(raw):
    """Same tolerance as the site: stray spaces/quotes around the value are removed. A leftover "${NAME}" (a variable that
    was not set, passed on as text by the agent) counts as not set."""
    t = (raw or "").strip()
    while len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    return "" if t.startswith("${") else t


def _scrub(text, token):
    text = text or ""
    if token:
        text = text.replace(token, "[token]")
    return re.sub(r"Bearer\s+\S+", "Bearer [token]", text)


class DoorClient:
    def __init__(self, base_url=None, token=None, opener=None, timeout=TIMEOUT, patient=False, sleep=time.sleep):
        # patient: for slow background jobs only (the coverage job). A 429 from the door's per-minute limit is waited out
        # (up to 3 times, at most 65 s each) instead of stopping the job. Chat tools are never patient.
        self.patient = patient
        self._sleep = sleep
        base = (base_url if base_url is not None else os.environ.get("PIXIN_WIKI_BASE_URL") or "").strip()
        self.base = (DEFAULT_BASE if (not base or base.startswith("${")) else base).rstrip("/")
        self.token = clean_token(token if token is not None else os.environ.get("PIXIN_WIKI_TOKEN"))
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen

    # ---- plumbing ----
    def _request(self, method, path, params=None, body=None):
        for wait_round in range(4):
            try:
                return self._request_once(method, path, params, body)
            except DoorError as err:
                if not (self.patient and err.kind == "rate_limited" and method == "GET" and wait_round < 3):
                    raise
                self._sleep(min(max(err.retry_after or 20, 5), 65))

    def _request_once(self, method, path, params=None, body=None):
        if not self.token:
            raise DoorError("The wiki door is not set up: PIXIN_WIKI_TOKEN is missing in this service.", kind="not_configured")
        url = self.base + "/api/pixin" + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        last = None
        for attempt in (1, 2):                       # one retry, only for a connection that never got an answer
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    return self._parse(resp.status, resp.read())
            except urllib.error.HTTPError as err:
                return self._parse(err.code, err.read(), err.headers)
            except (urllib.error.URLError, OSError, TimeoutError) as err:
                last = _scrub(str(getattr(err, "reason", err)), self.token)
        raise DoorError("The wiki door could not be reached at %s (%s)." % (self.base, last), kind="unreachable")

    def _parse(self, status, raw, headers=None):
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            data = {"error": text[:200]}
        if 200 <= status < 300:
            return data
        msg = _scrub(str((data or {}).get("error") or "request failed"), self.token)
        problems = [_scrub(str(p), self.token) for p in ((data or {}).get("problems") or [])][:12]
        if status == 401:
            raise DoorError("The wiki door refused the token (401). Check that PIXIN_WIKI_TOKEN is the same value on both services.", 401, kind="unauthorized")
        if status == 429:
            try:
                wait = int((headers or {}).get("Retry-After") or 0)
            except (TypeError, ValueError):
                wait = 0
            raise DoorError("The wiki door is rate limiting this client (429): %s" % msg, 429, kind="rate_limited", retry_after=wait or None)
        if status == 503:
            raise DoorError("The game data is still starting up (503). Try again in a minute.", 503, kind="warming")
        if status in (400, 403, 404, 405, 409, 413):
            raise DoorError("The wiki door said no (%d): %s" % (status, msg), status, problems, kind="refused")
        raise DoorError("The wiki door failed (%d): %s" % (status, msg), status, problems)

    # ---- the door's calls ----
    def health(self):
        return self._request("GET", "/health")

    def search(self, query="", limit=10, offset=0):
        return self._request("GET", "/wiki/search", {"q": query, "limit": limit, "offset": offset})

    def page(self, slug):
        return self._request("GET", "/wiki/page/" + urllib.parse.quote(str(slug), safe=""))

    def lookup(self, question):
        return self._request("GET", "/game/lookup", {"q": question})

    def llm_probe(self):
        """The website's own language-model probe result (read-only; names and pass/fail only)."""
        return self._request("GET", "/llm/probe")

    def create_draft(self, payload):
        return self._request("POST", "/wiki/drafts", body=payload)

    def list_picks(self):
        """Dojo Picks already on the site. If the route is not live yet, return an empty list."""
        try:
            data = self._request("GET", "/picks")
        except DoorError as err:
            if err.status in (404, 405):
                return {"picks": []}
            raise
        if not isinstance(data, dict):
            return {"picks": []}
        if not isinstance(data.get("picks"), list):
            data = dict(data)
            data["picks"] = []
        return data

    def create_pick(self, tweet_url, tweet_username, tweet_snippet="", language="en", english_summary="",
                    week_number=None, week_dates="", is_winner=True, approved_by="telegram"):
        """Add one Dojo Pick. approved_by is 'telegram' (1-tap) or 'auto'. The site may answer 403 when publishing is off or approval is required."""
        who = approved_by if approved_by in ("telegram", "auto") else "telegram"
        body = {"tweet_url": tweet_url, "tweet_username": tweet_username, "tweet_snippet": tweet_snippet or "",
                "language": language or "en", "english_summary": english_summary or "",
                "week_number": week_number, "week_dates": week_dates or "", "is_winner": bool(is_winner),
                "approved_by": who}
        return self._request("POST", "/picks", body=body)

    def get_settings(self):
        """Publish settings from the site. If the route is not deployed yet, treat publishing as off."""
        try:
            data = self._request("GET", "/settings")
        except DoorError as err:
            if err.status in (404, 405):
                return {"publish_mode": "off"}
            raise
        if not isinstance(data, dict):
            return {"publish_mode": "off"}
        mode = data.get("publish_mode")
        if mode not in ("off", "approval", "auto"):
            data = dict(data)
            data["publish_mode"] = "off"
        return data

    def publish_draft(self, draft_id, approved_by="telegram"):
        """Publish one wiki draft. approved_by is 'telegram' (1-tap) or 'auto' (the site's Auto-publish toggle)."""
        who = approved_by if approved_by in ("telegram", "auto") else "telegram"
        return self._request("POST", "/wiki/drafts/%s/publish" % int(draft_id), body={"approved_by": who})

    def create_suggestion(self, payload):
        """A SUGGESTED edit to an existing page (stored as pending; the owner approves it in /admin/suggestions)."""
        return self._request("POST", "/wiki/suggestions", body=payload)

    def list_suggestions(self):
        return self._request("GET", "/wiki/suggestions")

    def list_drafts(self):
        return self._request("GET", "/wiki/drafts")

    # the owner's transcript inbox (the site's /admin "Send transcript to Pixin" box); nothing here can touch the wiki
    def publish_amas(self, amas):
        return self._request("POST", "/inbox/amas", body={"amas": amas})

    def publish_state(self, key, value):
        """Small facts for the admin page: key is open_questions or creators; value a list."""
        return self._request("POST", "/inbox/state", body={"key": key, "value": value})

    def inbox_pending(self):
        return self._request("GET", "/inbox/pending")

    def upload_image(self, data, mime):
        """One picture for an article draft -> {"url": "/images/pages/pixin-....png"}. The site checks the bytes and names the file."""
        if not self.token:
            raise DoorError("The wiki door is not set up: PIXIN_WIKI_TOKEN is missing in this service.", kind="not_configured")
        req = urllib.request.Request(self.base + "/api/pixin/images", data=data, method="POST",
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": mime, "Accept": "application/json", "User-Agent": USER_AGENT})
        try:
            with self._open(req, timeout=max(self.timeout, 60)) as resp:
                return self._parse(resp.status, resp.read())
        except urllib.error.HTTPError as err:
            return self._parse(err.code, err.read(), err.headers)
        except (urllib.error.URLError, OSError, TimeoutError) as err:
            raise DoorError("The wiki door could not be reached for the picture (%s)." % _scrub(str(getattr(err, "reason", err)), self.token), kind="unreachable")

    def inbox_file(self, file_id, max_bytes=20 * 1024 * 1024):
        """The bytes of a file that came with an inbox item (a Word article, a picture)."""
        if not self.token:
            raise DoorError("The wiki door is not set up: PIXIN_WIKI_TOKEN is missing in this service.", kind="not_configured")
        req = urllib.request.Request(self.base + "/api/pixin/inbox/file/" + str(int(file_id)), method="GET",
                                     headers={"Authorization": "Bearer " + self.token, "User-Agent": USER_AGENT})
        try:
            with self._open(req, timeout=max(self.timeout, 60)) as resp:
                data = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as err:
            raise DoorError("The wiki door could not give the file (%d)." % err.code, err.code, kind="refused" if err.code in (400, 404) else "error")
        except (urllib.error.URLError, OSError, TimeoutError) as err:
            raise DoorError("The wiki door could not be reached for the file (%s)." % _scrub(str(getattr(err, "reason", err)), self.token), kind="unreachable")
        if len(data) > max_bytes:
            raise DoorError("The file is larger than %d MB." % (max_bytes // (1024 * 1024)), kind="refused")
        return data

    def inbox_ack(self, ids):
        return self._request("POST", "/inbox/ack", body={"ids": ids})

    def all_pages(self, page_size=50, cap=2000):
        """Every published page, listed (summary level), following the door's paging."""
        out, offset = [], 0
        while offset < cap:
            res = self.search("", limit=page_size, offset=offset)
            rows = res.get("results") or []
            out.extend(rows)
            offset += len(rows)
            if not rows or offset >= int(res.get("total") or 0):
                break
        return out
