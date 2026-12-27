"""Fetch active creator codes from the Pixels Dojo site. Standard library only.

GET <PIXELSDOJO_SITE_URL>/api/pixin/creator-codes
Default site: https://www.pixelsdojo.xyz

Handles are stored without @ and in lowercase. A short in-memory cache avoids repeat fetches.
If the site is unreachable, or the route is not live yet (404), this returns an empty map.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

from door_client import clean_token

DEFAULT_SITE = "https://www.pixelsdojo.xyz"
PATH = "/api/pixin/creator-codes"
CACHE_TTL = 600
TIMEOUT = 12
USER_AGENT = "pixin-creator-codes/1"

_cache = {"at": 0.0, "url": "", "codes": None}


def site_url(env=None):
    env = os.environ if env is None else env
    raw = (env.get("PIXELSDOJO_SITE_URL") or env.get("PIXIN_WIKI_BASE_URL") or "").strip()
    if not raw or raw.startswith("${"):
        raw = DEFAULT_SITE
    return raw.rstrip("/")


def codes_url(env=None):
    return site_url(env) + PATH


def normalize_handle(handle):
    """'@Handle' -> 'handle'. Empty or invalid -> ''."""
    h = str(handle or "").strip()
    if h.startswith("@"):
        h = h[1:]
    h = h.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{1,15}", h):
        return ""
    return h


def clear_cache():
    _cache["at"] = 0.0
    _cache["url"] = ""
    _cache["codes"] = None


def _row_handle(row):
    if not isinstance(row, dict):
        return ""
    for key in ("handle", "username", "x_handle", "twitter", "user", "name"):
        got = normalize_handle(row.get(key))
        if got:
            return got
    return ""


def _row_code(row):
    if not isinstance(row, dict):
        return ""
    for key in ("code", "creator_code", "creatorCode", "support_code", "value"):
        val = str(row.get(key) or "").strip()
        if val:
            return val
    return ""


def _active(row):
    if not isinstance(row, dict):
        return True
    if "active" in row:
        return bool(row.get("active"))
    status = str(row.get("status") or "").strip().lower()
    if status in ("inactive", "disabled", "off", "expired"):
        return False
    return True


def parse_codes(data):
    """Any common JSON shape -> {handle: code} with normalised handles."""
    out = {}
    if isinstance(data, dict):
        rows = None
        for key in ("codes", "creator_codes", "creatorCodes", "creators", "items", "data", "results"):
            if isinstance(data.get(key), list):
                rows = data.get(key)
                break
        if rows is None:
            for handle, val in data.items():
                if handle in ("ok", "error", "count", "updated"):
                    continue
                h = normalize_handle(handle)
                if not h:
                    continue
                if isinstance(val, dict):
                    if not _active(val):
                        continue
                    code = _row_code(val)
                else:
                    code = str(val or "").strip()
                if code:
                    out[h] = code
            return out
        data = rows
    if isinstance(data, list):
        for row in data:
            if isinstance(row, str):
                continue
            if not _active(row):
                continue
            h, code = _row_handle(row), _row_code(row)
            if h and code:
                out[h] = code
    return out


def fetch_codes(opener=None, env=None, now=None, ttl=None, force=False):
    """-> {handle: code}. Never raises. Cached in memory for a short time."""
    url = codes_url(env)
    now = time.time() if now is None else now
    ttl = CACHE_TTL if ttl is None else ttl
    if (not force and _cache["codes"] is not None and _cache["url"] == url
            and (now - _cache["at"]) < ttl):
        return dict(_cache["codes"])
    opener = opener or urllib.request.urlopen
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    env_map = os.environ if env is None else env
    token = clean_token(env_map.get("PIXIN_WIKI_TOKEN"))
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, method="GET", headers=headers)
    codes = {}
    try:
        with opener(req, timeout=TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read()
        if status == 404:
            codes = {}
        elif 200 <= int(status) < 300:
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            try:
                codes = parse_codes(json.loads(text) if text.strip() else {})
            except ValueError:
                codes = {}
        else:
            codes = {}
    except urllib.error.HTTPError as err:
        codes = {}
        if err.code not in (404, 405, 501):
            codes = {}
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        codes = {}
    _cache["at"] = now
    _cache["url"] = url
    _cache["codes"] = dict(codes)
    return dict(codes)


def code_for(handle, codes=None, **kwargs):
    table = codes if codes is not None else fetch_codes(**kwargs)
    return (table or {}).get(normalize_handle(handle), "")
