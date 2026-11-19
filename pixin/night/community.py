"""community.pixels.xyz: can Pixin READ the request boards from this server (Railway)? There is no API, so this only fetches the site's own public pages the way a
browser does, politely: it says who it is (User-Agent), obeys robots.txt, makes at most MAX_REQUESTS requests one after the other with a pause, and stores nothing but one
verdict line in the tracker. Run it with PIXIN_RUN_ONCE=community_test; the whole result goes to the deploy log. Standard library only.

What it reports: what the site answered (status, redirects, who serves it, a Cloudflare / login challenge), whether the HTML holds real text or is only an empty shell
that a browser fills in with JavaScript (then it looks for data embedded in the page), which links look like request / idea / feedback boards, and for those boards the
titles it could read. The verdict is one of: yes (items readable), partial (the page answers but no items could be read), no (blocked or empty). The Saturday
"community board requests" round-up is built only after a 'yes' on the real server."""
import html as html_mod
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

BASE = os.environ.get("PIXIN_COMMUNITY_URL", "https://community.pixels.xyz").rstrip("/")
UA = "Mozilla/5.0 (compatible; PixinBot/1.0; +https://www.pixelsdojo.xyz)"            # honest: the site's owners can see who reads their pages
BOT_NAME = "PixinBot"
TIMEOUT = 25
MAX_BYTES = 3 * 1024 * 1024
MAX_REQUESTS = int(os.environ.get("PIXIN_COMMUNITY_MAX_REQUESTS", "8") or 8)         # robots.txt and the home page included
PAUSE = float(os.environ.get("PIXIN_COMMUNITY_PAUSE", "1.5") or 1.5)               # seconds between requests
BOARD_WORDS = re.compile(r"request|idea|feedback|suggest|vote|roadmap|feature|board|wish|proposal|improve", re.I)
CHALLENGE = re.compile(r"just a moment|cf-chl|attention required|checking your browser|enable javascript and cookies|captcha|are you a robot|access denied", re.I)
SHELL = re.compile(r"""id=["'](?:root|app|__next|__nuxt)["']|__NEXT_DATA__|window\.__[A-Z_]+__\s*=|<noscript>[^<]*(?:enable|requires?)[^<]*javascript""", re.I)
PLATFORMS = (("discourse", r"discourse"), ("canny", r"canny\.io|canny-"), ("featurebase", r"featurebase"), ("nolt", r"nolt\.io"), ("upvoty", r"upvoty"),
             ("productboard", r"productboard"), ("circle", r"circle\.so"), ("discord widget", r"discord(?:app)?\.com/widget"), ("next.js", r"__NEXT_DATA__"), ("nuxt", r"__NUXT__"))


class Page:
    """One fetched page: status, final address, headers, text."""

    def __init__(self, url, status, final, headers, body, error=""):
        self.url, self.status, self.final, self.headers, self.body, self.error = url, status, final, headers, body, error


def get(url, opener=None):
    """One GET. Never raises: a network problem becomes Page(status=0, error=...)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=TIMEOUT) as resp:
            return Page(url, resp.status, resp.geturl(), {k.lower(): v for k, v in resp.headers.items()}, resp.read(MAX_BYTES).decode("utf-8", "replace"))
    except urllib.error.HTTPError as err:
        try:
            body = err.read(200000).decode("utf-8", "replace")
        except Exception:
            body = ""
        return Page(url, err.code, url, {k.lower(): v for k, v in (err.headers or {}).items()}, body)
    except Exception as err:
        return Page(url, 0, url, {}, "", "%s: %s" % (type(err).__name__, str(err)[:120]))


class Scan(HTMLParser):
    """What matters in a page: title, headings, links with their text, the visible text, embedded JSON and scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.headings, self.links, self.json_blobs, self.scripts, self.generator = "", [], [], [], 0, ""
        self.text = []
        self._skip, self._tag, self._buf, self._href, self._link_buf, self._script_type, self._script = 0, None, [], None, [], "", []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript"):
            self._skip += 1
            if tag == "script":
                self.scripts += 1
                self._script_type, self._script = (a.get("type") or "").lower(), []
        if tag == "meta" and (a.get("name") or "").lower() == "generator":
            self.generator = a.get("content") or ""
        if tag in ("title", "h1", "h2", "h3"):
            self._tag, self._buf = tag, []
        if tag == "a" and a.get("href"):
            self._href, self._link_buf = a["href"], []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
            if tag == "script" and ("json" in self._script_type or "__NEXT_DATA__" in "".join(self._script)[:40]):
                self.json_blobs.append("".join(self._script))
        if tag == self._tag:
            t = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if t:
                if tag == "title":
                    self.title = t
                else:
                    self.headings.append(t)
            self._tag = None
        if tag == "a" and self._href is not None:
            self.links.append((self._href, re.sub(r"\s+", " ", "".join(self._link_buf)).strip()))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            self._script.append(data)
            return
        if self._tag:
            self._buf.append(data)
        if self._href is not None:
            self._link_buf.append(data)
        if data.strip() and self._tag != "title":                               # the title is not part of what a visitor reads on the page
            self.text.append(data.strip())


def scan(body):
    s = Scan()
    try:
        s.feed(body or "")
        s.close()
    except Exception:
        pass
    return s


def visible_chars(s):
    return len(" ".join(s.text))


def platform_of(body):
    return [name for name, rx in PLATFORMS if re.search(rx, body or "", re.I)]


def challenge_of(page):
    """Why the page is a wall and not content: a Cloudflare / bot challenge, a login wall, a plain refusal. '' when it is not one."""
    server = (page.headers.get("server") or "").lower()
    cf = "cloudflare" in server or "cf-ray" in page.headers
    if page.status in (401, 403, 429, 503) or (page.status == 200 and CHALLENGE.search(page.body[:6000] or "") and len(page.body) < 30000):
        kind = "a Cloudflare challenge" if cf else "a refusal"
        if page.status == 429:
            kind = "rate limiting (too many requests)"
        if page.status == 401:
            kind = "a login wall"
        return "HTTP %s: %s%s" % (page.status, kind, " (the site is behind Cloudflare and treats this server as a bot)" if cf and page.status in (403, 503) else "")
    return ""


def embedded_titles(blobs, limit=40):
    """Titles found in JSON that the page carries inside itself (Next.js and similar): every object with a "title" (or "name") text, in order, de-duplicated."""
    found, seen = [], set()

    def walk(node, depth=0):
        if depth > 12 or len(found) >= limit:
            return
        if isinstance(node, dict):
            t = node.get("title") or node.get("name")
            if isinstance(t, str) and 8 <= len(t) <= 160 and t not in seen and (node.get("votes") is not None or node.get("upvotes") is not None or node.get("id") is not None or node.get("slug")):
                seen.add(t)
                found.append(t)
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                walk(v, depth + 1)
    for b in blobs:
        try:
            walk(json.loads(b))
        except (ValueError, RecursionError):
            continue
    return found


def board_links(base, s):
    """Same-site links whose address or text looks like a request / idea / feedback board, most promising first. -> [(url, text)]"""
    host = urllib.parse.urlparse(base).netloc
    out, seen = [], set()
    for href, text in s.links:
        u = urllib.parse.urljoin(base + "/", html_mod.unescape(href).strip())
        p = urllib.parse.urlparse(u)
        if p.netloc != host or p.scheme not in ("http", "https") or u.split("#")[0] in seen or re.search(r"\.(png|jpe?g|gif|svg|css|js|ico|pdf)$", p.path, re.I):
            continue
        if BOARD_WORDS.search(p.path) or BOARD_WORDS.search(text or ""):
            seen.add(u.split("#")[0])
            out.append((u.split("#")[0], text[:60]))
    out.sort(key=lambda x: (0 if re.search(r"request|idea|feedback|suggest", x[0] + " " + x[1], re.I) else 1))
    return out


def post_titles(s, limit=25):
    """Candidate request titles from a board page: link texts and headings that read like a sentence (not menu words), de-duplicated, in page order."""
    cands, seen = [], set()
    for text in [t for _, t in s.links] + s.headings:
        t = re.sub(r"\s+", " ", text or "").strip()
        if 12 <= len(t) <= 160 and len(t.split()) >= 3 and t.lower() not in seen:
            seen.add(t.lower())
            cands.append(t)
        if len(cands) >= limit:
            break
    return cands


def probe(base=None, say=print, opener=None, sleep=time.sleep, max_requests=None, pause=None):
    """The whole test. -> {"verdict": "yes"|"partial"|"no", "why": text, "items": [titles], "boards": [urls]}. Everything it sees goes to `say`."""
    base = (base or BASE).rstrip("/")
    budget = max_requests or MAX_REQUESTS
    gap = PAUSE if pause is None else pause
    used = [0]

    def fetch(url):
        if used[0] >= budget:
            return None
        if used[0]:
            sleep(gap)
        used[0] += 1
        pg = get(url, opener)
        redir = "" if pg.final.rstrip("/") == url.rstrip("/") else " -> redirected to %s" % pg.final
        say("  GET %s -> %s%s (%d bytes, %s)%s" % (url, pg.status or "no answer", redir, len(pg.body), pg.headers.get("content-type", "?"), (" " + pg.error) if pg.error else ""))
        return pg
    say("community test: %s (User-Agent: %s; at most %d requests, %.1f s apart; robots.txt obeyed; nothing is saved but the verdict)" % (base, UA, budget, gap))
    rp = urllib.robotparser.RobotFileParser()
    rob = fetch(base + "/robots.txt")
    if rob and rob.status == 200 and "<html" not in rob.body[:300].lower():
        rp.parse(rob.body.splitlines())
        dis = [l.strip() for l in rob.body.splitlines() if l.strip().lower().startswith(("disallow", "user-agent", "crawl-delay"))][:12]
        say("  robots.txt: %s" % (" | ".join(dis) or "no rules"))
    else:
        rp.parse([])
        say("  robots.txt: none usable (status %s): nothing is disallowed, but Pixin still reads only a few pages" % (rob.status if rob else "?"))

    def allowed(url):
        return rp.can_fetch(BOT_NAME, url) and rp.can_fetch("*", url)
    if not allowed(base + "/"):
        say("  robots.txt does NOT allow reading the home page: stopping (Pixin respects it)")
        return {"verdict": "no", "why": "robots.txt forbids it", "items": [], "boards": []}
    home = fetch(base + "/")
    if not home or home.status == 0:
        return {"verdict": "no", "why": "the site did not answer (%s)" % (home.error if home else "no request made"), "items": [], "boards": []}
    wall = challenge_of(home)
    srv = home.headers.get("server", "?")
    say("  served by: %s%s" % (srv, " (Cloudflare)" if "cloudflare" in srv.lower() or "cf-ray" in home.headers else ""))
    if wall:
        say("  BLOCKED: %s" % wall)
        return {"verdict": "no", "why": wall, "items": [], "boards": []}
    s = scan(home.body)
    say("  home page: title \"%s\"; %d visible characters, %d links, %d scripts, %d embedded JSON blocks%s" % (
        s.title[:80], visible_chars(s), len(s.links), s.scripts, len(s.json_blobs), ("; generator: " + s.generator[:40]) if s.generator else ""))
    plat = platform_of(home.body)
    if plat:
        say("  looks like: %s" % ", ".join(plat))
    empty_shell = visible_chars(s) < 400 and bool(SHELL.search(home.body))
    if empty_shell:
        say("  the page is mostly an EMPTY SHELL filled in by JavaScript (a plain fetch sees little text)")
    items = embedded_titles(s.json_blobs)
    if items:
        say("  titles found in data embedded in the home page: %d" % len(items))
    boards = [(u, t) for u, t in board_links(base, s) if allowed(u)]
    say("  links that look like request / idea / feedback boards: %d%s" % (len(boards), "".join("\n    - %s  \"%s\"" % (u, t) for u, t in boards[:10])))
    for u, t in boards[:max(0, budget - used[0])]:
        pg = fetch(u)
        if not pg or pg.status != 200:
            if pg and challenge_of(pg):
                say("    blocked here: %s" % challenge_of(pg))
            continue
        bs = scan(pg.body)
        titles = embedded_titles(bs.json_blobs) + post_titles(bs)
        say("    %s: %d visible characters, %d embedded JSON blocks, %d candidate titles" % (u, visible_chars(bs), len(bs.json_blobs), len(titles)))
        if platform_of(pg.body):
            say("      looks like: %s" % ", ".join(platform_of(pg.body)))
        for t in titles[:12]:
            say("      * %s" % t)
        if len(titles) > len(items):
            items = titles
    if len(items) >= 3:
        return {"verdict": "yes", "why": "%d request-like titles could be read from the public pages" % len(items), "items": items, "boards": [u for u, _ in boards]}
    why = "the pages answer, but no request titles could be read" + (" (JavaScript-rendered shell)" if empty_shell else "") + (" (no board link found on the home page)" if not boards else "")
    return {"verdict": "partial", "why": why, "items": items, "boards": [u for u, _ in boards]}
