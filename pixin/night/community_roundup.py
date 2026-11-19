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
    t = clean_text(text)
    m = re.match(r"(.{20,}?[.!?])(\s|$)", t)
    s = m.group(1) if m else t
    return s[:limit].rstrip()


def sanitize(rec):
    """One request -> the few fields that are used. community.sanitize keeps title/votes/comments/dates/category/status; the excerpt is cleaned; bounty and stages are reduced to
    a scalar status and a count (the objects themselves name people). -> dict or None."""
    base = community.sanitize(rec)
    if not base or not base.get("id"):
        return None
    base["id"] = str(base["id"])
    base["excerpt"] = first_sentence(rec.get("excerpt"))
    b = rec.get("bounty")
    base["bounty"] = b.get("status") if isinstance(b, dict) and isinstance(b.get("status"), str) else None
    base["stages"] = len(rec["stages"]) if isinstance(rec.get("stages"), list) else 0
    base["title"] = re.sub(r"\s+", " ", re.sub(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]", "", base["title"])).strip()          # NOT cleaned of @handles / links: such a request is left out (eligible), never edited
    return base


def eligible(rec):
    """A request Pixin may feature: a plain title (no @handle, no link, long enough) that passes the content rules (no money talk, hype, rumours)."""
    t = rec.get("title") or ""
    if len(t) < 8 or "@" in t or re.search(r"https?://|www\.", t, re.I):
        return False
    return not rules.rule_check(t, needs_tag=False)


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
    """-> the selection: top / new / progress / funded for the thread and for the page, plus the next snapshot. `moved` = in the view now, not in the last snapshot (no baseline: nothing moved)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    prev = get_json(store, STATE_META, {})
    baseline = bool(prev)
    featured = get_json(store, FEATURED_META, {})
    recent = sorted(set(featured.values()))[-FEATURED_ROUNDUPS:]
    skip = {i for i, d in featured.items() if d in recent}
    hot = data["hot"]
    good = [r for r in hot if eligible(r) and r["upvoteCount"] is not None]
    by_votes = sorted(good, key=lambda r: (-r["upvoteCount"], r["title"]))
    sel = {"open_total": len(hot), "excluded": len(hot) - len(good), "baseline": baseline, "notes": list(data.get("notes") or [])}
    sel["top_page"] = by_votes[:TOP_PAGE]
    sel["top_thread"] = [r for r in by_votes if r["id"] not in skip][:TOP_THREAD]
    fresh = []
    for r in by_votes:
        d = _day(r.get("createdAt"))
        if d and d.tzinfo and now - d <= datetime.timedelta(days=7) and r["upvoteCount"] >= MIN_NEW_VOTES:
            fresh.append(r)
    sel["new_page"], sel["new_thread"] = fresh[:NEW_PAGE], [r for r in fresh if r["id"] not in {t["id"] for t in sel["top_thread"]}][:NEW_THREAD]
    for view in ("progress", "funded"):
        rows = data.get(view)
        if rows is None:
            sel[view + "_page"], sel[view + "_moved"] = [], []
            sel[view + "_known"] = False
            continue
        rows = sorted([r for r in rows if eligible(r) and r["upvoteCount"] is not None], key=lambda r: (-r["upvoteCount"], r["title"]))
        sel[view + "_known"] = True
        sel[view + "_page"] = rows[:MOVED_PAGE]
        sel[view + "_moved"] = [r for r in rows if baseline and r["id"] not in set(prev.get(view) or [])][:MOVED_THREAD]
    sel["bounty_now"] = [r["id"] for r in hot if r.get("bounty") or r.get("stages")]
    sel["bounty_new"] = len([i for i in sel["bounty_now"] if baseline and i not in set(prev.get("bounty") or [])])
    sel["next_state"] = {"day": today, "progress": [r["id"] for r in (data.get("progress") or [])] if data.get("progress") is not None else prev.get("progress", []),
                         "funded": [r["id"] for r in (data.get("funded") or [])] if data.get("funded") is not None else prev.get("funded", []), "bounty": sel["bounty_now"]}
    sel["featured_ids"] = [r["id"] for r in sel["top_thread"] + sel["new_thread"] + sel["progress_moved"] + sel["funded_moved"]]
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


def game_facts(door, rec, log=print):
    """What the game data says about this request, as one short sentence with its sources, or ''. Code only (the site's game lookup); nothing is invented."""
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
        if r.get("found") and r.get("answer") and r.get("sources"):
            src = "; ".join("%s: %s" % (s.get("type"), s.get("title")) for s in (r.get("sources") or [])[:2])
            return "%s (sources: %s)" % (re.sub(r"\s+", " ", str(r["answer"]))[:300], src)
    return ""


def request_lines(rec, door, log, tag):
    g = game_facts(door, rec, log)
    line = "- %s: \"%s\" | %d votes | %d comments" % (tag, rec["title"], rec["upvoteCount"], rec["commentCount"] or 0)
    if rec.get("excerpt"):
        line += " | what players ask for: %s" % rec["excerpt"]
    if g:
        line += "\n    Game data today (use this for the 'today in the game' line): %s" % g
    return line


def facts_text(sel, door, as_of, log=print):
    lines = ["COMMUNITY REQUESTS ROUND-UP, %s. Source: the public Pixels community hub (players post ideas and vote). These are PLAYER SUGGESTIONS, not announcements or plans from the Pixels team." % as_of,
             "Open requests on the hub: %d." % sel["open_total"]]
    lines.append("Most voted requests (not yet featured):")
    lines += [request_lines(r, door, log, "request") for r in sel["top_thread"]]
    if sel["new_thread"]:
        lines.append("New this week:")
        lines += [request_lines(r, door, log, "new") for r in sel["new_thread"]]
    for view, label in (("progress", "in progress on the hub"), ("funded", "funded on the hub")):
        moved = sel[view + "_moved"]
        if moved:
            lines.append("Moved to %s since the last round-up (the hub lists them as %s):" % (label.split(" on")[0], label))
            lines += ["- \"%s\" | %d votes" % (r["title"], r["upvoteCount"]) for r in moved]
        elif sel[view + "_known"] and not sel["baseline"] and sel[view + "_page"]:
            lines.append("Listed as %s right now (this is the first round-up, so no 'moved' wording): %s." % (label, "; ".join("\"%s\"" % r["title"] for r in sel[view + "_page"][:2])))
    if sel["bounty_new"]:
        lines.append("Requests that got a bounty since the last round-up: %d (no amounts are given)." % sel["bounty_new"])
    lines.append("The full list with vote counts is on the Pixels Dojo page %s ." % PAGE_URL)
    return "\n".join(lines)[:3300]


# ---- the posts ----
THREAD_INSTRUCTION = (
    "Write an X THREAD of 4 to 6 tweets for mid to advanced Pixels players: what the community is asking for most. Tweet 1 is the hook: it says these are player suggestions from the community hub "
    "(NOT announcements or plans from the team) and how many open requests there are, and has 1 or 2 hashtags (like #Pixels) in tweet 1 only, never in other tweets. Then ONE tweet per request listed under "
    "'Most voted': the request in your own words, its exact vote count, and ONLY if FACTS has a 'Game data today' line for it, one short 'today in the game' sentence from that line (otherwise add nothing). "
    "Then a tweet for 'New this week' and for anything that 'Moved', if FACTS lists them (use exactly the wording of FACTS: never say a request moved if FACTS does not say moved). "
    "The LAST tweet points to the full list and holds the one link: %s . Never say the team will, plans to, is working on or promises anything. No prices or PIXEL amounts. No names of people. "
    "Do NOT write @handles (code adds @pixels_online). Only things in FACTS; every number exactly as in FACTS. Separate tweets with a line containing ---." % PAGE_URL)
FACEBOOK_INSTRUCTION = (
    "Write a FACEBOOK post about what the Pixels community is asking for most: friendly and warm, 600 to 1,000 characters in short paragraphs. Say these are player suggestions from the community hub, NOT "
    "announcements or plans from the team. Name the most voted requests from FACTS with their exact vote counts; add a 'today in the game' sentence only for a request that has a 'Game data today' line. "
    "Mention 'New this week' and 'Moved' items only as FACTS words them. Never say the team will, plans to or is working on anything. No prices or PIXEL amounts. No names of people. 3 to 5 hashtags near "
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
