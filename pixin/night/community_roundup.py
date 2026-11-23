"""The community requests round-up (P3a-2, release 6): what Pixels players ask for most on the community hub (community.pixels.xyz), as an X thread, a Facebook post and an
evergreen page on the site (pixelsdojo.xyz/community-requests). Standard library only.

DATA: the hub's own public read-only endpoint (no login, no key; the hub's page calls it for every visitor), on round-up Saturdays ONLY: robots.txt, then up to 3 requests, 1.5 s
apart: view=hot (the open requests, by activity), view=progress and view=funded. Nothing on other days. Each data request is counted in the tracker BEFORE it is made
(cap 3 a day), so a restart or a failed step can never call again. If the data cannot be read, the hints post runs instead and a one-line note says why.
PRIVACY: who wrote a request is never read, shown, quoted or stored. Only title, votes, comments, created date, category, a cleaned short excerpt (no @handles, no links) and the
SCALAR bounty status and stage count are read (the nested bounty / stage objects name people, so nothing else is taken from them).
WORDING: code decides what is "moved to in progress / funded" (an id that is in the view now and was not in the last round-up's snapshot). The very first round-up has no
baseline, so it only says "in progress now", never "moved". No amounts (the hub's PIXEL funding figures are never used), nothing the team has not said, no promises.
APPROVAL: the thread and the Facebook post are two items in the 04:30 list. Approving EITHER one first pushes the approved snapshot to the site page through the wiki door
(the thread links to that page); if the door refuses, the item is NOT approved. Only then the snapshot (for "moved" next time) and the featured ids are saved."""
import datetime
import json
import re
import time
import urllib.robotparser

from . import calendar, community, llm, rules, writer

PAGE_URL = "https://www.pixelsdojo.xyz/community-requests"
STATE_KEY = "community_requests"
VIEWS = ("hot", "progress", "funded")
API_CAP_PER_DAY = 3                         # data requests per day (and none on a day that is not a round-up Saturday)
TOP_THREAD, TOP_PAGE = 3, 5
NEW_THREAD, NEW_PAGE, MIN_NEW_VOTES = 2, 5, 2
MOVED_THREAD, MOVED_PAGE = 2, 5
FEATURED_ROUNDUPS = 2                       # a request featured in the last two round-ups is not featured again
MIN_TOP = 3                                 # fewer usable requests than this: no round-up, the hints post runs instead
EXCERPT_MAX = 200
STATE_META = "community_snapshot"           # {"day", "progress": [ids], "funded": [ids], "bounty": [ids]}: ids only, no names
FEATURED_META = "community_featured"        # {"<id>": "YYYY-MM-DD"}


def view_path(view):
    return "/v1/feature-requests?view=%s&status=open" % view


# ---- what is read from the hub ----
def clean_text(text):
    """Request text with every @handle and link taken out (the checker passes anything that is in the FACTS, so they must never get in)."""
    t = re.sub(r"https?://\S+|www\.\S+", " ", str(text or ""))
    t = re.sub(r"@\w+", " ", t)
    t = re.sub(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def first_sentence(text, limit=EXCERPT_MAX):
    """The first sentence of a request's text, never cut in the middle of a word: a text longer than the limit is cut at a word end and ends with an ellipsis; a text that has no sentence end and
    stops in the middle of a word (the hub shortens its excerpts itself: "... specializ") loses that last partial word and ends with an ellipsis."""
    t = clean_text(text)
    m = re.match(r"(.{20,}?[.!?])(\s|$)", t)
    s = m.group(1) if m else t
    if len(s) > limit:
        cut = s[:limit]
        s = (cut[:cut.rfind(" ")] if " " in cut and not s[limit].isspace() else cut).rstrip(" ,;:-") + "\u2026"
    elif not m and len(s) >= 30 and s[-1].isalnum() and " " in s:
        s = s[:s.rfind(" ")].rstrip(" ,;:-") + "\u2026"
    return s


# Money / token talk: a request about the PIXEL token, buying or swapping it, prices, staking, yields ... is left out EVERYWHERE (thread, Facebook, page). The bare word PIXEL (singular, the
# token) counts; "Pixels" (the game) does not. Commerce words like "buying" alone do not (a request to preview decorations before buying is about the game, not about money).
_MONEY_WORDS = re.compile(r"\$\s*\w+|\bpixels? (?:token|coin|price|supply|burn|staking|emission|tax|fee)s?\b|\btokenomics\b|\btokens?\b|\bstak(?:e|es|ed|ing)\b|\bswap(?:s|ped|ping)?\b|\bliquidity\b|"
                         r"\bairdrops?\b|\bprices?\b|\bpric(?:ed|ing)\b|\binvest\w*|\b(?:token|nft|pixel|coin)s?\s+burn\w*|\bburn\w*\s+(?:the |of |some |all |more )?(?:token|nft|pixel|coin)s?\b|\bwithdraw\w*|\bdeposit\w*|\bcrypto\w*|\bfiat\b|\busd[ct]?\b|\bdollars?\b|\bcash\b|\brevenue\b|"
                         r"\bprofit\w*|\bapr\b|\bapy\b|\broi\b|\byields?\b|\bmarket ?cap\b|\bwallets?\b|\bgas fees?\b", re.I)
_MONEY_TOKEN = re.compile(r"\bvPIXEL\b|\bPIXEL\b")            # the token, in capitals (case-sensitive): "Pixel Waifu" and "an ingame pixel" are the game


class _Money:
    """MONEY_TOPIC.search(text): the words above (any case) or the PIXEL token written in capitals. The words 'pixel' and 'Pixels' alone are the game and never match."""
    @staticmethod
    def search(text):
        return _MONEY_WORDS.search(text or "") or _MONEY_TOKEN.search(text or "")


MONEY_TOPIC = _Money()
# Beginner material never goes into the facts of a post (the audience is mid to advanced players).
BEGINNER = re.compile(r"\bstarter\b|\bbeginners?\b|\bnew (?:players?|farmers?|users?)\b|\bnewbies?\b|\bfirst[- ](?:day|time|steps?|hour|quests?)\b|\btutorials?\b|\bget(?:ting)? started\b|\bwelcome\b|\bday one\b|\bnoob\b|\bstarting out\b", re.I)


def sanitize(rec):
    """One request -> the few fields that are used. community.sanitize keeps title/votes/comments/dates/category/status; the excerpt is cleaned (and blanked if it talks about money or is beginner
    material); bounty and stages are reduced to a scalar status and a count (the objects themselves name people). -> dict or None."""
    base = community.sanitize(rec)
    if not base or not base.get("id"):
        return None
    base["id"] = str(base["id"])
    ex = first_sentence(rec.get("excerpt"))
    base["excerpt"] = "" if (MONEY_TOPIC.search(ex) or BEGINNER.search(ex)) else ex
    b = rec.get("bounty")
    base["bounty"] = b.get("status") if isinstance(b, dict) and isinstance(b.get("status"), str) else None
    base["stages"] = len(rec["stages"]) if isinstance(rec.get("stages"), list) else 0
    base["title"] = re.sub(r"\s+", " ", re.sub(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]", "", base["title"])).strip()          # NOT cleaned of @handles / links: such a request is left out (exclusion), never edited
    return base


def exclusion(rec):
    """Why a request may NOT be featured anywhere, or '' when it may: a plain title (no @handle, no link, long enough) that passes the content rules and is not about money or the PIXEL token."""
    t = rec.get("title") or ""
    if len(t) < 8:
        return "title too short"
    if "@" in t or re.search(r"https?://|www\.", t, re.I):
        return "@handle or link in the title"
    m = MONEY_TOPIC.search(t)
    if m:
        return "money / token talk ('%s')" % m.group(0).strip()
    probs = rules.rule_check(t, needs_tag=False)
    return ("content rules: " + probs[0]) if probs else ""


def eligible(rec):
    return not exclusion(rec)


def is_roundup_day(day):
    return calendar.community_saturday(datetime.date.fromisoformat(day))


def fetch(store, day, base=None, opener=None, sleep=time.sleep, pause=None, log=print, force=False):
    """The round-up data. -> {"hot": [requests], "progress": [..] or None, "funded": [..] or None, "notes": [..]} or {"error": reason}.
    Only on a round-up Saturday (force=True is for the owner's dry run). robots.txt first; every data request counted BEFORE it is made."""
    base = (base or community.API_BASE).rstrip("/")
    gap = community.PAUSE if pause is None else pause
    if not force and not is_roundup_day(day):
        return {"error": "not a round-up Saturday: the hub is not called on other days"}
    ok, _ = store.take(day, "community_robots", 1)
    rp = urllib.robotparser.RobotFileParser()
    if ok:
        rob = community.get(base + "/robots.txt", opener)
        log("community: GET %s/robots.txt -> %s" % (base, rob.status or rob.error))
        if rob.status == 200 and rob.body.lstrip()[:1] not in ("{", "[", "<"):
            rp.parse(rob.body.splitlines())
        else:
            rp.parse([])
    else:
        rp.parse([])                                                      # robots.txt was already read today (a restart): no second request
    out = {"hot": None, "progress": None, "funded": None, "notes": []}
    first = True
    for view in VIEWS:
        url = base + view_path(view)
        if not (rp.can_fetch(community.BOT_NAME, url) and rp.can_fetch("*", url)):
            out["notes"].append("robots.txt does not allow %s" % view)
            if view == "hot":
                return {"error": "robots.txt forbids reading the hub's API"}
            continue
        allowed, used = store.take(day, "community_api", API_CAP_PER_DAY)
        if not allowed:
            out["notes"].append("the daily cap of %d hub requests was reached before %s" % (API_CAP_PER_DAY, view))
            if view == "hot":
                return {"error": "the daily cap of hub requests is used up (a restart earlier today already asked)"}
            continue
        if not first or ok:                                                   # 1.5 s between every two requests, robots.txt included
            sleep(gap)
        first = False
        pg = community.get(url, opener)
        log("community: GET %s -> %s (%d bytes)" % (url, pg.status or pg.error, len(pg.body)))
        why = community.challenge_of(pg) if pg.status else (pg.error or "no answer")
        if not why and pg.status != 200:
            why = "HTTP %s" % pg.status
        recs = None
        if not why:
            try:
                data = json.loads(pg.body)
                raw = data.get("requests") if isinstance(data, dict) else None
                if isinstance(raw, list):
                    recs = [r for r in (sanitize(x) for x in raw) if r]
                else:
                    why = "not the expected {\"requests\": [...]} shape"
            except ValueError:
                why = "not JSON"
        if view == "hot":
            if why or not recs:
                return {"error": "the open requests could not be read (%s)" % (why or "empty answer")}
            out["hot"] = recs
        elif why:
            out["notes"].append("the %s view could not be read (%s): that section is left out" % (view, why))
        else:
            out[view] = recs
    return out


# ---- what to feature ----
def _day(iso):
    try:
        return datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None


def get_json(store, key, default):
    try:
        v = json.loads(store.get(key) or "")
        return v if isinstance(v, type(default)) else default
    except ValueError:
        return default


def select(store, data, today, now=None):
    """-> the selection. A request that is in the in-progress or funded view has a STATUS (funded wins) and is mentioned ONCE: in the thread it stays in its place (top / new) with its status
    on that line, and is not listed again under in progress / funded; on the page it appears only under its status. `moved` = in that view now and not in the last snapshot (no baseline: nothing
    moved, the first round only says "right now"). Requests that may not be featured (money talk, @handle ...) are left out of EVERY list and counted once in `excluded`."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    prev = get_json(store, STATE_META, {})
    baseline = bool(prev)
    featured = get_json(store, FEATURED_META, {})
    recent = sorted(set(featured.values()))[-FEATURED_ROUNDUPS:]
    skip = {i for i, d in featured.items() if d in recent}
    reasons = {}                                                            # id -> (title, why) for everything left out, across all views

    def usable(rows):
        out = []
        for r in rows or []:
            why = exclusion(r)
            if why or r["upvoteCount"] is None:
                shown = re.sub(r"https?://\S+|www\.\S+", "[link]", re.sub(r"@\w+", "@…", r["title"]))                 # a handle or link in a title is never printed
                reasons[r["id"]] = (shown, why or "no vote count")
            else:
                out.append(r)
        return out
    hot = data["hot"]
    good = usable(hot)
    by_votes = sorted(good, key=lambda r: (-r["upvoteCount"], r["title"]))
    views = {}
    for view in ("progress", "funded"):
        rows = data.get(view)
        views[view] = None if rows is None else sorted(usable(rows), key=lambda r: (-r["upvoteCount"], r["title"]))
    status, moved_ids = {}, set()
    for view in ("progress", "funded"):                                     # funded wins over progress
        for r in views[view] or []:
            if view == "funded" or r["id"] not in status:
                status[r["id"]] = view
            if baseline and r["id"] not in set(prev.get(view) or []):
                moved_ids.add((view, r["id"]))

    def tagged(r):
        st = status.get(r["id"])
        return dict(r, hub_status=st, hub_moved=bool(st and (st, r["id"]) in moved_ids))
    sel = {"open_total": len(hot), "baseline": baseline, "notes": list(data.get("notes") or [])}
    sel["top_thread"] = [tagged(r) for r in [r for r in by_votes if r["id"] not in skip][:TOP_THREAD]]
    fresh = []
    for r in by_votes:
        d = _day(r.get("createdAt"))
        if d and d.tzinfo and now - d <= datetime.timedelta(days=7) and r["upvoteCount"] >= MIN_NEW_VOTES:
            fresh.append(r)
    in_thread = {r["id"] for r in sel["top_thread"]}
    sel["new_thread"] = [tagged(r) for r in [r for r in fresh if r["id"] not in in_thread][:NEW_THREAD]]
    in_thread |= {r["id"] for r in sel["new_thread"]}
    sel["top_page"] = [r for r in by_votes if r["id"] not in status][:TOP_PAGE]                  # the page: an item with a status appears only under that status
    sel["new_page"] = [r for r in fresh if r["id"] not in status][:NEW_PAGE]
    for view in ("progress", "funded"):
        rows = views[view]
        sel[view + "_known"] = rows is not None
        rows = [r for r in (rows or []) if status.get(r["id"]) == view]
        sel[view + "_page"] = rows[:MOVED_PAGE]
        pending = [r for r in rows if r["id"] not in in_thread]                                   # not already told in the thread
        sel[view + "_moved"] = [r for r in pending if (view, r["id"]) in moved_ids][:MOVED_THREAD]
        sel[view + "_now"] = [] if baseline else pending[:MOVED_THREAD]                           # first round: "right now", never "moved"
    sel["excluded"] = len(reasons)
    sel["excluded_why"] = sorted(reasons.values())
    sel["bounty_now"] = [r["id"] for r in hot if r.get("bounty") or r.get("stages")]
    sel["bounty_new"] = len([i for i in sel["bounty_now"] if baseline and i not in set(prev.get("bounty") or [])])
    sel["next_state"] = {"day": today, "progress": [r["id"] for r in (data.get("progress") or [])] if data.get("progress") is not None else prev.get("progress", []),
                         "funded": [r["id"] for r in (data.get("funded") or [])] if data.get("funded") is not None else prev.get("funded", []), "bounty": sel["bounty_now"]}
    sel["featured_ids"] = [r["id"] for r in sel["top_thread"] + sel["new_thread"] + sel["progress_moved"] + sel["funded_moved"] + sel["progress_now"] + sel["funded_now"]]
    return sel


def page_snapshot(sel, as_of):
    """The approved snapshot for the site page: code-built fields only (see routes/pixin-door.js cleanCommunity)."""
    items = [{"kind": "meta", "as_of": as_of, "open_total": sel["open_total"]}]
    for section, rows in (("top", sel["top_page"]), ("new", sel["new_page"]), ("progress", sel["progress_page"]), ("funded", sel["funded_page"])):
        for r in rows:
            items.append({"kind": "request", "section": section, "title": r["title"][:140], "votes": r["upvoteCount"], "comments": r["commentCount"] or 0,
                          "date": str(r.get("createdAt") or "")[:10] if section == "new" else ""})
    return items


def commit(store, payload):
    """After the page was updated (the owner approved): remember the snapshot (for 'moved' next time) and what was featured (so it is not featured again). Ids and dates only."""
    st = payload.get("next_state")
    if st:
        store.put(STATE_META, json.dumps(st))
    feat = get_json(store, FEATURED_META, {})
    for i in payload.get("featured") or []:
        feat[str(i)] = payload.get("as_of") or ""
    keep = sorted(set(feat.values()))[-6:]                                  # a few rounds back is plenty
    store.put(FEATURED_META, json.dumps({i: d for i, d in feat.items() if d in keep}))


# ---- what the game says about a request ----
STOP = frozenset("a an and are as at be by for from how in into is it of on or the this that to was what when where which who why with your our new more make add allow give let can able "
                 "have has not no all any only one two like get use using used please should could would better improve improvements update updates system feature request".split())
GENERIC_SOURCE = frozenset("a an the of and for to how in on with guide basic tip overview page wiki".split())                       # words of a source's title that do not name a topic
GENERIC_TOPIC = frozenset("tool item utility system feature update game player skill reward progression economy market marketplace mode access option setting bonus level".split())


def relevant_source(title, sources):
    """The source whose TITLE is really about this request, or None: every topic word of the source's title (leaving out 'guide', 'basics' ...) must be a word of the request's title, and a source
    that is only one very general word ('Tools') does not count. 'Tool tiers guide' is NOT about 'UGC Market Analytics Tools'; 'Choco Fountain' IS about 'Choco Fountains more utility'."""
    req = rules._stem_tokens(title)
    for s in sources or []:
        st = rules._stem_tokens(s.get("title") or "") - GENERIC_SOURCE
        if not st or not st <= req:
            continue
        if len(st) == 1 and next(iter(st)) in GENERIC_TOPIC:
            continue
        return s
    return None


def game_facts(door, rec, log=print, basic_terms=()):
    """What the game data says about this request, as one short sentence with its source, or ''. Code only (the site's game lookup); nothing is invented. A fact is attached ONLY when its
    source is really about the request's topic (see relevant_source), and never when it is beginner material (starter / new-player wording, or a topic on the too-basic list):
    better none than wrong."""
    if not door:
        return ""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", rec["title"]) if w.lower() not in STOP]
    queries = [rec["title"]] + ([" ".join(words[:3])] if words else [])
    for q in queries:
        try:
            r = door.lookup(q)
        except Exception as err:
            log("community: game lookup failed for '%s': %s" % (q[:40], str(err)[:80]))
            return ""
        if not (r.get("found") and r.get("answer") and r.get("sources")):
            continue
        src = relevant_source(rec["title"], r["sources"])
        if not src:
            log("community: the game data answered '%s' with %s, which is not about the request: no fact" % (q[:40], "; ".join(str(x.get("title")) for x in r["sources"][:2])))
            continue
        ans = re.sub(r"\s+", " ", str(r["answer"]))[:300]
        if BEGINNER.search(ans) or rules.basic_hit(ans, basic_terms):
            log("community: the fact for '%s' is beginner material: no fact" % rec["title"][:40])
            continue
        return "%s (source: %s: %s)" % (ans, src.get("type"), src.get("title"))
    return ""


def status_text(r, baseline):
    st = r.get("hub_status")
    if not st:
        return ""
    label = "in progress" if st == "progress" else "funded"
    if r.get("hub_moved"):
        return "moved to %s on the hub since the last round-up" % label
    return "%s on the hub%s" % (label, "" if baseline else " right now (first round-up: no 'moved' wording)")


def request_lines(rec, door, log, tag, basic_terms=(), baseline=False):
    g = game_facts(door, rec, log, basic_terms)
    line = "- %s: \"%s\" | %d votes | %d comments" % (tag, rec["title"], rec["upvoteCount"], rec["commentCount"] or 0)
    st = status_text(rec, baseline)
    if st:
        line += " | status: %s (say it ONCE, here)" % st
    if rec.get("excerpt"):
        line += " | what players ask for: %s" % rec["excerpt"]
    if g:
        line += "\n    Game data today (use this for the 'today in the game' line): %s" % g
    return line


def facts_text(sel, door, as_of, log=print, basic_terms=()):
    lines = ["COMMUNITY REQUESTS ROUND-UP, %s. Source: the public Pixels community hub (players post ideas and vote). These are PLAYER SUGGESTIONS, not announcements or plans from the Pixels team." % as_of,
             "Open requests on the hub: %d." % sel["open_total"]]
    lines.append("Most voted requests (not yet featured):")
    lines += [request_lines(r, door, log, "request", basic_terms, sel["baseline"]) for r in sel["top_thread"]]
    if sel["new_thread"]:
        lines.append("New this week:")
        lines += [request_lines(r, door, log, "new", basic_terms, sel["baseline"]) for r in sel["new_thread"]]
    for view, label in (("progress", "in progress on the hub"), ("funded", "funded on the hub")):
        moved, now = sel[view + "_moved"], sel[view + "_now"]
        if moved:
            lines.append("Also moved to %s since the last round-up (the hub lists them as %s):" % (label.split(" on")[0], label))
            lines += ["- \"%s\" | %d votes" % (r["title"], r["upvoteCount"]) for r in moved]
        elif now:
            lines.append("Also listed as %s right now (this is the first round-up, so no 'moved' wording): %s." % (label, "; ".join("\"%s\" (%d votes)" % (r["title"], r["upvoteCount"]) for r in now)))
    if sel["bounty_new"]:
        lines.append("Requests that got a bounty since the last round-up: %d (no amounts are given)." % sel["bounty_new"])
    lines.append("The full list with vote counts is on the Pixels Dojo page %s ." % PAGE_URL)
    return "\n".join(lines)[:3300]


# ---- the posts ----
THREAD_INSTRUCTION = (
    "Write an X THREAD of 4 to 6 tweets for mid to advanced Pixels players: what the community is asking for most. Tweet 1 is the hook: it says these are player suggestions from the community hub "
    "(NOT announcements or plans from the team) and how many open requests there are, and has 1 or 2 hashtags (like #Pixels) in tweet 1 only, never in other tweets. Then ONE tweet per request listed under "
    "'Most voted': the request in your own words, its exact vote count, and ONLY if FACTS has a 'Game data today' line for it, one short 'today in the game' sentence from that line (otherwise add nothing). "
    "A request line that has a 'status' says that status ONCE, in its own tweet, in exactly FACTS' words. Then a tweet for 'New this week' and for anything listed under 'Also moved' or 'Also listed', if FACTS lists them (use exactly the wording of FACTS: never say a request moved if FACTS does not say moved). "
    "The LAST tweet points to the full list and holds the one link: %s . Never say the team will, plans to, is working on or promises anything. No prices or PIXEL amounts. No names of people. "
    "Do NOT write @handles (code adds @pixels_online). Only things in FACTS; every number exactly as in FACTS. Separate tweets with a line containing ---." % PAGE_URL)
FACEBOOK_INSTRUCTION = (
    "Write a FACEBOOK post about what the Pixels community is asking for most: friendly and warm, 600 to 1,000 characters in short paragraphs. Say these are player suggestions from the community hub, NOT "
    "announcements or plans from the team. Name the most voted requests from FACTS with their exact vote counts; add a 'today in the game' sentence only for a request that has a 'Game data today' line. "
    "A request line that has a 'status' says it ONCE, in exactly FACTS' words. Mention 'New this week' and the 'Also moved' / 'Also listed' items only as FACTS words them. Never say the team will, plans to or is working on anything. No prices or PIXEL amounts. No names of people. 3 to 5 hashtags near "
    "the end. The full list is at %s ; it goes LAST (code puts it on the final line). Only things in FACTS; every number exactly as in FACTS." % PAGE_URL)


def fix_hashtags(text, lo=1, hi=2):
    """The thread's hashtag rule, enforced in code: 1 or 2 hashtags, in the FIRST tweet only (before the closing @pixels_online). -> the text."""
    tweets = rules.split_thread(text)
    if not tweets:
        return text
    tag = rules.TAG
    first = tweets[0]
    found = re.findall(r"(?<!\w)#\w+", first)
    for extra in found[hi:]:
        first = first.replace(extra, "", 1)
    if not found[:hi] and lo:
        add = " #Pixels"
        cut = re.search(r"\s*" + re.escape(tag) + r"[\s.!?)]*$", first)
        if cut and rules.tweet_len(first) + len(add) <= rules.TWEET_MAX:
            first = first[:cut.start()].rstrip() + add + " " + tag
    first = re.sub(r"[ \t]{2,}", " ", first).strip()
    rest = [re.sub(r"[ \t]{2,}", " ", re.sub(r"\s*(?<!\w)#\w+", "", t)).strip() for t in tweets[1:]]
    return rules.SEP.join([first] + [t for t in rest if t])


def hashtag_problems(text):
    tweets = rules.split_thread(text)
    n_first = len(re.findall(r"(?<!\w)#\w+", tweets[0])) if tweets else 0
    probs = []
    if not 1 <= n_first <= 2:
        probs.append("the first tweet needs 1 or 2 hashtags (it has %d)" % n_first)
    if any(re.search(r"(?<!\w)#\w+", t) for t in tweets[1:]):
        probs.append("hashtags only in the first tweet")
    return probs


def make_thread(facts, log=print):
    draft = writer.make("community_thread", THREAD_INSTRUCTION, facts, needs_tag=True, log=log, audience="any", tweets=(4, 6))
    text = fix_hashtags(draft["text"])
    probs = rules.rule_check(text, needs_tag=True) + hashtag_problems(text) + rules.unsupported_facts(text, facts)
    if probs:
        raise writer.Dropped("after the hashtag fix: " + "; ".join(probs)[:200])
    return dict(draft, text=text)


def make_facebook(facts, log=print):
    return writer.make("community_fb", FACEBOOK_INSTRUCTION, facts, needs_tag=False, platform="Facebook", log=log, audience="any", link=PAGE_URL)
