"""One-off archive of Pixin's old drafts and queued posts. Standard library only.

Keeps every item created or approved on or after an explicit cutoff day (South African time),
including catch-up drafts, mention replies and wiki/article drafts whose list day is older than
the day they were made. Archives pending and approved/queued rows from before that day: the rows
stay in the tracker with status 'archived' (nothing is deleted, nothing unposted is marked posted).
The ledger, idea bank and other memory of covered topics are left alone.

Never runs on deploy. Trigger from Railway with an explicit cutoff so a later restart cannot
wipe newer work:

  PIXIN_RUN_ONCE=archive_backlog:2026-12-27

or PIXIN_RUN_ONCE=archive_backlog together with PIXIN_CLEANUP_CUTOFF=2026-12-27.

Takes a backup copy of the tracker database on the volume before changing anything. Idempotent.
Does not talk to X or the live website. Rewrites Ready to post.md afterwards.
"""
import datetime
import os
import re
import sqlite3

from . import calendar, ready

CUTOFF_ENV = "PIXIN_CLEANUP_CUTOFF"
JOB = "archive_backlog"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_cutoff(text):
    """'2026-12-27' -> that date string. Anything else -> None."""
    raw = str(text or "").strip()
    if not DATE_RE.match(raw):
        return None
    try:
        datetime.date.fromisoformat(raw)
    except ValueError:
        return None
    return raw


def cutoff_from_run_once(raw):
    """The YYYY-MM-DD piece of archive_backlog:2026-12-27 or archive_backlog:2026-12-27:2."""
    value = str(raw or "").strip().strip("\"'").strip()
    if not value:
        return None
    parts = [p.strip() for p in value.split(":")]
    if not parts or parts[0].lower() != JOB:
        return None
    for part in parts[1:]:
        got = parse_cutoff(part)
        if got:
            return got
    return None


def resolve_cutoff(env=None):
    """The explicit cutoff day, or raise ValueError. Never defaults to today."""
    env = os.environ if env is None else env
    explicit = parse_cutoff(env.get(CUTOFF_ENV))
    from_run = cutoff_from_run_once(env.get("PIXIN_RUN_ONCE"))
    if explicit and from_run and explicit != from_run:
        raise ValueError("%s=%s and PIXIN_RUN_ONCE name different cutoff dates (%s)" % (CUTOFF_ENV, explicit, from_run))
    cutoff = explicit or from_run
    if not cutoff:
        raise ValueError("need an explicit cutoff date YYYY-MM-DD, for example PIXIN_RUN_ONCE=%s:2026-12-27 or %s=2026-12-27" % (JOB, CUTOFF_ENV))
    return cutoff


def sast_day(utc_text):
    """A tracker UTC timestamp ('YYYY-MM-DD HH:MM:SS') -> the South African calendar day, or None."""
    raw = str(utc_text or "").strip()
    if len(raw) < 19:
        if len(raw) >= 10 and DATE_RE.match(raw[:10]):
            raw = raw[:10] + " 00:00:00"
        else:
            return None
    try:
        utc = datetime.datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    return calendar.day_str(calendar.now_sast(utc))


def keep_item(item, cutoff):
    """True when this draft/queue row belongs to the cutoff day or later.

    Catch-up drafts, mention replies and wiki drafts can store a list `day` that is not the day
    they were created. Keep the row if ANY of list day, created (SAST) or decided/approved (SAST)
    is on or after the cutoff.
    """
    if (item.get("day") or "") >= cutoff:
        return True
    created = sast_day(item.get("created"))
    if created and created >= cutoff:
        return True
    decided = sast_day(item.get("decided"))
    if decided and decided >= cutoff:
        return True
    return False


def backup_db(path, cutoff):
    """Copy the tracker with SQLite's backup API (WAL-safe). -> backup path."""
    stamp = datetime.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    dest = "%s.backup-before-archive-%s-%s" % (path, cutoff, stamp)
    src = sqlite3.connect(path, timeout=30)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def _mention_item_kept(store, tweet_id, cutoff):
    if not tweet_id:
        return False
    for row in store.all("SELECT id, payload FROM items WHERE kind = 'mention_reply'"):
        if tweet_id in str(row.get("payload") or ""):
            item = store.item(row["id"])
            if item and keep_item(item, cutoff):
                return True
    return False


def plan(store, cutoff):
    """What would be archived and kept. Does not write."""
    items_archive, items_keep = [], []
    for row in store.all("SELECT id FROM items WHERE status IN ('pending', 'approved') ORDER BY id"):
        it = store.item(row["id"])
        (items_keep if keep_item(it, cutoff) else items_archive).append(it)

    articles_archive, articles_keep = [], []
    for row in store.all("SELECT id, status, created, title_hint FROM articles WHERE status IN ('new', 'working') ORDER BY id"):
        created = sast_day(row.get("created"))
        (articles_keep if created and created >= cutoff else articles_archive).append(row)

    mentions_archive, mentions_keep = [], []
    for row in store.all("SELECT tweet_id, status, created FROM mention_replies WHERE status IN ('claimed', 'queued') ORDER BY tweet_id"):
        created = sast_day(row.get("created"))
        keep = (created and created >= cutoff) or _mention_item_kept(store, row.get("tweet_id"), cutoff)
        (mentions_keep if keep else mentions_archive).append(row)

    return {
        "items_archive": items_archive,
        "items_keep": items_keep,
        "articles_archive": articles_archive,
        "articles_keep": articles_keep,
        "mentions_archive": mentions_archive,
        "mentions_keep": mentions_keep,
    }


def apply(store, planned):
    """Archive the planned rows. Does not delete, does not mark posted, does not touch the ledger."""
    for it in planned["items_archive"]:
        store.exec("UPDATE items SET status = 'archived' WHERE id = ? AND status IN ('pending', 'approved')", (it["id"],))
    for row in planned["articles_archive"]:
        store.exec("UPDATE articles SET status = 'archived' WHERE id = ? AND status IN ('new', 'working')", (row["id"],))
    for row in planned["mentions_archive"]:
        store.exec("UPDATE mention_replies SET status = 'archived' WHERE tweet_id = ? AND status IN ('claimed', 'queued')", (row["tweet_id"],))


def run(store, log, env=None, ready_path=None):
    """Backup, archive, rewrite Ready to post. -> exit code (0 ok, 1 refused or failed)."""
    log = log or (lambda line: None)
    try:
        cutoff = resolve_cutoff(env)
    except ValueError as err:
        log("archive backlog refused: %s" % err)
        return 1
    log("cutoff %s (South African time): keep drafts and queued posts created or approved on or after this day" % cutoff)
    planned = plan(store, cutoff)
    n_items = len(planned["items_archive"])
    n_articles = len(planned["articles_archive"])
    n_mentions = len(planned["mentions_archive"])
    ledger_n = store.one("SELECT COUNT(*) AS n FROM ledger")["n"]
    item_n = store.one("SELECT COUNT(*) AS n FROM items")["n"]
    if n_items or n_articles or n_mentions:
        try:
            backup = backup_db(store.path, cutoff)
        except (OSError, sqlite3.Error) as err:
            log("archive backlog stopped: could not back up the tracker (%s). Nothing was changed." % type(err).__name__)
            return 1
        log("backup: %s" % backup)
        apply(store, planned)
    else:
        log("backup: skipped (nothing to archive)")
    try:
        ready.write(store, ready_path)
        log("Ready to post rewritten")
    except OSError as err:
        log("Ready to post could not be rewritten: %s" % type(err).__name__)
        return 1
    pending_archived = sum(1 for it in planned["items_archive"] if it["status"] == "pending")
    approved_archived = sum(1 for it in planned["items_archive"] if it["status"] == "approved")
    log("archived items: %d (pending %d, approved %d)" % (n_items, pending_archived, approved_archived))
    log("kept items: %d" % len(planned["items_keep"]))
    log("archived articles: %d; kept articles: %d" % (n_articles, len(planned["articles_keep"])))
    log("archived mention replies: %d; kept mention replies: %d" % (n_mentions, len(planned["mentions_keep"])))
    log("ledger rows kept: %d" % ledger_n)
    log("item rows kept (none deleted): %d" % item_n)
    after_ledger = store.one("SELECT COUNT(*) AS n FROM ledger")["n"]
    after_items = store.one("SELECT COUNT(*) AS n FROM items")["n"]
    if after_ledger != ledger_n or after_items != item_n:
        log("archive backlog failed: ledger or item rows changed unexpectedly")
        return 1
    log("done: archived %d item(s), kept %d item(s) from %s onward" % (n_items, len(planned["items_keep"]), cutoff))
    return 0
