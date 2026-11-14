#!/usr/bin/env python3
"""Pixin's first job: map what the wiki covers, report what he can reach, save the map as a DRAFT.

Reads EVERY published wiki page through the wiki door (the same client the chat tools use), compares the wiki with
the site's game data (a list of core topics: does the wiki have a page, does the game data know it), and saves one draft
called "Pixin: wiki coverage map". The draft is not public; the owner approves it in /admin. Nothing else is written.

  /opt/hermes/.venv/bin/python /opt/pixin/wiki_coverage.py --dry-run     print the report and the draft, save nothing
  /opt/hermes/.venv/bin/python /opt/pixin/wiki_coverage.py --save        save the draft (the idempotency key is per day: a re-run changes nothing)

Needs PIXIN_WIKI_TOKEN and PIXIN_WIKI_BASE_URL (the same variables the chat tools use). Throttled to stay far below the
door's request limit. Google Drive is report-only: the access report says whether it is connected (it is not, yet).
"""
import json
import os
import sys
import time
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from door_client import DoorClient, DoorError  # noqa: E402

THIN_WORDS = 150
STALE_DAYS = 365
DRIVE_VARS = ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN", "GDRIVE_ROOT_FOLDER_ID")
TITLE = "Pixin: wiki coverage map"


def load_topics(path=None):
    path = path or os.path.join(HERE, "coverage_topics.json")
    with open(path, "r", encoding="utf-8") as fh:
        return [t for t in json.load(fh)["topics"] if isinstance(t, str)]


def days_old(stamp, now):
    try:
        d = datetime.datetime.strptime(str(stamp)[:10], "%Y-%m-%d")
        return (now - d).days
    except ValueError:
        return None


def build_report(client, topics, throttle=0.8, now=None, sleep=time.sleep):
    """Reads the wiki and the game data. Returns a plain dict (no draft formatting). Every call is read-only."""
    now = now or datetime.datetime.utcnow()
    access = {"door": False, "game_data": False, "published_pages": 0, "pages_read": 0, "unreadable": [],
              "drive": "not connected (report-only; needs %s)" % ", ".join(DRIVE_VARS)}
    if all(os.environ.get(v) for v in DRIVE_VARS):
        access["drive"] = "variables are set, but Pixin has no Drive tool yet (report-only)"
    health = client.health()
    access["door"] = bool(health.get("ok"))
    access["game_data"] = bool(health.get("game_lookup"))
    listing = client.all_pages()
    access["published_pages"] = len(listing)
    pages = []
    for row in listing:
        sleep(throttle)
        try:
            p = client.page(row["slug"])
        except DoorError as err:
            access["unreadable"].append("%s (%s)" % (row.get("slug"), err.status))
            continue
        access["pages_read"] += 1
        pages.append(p)
    by_cat = {}
    for p in pages:
        by_cat.setdefault(p.get("category") or "(none)", []).append(p)
    thin = [p for p in pages if int(p.get("words") or 0) < THIN_WORDS]
    no_summary = [p for p in pages if not (p.get("summary") or "").strip()]
    no_keywords = [p for p in pages if not (p.get("keywords") or "").strip()]
    stale = [p for p in pages if (days_old(p.get("updated_at"), now) or 0) > STALE_DAYS]
    topic_rows = []
    for t in topics:
        sleep(throttle)
        hits = client.search(t, limit=5)
        n = int(hits.get("total") or 0)
        known = None
        if access["game_data"]:
            sleep(throttle)
            try:
                known = bool(client.lookup("what is " + t).get("found"))
            except DoorError as err:
                known = None if err.kind == "warming" else False
        topic_rows.append({"topic": t, "wiki_pages": n, "game_data": known})
    return {"access": access, "pages": pages, "by_category": by_cat, "thin": thin, "no_summary": no_summary,
            "no_keywords": no_keywords, "stale": stale, "topics": topic_rows, "generated": now.strftime("%Y-%m-%d")}


def _names(pages, cap=25):
    names = [p.get("title") or p.get("slug") for p in pages]
    return names[:cap] + (["and %d more" % (len(names) - cap)] if len(names) > cap else [])


def draft_from(report):
    """The report as a door draft (structured blocks, no HTML, no links except to pixelsdojo.xyz)."""
    a = report["access"]
    topics = report["topics"]
    gaps = [r["topic"] for r in topics if r["wiki_pages"] == 0 and r["game_data"]]
    unknown = [r["topic"] for r in topics if r["wiki_pages"] == 0 and not r["game_data"]]
    covered = [r["topic"] for r in topics if r["wiki_pages"] > 0]
    blocks = [
        {"type": "tldr", "text": "%d published pages read. %d of %d core topics have a wiki page. %d have game data but no page yet."
                                 % (a["pages_read"], len(covered), len(topics), len(gaps))},
        {"type": "h2", "text": "What Pixin can reach"},
        {"type": "ul", "items": [
            "Wiki door: " + ("working" if a["door"] else "NOT working"),
            "Game data lookup: " + ("working" if a["game_data"] else "not available"),
            "Published pages listed: %d, read in full: %d" % (a["published_pages"], a["pages_read"]),
            "Google Drive: " + a["drive"],
            "Pages that could not be read: " + (", ".join(a["unreadable"][:10]) if a["unreadable"] else "none")]},
        {"type": "h2", "text": "Pages per category"},
        {"type": "ul", "items": ["%s: %d" % (c, len(ps)) for c, ps in sorted(report["by_category"].items())] or ["No pages."]},
        {"type": "h2", "text": "Core topics with no wiki page, but known to the game data"},
        {"type": "ul", "items": gaps or ["None found."]},
        {"type": "h2", "text": "Core topics with no wiki page and no game data"},
        {"type": "ul", "items": unknown or ["None found."]},
        {"type": "h2", "text": "Pages to improve"},
        {"type": "p", "text": "Thin pages (under %d words): %s." % (THIN_WORDS, ", ".join(_names(report["thin"])) or "none")},
        {"type": "p", "text": "Pages with no summary: %s." % (", ".join(_names(report["no_summary"])) or "none")},
        {"type": "p", "text": "Pages with no keywords: %s." % (", ".join(_names(report["no_keywords"])) or "none")},
        {"type": "p", "text": "Pages not updated for over a year: %s." % (", ".join(_names(report["stale"])) or "none")},
    ]
    return {"title": TITLE, "summary": "A map of what the Pixels Dojo wiki covers, the gaps in it, and what Pixin can reach.",
            "category": None, "difficulty": "Beginner",
            "keywords": ["wiki coverage", "Pixels Dojo", "content gaps"], "blocks": blocks,
            "idempotency_key": "coverage-map-" + report["generated"]}


def pick_category(client_cats, report):
    """The draft needs one of the site's categories: the one with the most pages (the door refuses an unknown one)."""
    if report["by_category"]:
        return sorted(report["by_category"].items(), key=lambda kv: -len(kv[1]))[0][0]
    return client_cats


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--save" not in argv and "--dry-run" not in argv:
        print("Say --dry-run (print only) or --save (save the draft).")
        return 2
    client = DoorClient(patient=True)
    try:
        report = build_report(client, load_topics(), throttle=float(os.environ.get("PIXIN_COVERAGE_THROTTLE", "1.1")))
        draft = draft_from(report)
        draft["category"] = pick_category("Farming", report)
    except DoorError as err:
        print("Coverage job stopped: %s" % err)
        return 1
    a = report["access"]
    print("access: door=%s game_data=%s pages=%d/%d drive=%s" % (a["door"], a["game_data"], a["pages_read"], a["published_pages"], a["drive"]))
    print("thin=%d no_summary=%d no_keywords=%d stale=%d topics=%d" % (len(report["thin"]), len(report["no_summary"]),
          len(report["no_keywords"]), len(report["stale"]), len(report["topics"])))
    if "--dry-run" in argv:
        print(json.dumps(draft, indent=1)[:3000])
        return 0
    try:
        res = client.create_draft(draft)
    except DoorError as err:
        print("The draft was not saved: %s %s" % (err, "; ".join(err.problems[:5])))
        return 1
    print("draft saved (NOT public): id=%s slug=%s status=%s" % (res.get("id"), res.get("slug"), res.get("status")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
