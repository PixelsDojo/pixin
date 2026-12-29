"""The tracker: every topic covered (ledger), the idea bank, the draft items and their approval status, job runs, and the counters
(xflux calls per day). One SQLite file on the volume. Standard library only.

No repeats: a topic is "covered" when its normalised key, or a near-identical word set, is already in the ledger or a covered idea.
"""
import datetime
import json
import os
import re
import sqlite3
import threading
import time

from . import rules

HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR", os.path.join(HERMES_HOME, "pixin"))
DB_PATH = os.path.join(DATA_DIR, "tracker.db")          # the default; PIXIN_TRACKER_DB (read when a Store is opened) overrides it

STOP = frozenset("a an and are as at be by for from how in into is it of on or the this that to was what when where which who why with your our new".split())
SIMILAR = 0.75          # word-set overlap at which two topics count as the same

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, platform TEXT NOT NULL, link TEXT, topic TEXT NOT NULL, topic_key TEXT NOT NULL,
  item_id INTEGER, source TEXT);
CREATE INDEX IF NOT EXISTS ledger_key ON ledger(topic_key);
CREATE TABLE IF NOT EXISTS ideas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, text_key TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
  covered INTEGER NOT NULL DEFAULT 0, ledger_id INTEGER, needs TEXT, notes TEXT, added TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, number INTEGER, slot TEXT NOT NULL, kind TEXT NOT NULL, platform TEXT NOT NULL,
  topic TEXT NOT NULL, topic_key TEXT NOT NULL, text TEXT NOT NULL, link TEXT, status TEXT NOT NULL DEFAULT 'pending', flags TEXT,
  writer TEXT, checker TEXT, payload TEXT, revision INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL, decided TEXT, idea_id INTEGER);
CREATE INDEX IF NOT EXISTS items_day ON items(day, number);
CREATE TABLE IF NOT EXISTS runs (day TEXT NOT NULL, step TEXT NOT NULL, status TEXT NOT NULL, detail TEXT, started TEXT, finished TEXT, PRIMARY KEY (day, step));
CREATE TABLE IF NOT EXISTS counters (day TEXT NOT NULL, name TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, name));
CREATE TABLE IF NOT EXISTS too_basic (
  id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT NOT NULL, term_key TEXT NOT NULL UNIQUE, note TEXT, added TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS amas (
  n INTEGER PRIMARY KEY AUTOINCREMENT, vid TEXT NOT NULL UNIQUE, title TEXT NOT NULL, link TEXT, published TEXT, source TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting', reminded TEXT, detected TEXT NOT NULL, transcript_id INTEGER);
CREATE TABLE IF NOT EXISTS transcripts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ama_n INTEGER NOT NULL, text TEXT NOT NULL, chars INTEGER NOT NULL, parts INTEGER NOT NULL, via TEXT, got TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS intake (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref TEXT NOT NULL, text TEXT NOT NULL, via TEXT, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS creator_posts (
  handle TEXT NOT NULL, tid TEXT NOT NULL, text TEXT NOT NULL, likes INTEGER NOT NULL DEFAULT 0, created TEXT, url TEXT, fetched TEXT NOT NULL, PRIMARY KEY (handle, tid));
CREATE TABLE IF NOT EXISTS articles (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title_hint TEXT, source TEXT NOT NULL, images TEXT, status TEXT NOT NULL DEFAULT 'new', result TEXT, error TEXT, created TEXT NOT NULL, done TEXT);
CREATE TABLE IF NOT EXISTS events (
  n INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, link TEXT, day TEXT NOT NULL DEFAULT '', hm TEXT NOT NULL DEFAULT '',
  got TEXT, status TEXT NOT NULL DEFAULT 'open', alerted INTEGER NOT NULL DEFAULT 0, reminded INTEGER NOT NULL DEFAULT 0, detected TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS giveaways (
  n INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL UNIQUE, ends TEXT, prize TEXT, runner_prizes TEXT, rules TEXT, reminded INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS giveaway_entries (
  giveaway_n INTEGER NOT NULL, handle TEXT NOT NULL, liked INTEGER NOT NULL DEFAULT 0, tagged INTEGER NOT NULL DEFAULT 0, follows INTEGER NOT NULL DEFAULT 0,
  eligible INTEGER NOT NULL DEFAULT 0, source TEXT, added TEXT NOT NULL, PRIMARY KEY (giveaway_n, handle));
CREATE TABLE IF NOT EXISTS giveaway_draws (
  id INTEGER PRIMARY KEY AUTOINCREMENT, giveaway_n INTEGER NOT NULL, method TEXT NOT NULL, seed TEXT, entrants INTEGER, winners TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'recorded', created TEXT NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS seen (source TEXT NOT NULL, key TEXT NOT NULL, first_seen TEXT NOT NULL, PRIMARY KEY (source, key));
CREATE TABLE IF NOT EXISTS mention_replies (
  tweet_id TEXT PRIMARY KEY, handle TEXT, text TEXT, reply TEXT, language TEXT,
  status TEXT NOT NULL DEFAULT 'claimed', reply_tweet_id TEXT, created TEXT NOT NULL);
"""

_lock = threading.RLock()


def topic_key(text):
    """'The NEW backpack!' -> 'backpack'. Order and small words do not matter; a short stable key."""
    words = [w for w in re.findall(r"[a-z0-9]+", str(text).lower()) if w not in STOP and len(w) > 1]
    return " ".join(sorted(set(words)))[:200]


def _tokens(key):
    return set(key.split())


def similar(a, b):
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    return len(ta & tb) / float(len(ta | tb)) >= SIMILAR


def now_iso(now=None):
    return (now or datetime.datetime.utcnow()).strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path=None):
        self.path = path or os.environ.get("PIXIN_TRACKER_DB") or DB_PATH
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with _lock:
            con = self._con()
            con.executescript(SCHEMA)
            for col in ("ALTER TABLE articles ADD COLUMN rev INTEGER NOT NULL DEFAULT 0", "ALTER TABLE articles ADD COLUMN edited TEXT", "ALTER TABLE articles ADD COLUMN level TEXT", "ALTER TABLE articles ADD COLUMN videos TEXT", "ALTER TABLE amas ADD COLUMN date_source TEXT", "ALTER TABLE transcripts ADD COLUMN retries INTEGER NOT NULL DEFAULT 0"):     # additive migrations
                try:
                    con.execute(col)
                except sqlite3.OperationalError:
                    pass                                                                                                           # the column is already there
            con.commit()
            con.close()

    def _con(self):
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def _run(self, sql, params=(), many=False):
        with _lock:
            con = self._con()
            try:
                cur = con.execute(sql, params)
                rows = cur.fetchall() if many else None
                return rows, cur.lastrowid
            finally:
                con.close()

    def all(self, sql, params=()):
        return [dict(r) for r in self._run(sql, params, many=True)[0]]

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def exec(self, sql, params=()):
        return self._run(sql, params)[1]

    # ---- meta ----
    def get(self, key, default=None):
        r = self.one("SELECT value FROM meta WHERE key = ?", (key,))
        return r["value"] if r else default

    def put(self, key, value):
        self.exec("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))

    # ---- counters: atomic, with a HARD cap ----
    def take(self, day, name, cap):
        """Count one use of `name` today if the cap allows it. Returns (allowed, used_after). The counter is incremented BEFORE the call is made,
        inside one transaction, so a crash can never let a call through uncounted."""
        with _lock:
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute("SELECT n FROM counters WHERE day = ? AND name = ?", (day, name)).fetchone()
                n = row["n"] if row else 0
                if n >= cap:
                    con.execute("COMMIT")
                    return False, n
                con.execute("INSERT INTO counters (day, name, n) VALUES (?, ?, 1) ON CONFLICT(day, name) DO UPDATE SET n = n + 1", (day, name))
                con.execute("COMMIT")
                return True, n + 1
            finally:
                con.close()

    def give_back(self, day, name):
        """Undo one counted use. A refused rate-limit call must not spend the daily cap. Never goes below zero."""
        with _lock:
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute("SELECT n FROM counters WHERE day = ? AND name = ?", (day, name)).fetchone()
                n = row["n"] if row else 0
                if n > 0:
                    con.execute("UPDATE counters SET n = ? WHERE day = ? AND name = ?", (n - 1, day, name))
                con.execute("COMMIT")
                return max(0, n - 1)
            finally:
                con.close()

    def used(self, day, name):
        r = self.one("SELECT n FROM counters WHERE day = ? AND name = ?", (day, name))
        return r["n"] if r else 0

    # ---- ledger / ideas: no repeats ----
    def covered(self, topic):
        """The ledger row or covered idea that already covers this topic, or None."""
        key = topic_key(topic)
        if not key:
            return None
        for r in self.all("SELECT id, date, platform, link, topic, topic_key FROM ledger"):
            if similar(key, r["topic_key"]):
                return r
        return None

    def add_ledger(self, date, platform, link, topic, item_id=None, source="approved"):
        return self.exec("INSERT INTO ledger (date, platform, link, topic, topic_key, item_id, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (date, platform, link or "", topic, topic_key(topic), item_id, source))

    def add_idea(self, text, source, needs=None, notes=None, covered=False, ledger_id=None, now=None):
        key = topic_key(text)
        if not key or self.is_too_basic(text):
            return None
        have = self.one("SELECT id FROM ideas WHERE text_key = ?", (key,))
        if have:
            return have["id"]
        return self.exec("INSERT INTO ideas (text, text_key, source, covered, ledger_id, needs, notes, added) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (text, key, source, 1 if covered else 0, ledger_id, needs, notes, now_iso(now)))

    def ideas(self, uncovered_only=True, needs_ok=None):
        rows = self.all("SELECT * FROM ideas ORDER BY id")
        terms = self.too_basic_terms()
        out = []
        for r in rows:
            if rules.basic_hit(r["text"], terms):
                continue                                   # on the never-post list: the idea bank never suggests it
            if uncovered_only and r["covered"]:
                continue
            if needs_ok is True and r["needs"]:
                continue
            if needs_ok is False and not r["needs"]:
                continue
            out.append(r)
        return out

    # ---- the "too basic, never post" list ----
    def add_too_basic(self, term, note="", now=None):
        key = topic_key(term)
        if not key:
            return None
        have = self.one("SELECT id FROM too_basic WHERE term_key = ?", (key,))
        if have:
            return have["id"]
        return self.exec("INSERT INTO too_basic (term, term_key, note, added) VALUES (?, ?, ?, ?)", (term.strip(), key, note, now_iso(now)))

    def too_basic_list(self):
        return self.all("SELECT * FROM too_basic ORDER BY id")

    def too_basic_terms(self):
        return [r["term"] for r in self.too_basic_list()]

    def is_too_basic(self, text):
        return rules.basic_hit(text, self.too_basic_terms())

    def mark_idea_covered(self, idea_id, ledger_id):
        self.exec("UPDATE ideas SET covered = 1, ledger_id = ? WHERE id = ?", (ledger_id, idea_id))

    # ---- items (the drafts) ----
    def add_item(self, day, slot, kind, platform, topic, text, link="", writer="", checker="", flags=None, payload=None, idea_id=None, now=None):
        return self.exec(
            "INSERT INTO items (day, slot, kind, platform, topic, topic_key, text, link, flags, writer, checker, payload, created, idea_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (day, slot, kind, platform, topic, topic_key(topic), text, link or "", json.dumps(flags or []), writer, checker,
             json.dumps(payload) if payload is not None else None, now_iso(now), idea_id))

    def item(self, item_id):
        r = self.one("SELECT * FROM items WHERE id = ?", (item_id,))
        return self._decode(r)

    @staticmethod
    def _decode(r):
        if not r:
            return None
        r["flags"] = json.loads(r["flags"] or "[]")
        r["payload"] = json.loads(r["payload"]) if r.get("payload") else None
        return r

    def items_for(self, day, status=None):
        sql, params = "SELECT * FROM items WHERE day = ?", [day]
        if status:
            sql += " AND status = ?"
            params.append(status)
        return [self._decode(r) for r in self.all(sql + " ORDER BY COALESCE(number, 9999), id", tuple(params))]

    def number_items(self, day):
        """One number per item for the whole day, given once and never changed or reused: a new pending item gets the next free number (1, 2, 3 ... in order), an item that already has
        its number keeps it, so what the owner saw in an earlier list ("show 3", "yes 3") always means the same item. Older releases renumbered the pending items every time and left the
        old numbers on decided items; that duplicated numbers and "show 1" opened an older tweet. Such duplicates are repaired here (the pending item keeps the number, the decided
        one loses it). Returns the pending items."""
        for d in self.all("SELECT number FROM items WHERE day = ? AND number IS NOT NULL GROUP BY number HAVING COUNT(*) > 1", (day,)):
            rows = self.all("SELECT id FROM items WHERE day = ? AND number = ? ORDER BY (status = 'pending') DESC, id DESC", (day, d["number"]))
            for r in rows[1:]:
                self.exec("UPDATE items SET number = NULL WHERE id = ?", (r["id"],))
        row = self.one("SELECT COALESCE(MAX(number), 0) AS m FROM items WHERE day = ?", (day,))
        n = int((row or {}).get("m") or 0)
        for r in self.all("SELECT id FROM items WHERE day = ? AND status = 'pending' AND number IS NULL ORDER BY id", (day,)):
            n += 1
            self.exec("UPDATE items SET number = ? WHERE id = ?", (n, r["id"]))
        return self.items_for(day, "pending")

    def append_numbers(self, day, item_ids):
        """Gives these (new) items the next numbers of the day's list WITHOUT renumbering the ones the owner has already seen. -> {item id: number}"""
        row = self.one("SELECT COALESCE(MAX(number), 0) AS m FROM items WHERE day = ?", (day,))
        n = int((row or {}).get("m") or 0)
        out = {}
        for iid in item_ids:
            n += 1
            self.exec("UPDATE items SET number = ? WHERE id = ?", (n, iid))
            out[iid] = n
        return out

    def by_number(self, day, number):
        """The item with this number on the day's list (a pending one first, then the newest)."""
        r = self.one("SELECT * FROM items WHERE day = ? AND number = ? ORDER BY (status = 'pending') DESC, id DESC LIMIT 1", (day, number))
        return self._decode(r)

    def replace_number(self, old_id, new_id, now=None):
        """'redo N': the new item takes over the old item's number (so the owner's list keeps its numbers); the old one is rejected and loses the number."""
        old = self.item(old_id)
        if not old or not old.get("number"):
            return None
        self.exec("UPDATE items SET number = NULL, status = 'rejected', decided = ? WHERE id = ?", (now_iso(now), old_id))
        self.exec("UPDATE items SET number = ? WHERE id = ?", (old["number"], new_id))
        return old["number"]

    def set_status(self, item_id, status, now=None):
        self.exec("UPDATE items SET status = ?, decided = ? WHERE id = ?", (status, now_iso(now), item_id))

    def revise(self, item_id, text, writer=None, flags=None):
        self.exec("UPDATE items SET text = ?, revision = revision + 1, writer = COALESCE(?, writer), flags = COALESCE(?, flags), status = 'pending' WHERE id = ?",
                  (text, writer, json.dumps(flags) if flags is not None else None, item_id))

    def approved_posts(self, limit=60):
        """Approved items that are posts for the owner to publish by hand, newest decision first."""
        rows = self.all("SELECT * FROM items WHERE status = 'approved' AND kind IN ('post', 'news', 'thread', 'wiki_article', 'mention_reply') "
                        "ORDER BY decided DESC, id DESC LIMIT ?", (int(limit),))
        return [self._decode(r) for r in rows]

    def mark_posted(self, item_ids, today, now=None, link=None):
        """The owner posted these approved items: they leave 'Ready to post' and are logged in the ledger (date, platform, topic, link) so Pixin knows they went out.
        -> [the items that were marked]. Only approved items can be marked; asking twice does nothing."""
        done = []
        for iid in item_ids:
            it = self.item(iid)
            if not it or it["status"] != "approved":
                continue
            self.exec("UPDATE items SET status = 'posted', decided = ? WHERE id = ?", (now_iso(now), it["id"]))
            self.add_ledger(today, it["platform"], link or it["link"], it["topic"], item_id=it["id"], source="posted")
            done.append(it)
        return done

    def set_flags(self, item_id, flags, checker=None):
        self.exec("UPDATE items SET flags = ?, checker = COALESCE(?, checker) WHERE id = ?", (json.dumps(flags), checker, item_id))

    # ---- job runs: idempotent steps ----
    def step_done(self, day, step):
        r = self.one("SELECT status FROM runs WHERE day = ? AND step = ?", (day, step))
        return bool(r and r["status"] == "done")

    def step(self, day, step, status, detail="", now=None):
        t = now_iso(now)
        self.exec("INSERT INTO runs (day, step, status, detail, started, finished) VALUES (?, ?, ?, ?, ?, ?) "
                  "ON CONFLICT(day, step) DO UPDATE SET status = excluded.status, detail = excluded.detail, finished = excluded.finished",
                  (day, step, status, detail[:500], t, t))

    # ---- AMAs / live streams waiting for a transcript, the transcripts, and the pieces being collected ----
    def add_ama(self, vid, title, link, published, source, now=None, date_source=""):
        """date_source: where the date comes from: 'page' (the stream's own page: the real start), 'feed' (the YouTube feed: may be the day it was SCHEDULED), 'x' (the announcement post),
        'owner' (she set it), '' (unknown)."""
        if self.one("SELECT n FROM amas WHERE vid = ?", (vid,)):
            return None
        return self.exec("INSERT INTO amas (vid, title, link, published, source, detected, date_source) VALUES (?, ?, ?, ?, ?, ?, ?)", (vid, title[:200], link or "", published or "", source, now_iso(now), date_source or ""))

    def amas(self, status=None):
        sql, params = "SELECT * FROM amas", ()
        if status:
            sql, params = sql + " WHERE status = ?", (status,)
        return self.all(sql + " ORDER BY n", params)

    def ama(self, n):
        return self.one("SELECT * FROM amas WHERE n = ?", (int(n),))

    def set_ama(self, n, **fields):
        for k, v in fields.items():
            self.exec("UPDATE amas SET %s = ? WHERE n = ?" % k, (v, int(n)))

    def add_transcript(self, ama_n, text, parts=1, via="", now=None):
        tid = self.exec("INSERT INTO transcripts (ama_n, text, chars, parts, via, got) VALUES (?, ?, ?, ?, ?, ?)", (int(ama_n), text, len(text), parts, via, now_iso(now)))
        self.set_ama(ama_n, status="got", transcript_id=tid)
        return tid

    def transcript(self, tid):
        return self.one("SELECT * FROM transcripts WHERE id = ?", (int(tid),))

    def add_chunk(self, kind, ref, text, via="text", ts=None):
        self.exec("INSERT INTO intake (kind, ref, text, via, ts) VALUES (?, ?, ?, ?, ?)", (kind, str(ref), text, via, ts if ts is not None else time.time()))

    def chunks(self, kind, ref):
        return self.all("SELECT * FROM intake WHERE kind = ? AND ref = ? ORDER BY id", (kind, str(ref)))

    def open_chunk_refs(self, kind):
        """[(ref, time of the last piece)] for every collection that has pieces waiting."""
        return [(r["ref"], r["t"]) for r in self.all("SELECT ref, MAX(ts) AS t FROM intake WHERE kind = ? GROUP BY ref", (kind,))]

    def clear_chunks(self, kind, ref):
        self.exec("DELETE FROM intake WHERE kind = ? AND ref = ?", (kind, str(ref)))

    # ---- the owner's own articles (sent from the site's Pixin tab) ----
    def add_article(self, title_hint, source, images, now=None, level="", videos=None):
        return self.exec("INSERT INTO articles (title_hint, source, images, created, level, videos) VALUES (?, ?, ?, ?, ?, ?)",
                         ((title_hint or "")[:120], source, json.dumps(images or []), now_iso(now), level or "", json.dumps(videos or [])))

    def article(self, aid):
        r = self.one("SELECT * FROM articles WHERE id = ?", (int(aid),))
        if r:
            r["images"] = json.loads(r.get("images") or "[]")
            r["videos"] = json.loads(r.get("videos") or "[]")
            r["result"] = json.loads(r.get("result") or "null")
            r["edited"] = json.loads(r.get("edited") or "null")
        return r

    def set_article_edited(self, aid, edited):
        """The edited article BEFORE the pictures were placed (kept so 'article redo' can re-place the pictures without editing the text again)."""
        self.exec("UPDATE articles SET edited = ? WHERE id = ?", (json.dumps(edited), int(aid)))

    def bump_article(self, aid):
        self.exec("UPDATE articles SET rev = rev + 1, status = 'new' WHERE id = ?", (int(aid),))

    def next_article(self):
        r = self.one("SELECT id FROM articles WHERE status = 'new' ORDER BY id LIMIT 1")
        return self.article(r["id"]) if r else None

    def set_article(self, aid, status, result=None, error="", now=None):
        self.exec("UPDATE articles SET status = ?, result = ?, error = ?, done = ? WHERE id = ?", (status, json.dumps(result) if result is not None else None, error[:300], now_iso(now) if status in ("done", "failed") else None, int(aid)))

    # ---- the creators' posts read through xflux (the creator spotlight picks from here, no search needed) ----
    def add_creator_posts(self, handle, posts, now=None):
        n = 0
        for t in posts:
            n += 1 if self.exec("INSERT INTO creator_posts (handle, tid, text, likes, created, url, fetched) VALUES (?, ?, ?, ?, ?, ?, ?) "
                                "ON CONFLICT(handle, tid) DO UPDATE SET likes = excluded.likes, fetched = excluded.fetched",
                                (handle, t["id"], t["text"][:600], int(t.get("likes") or 0), t.get("created_at") or "", t.get("url") or "", now_iso(now))) is not None else 0
        return n

    def creator_posts(self, days=7, limit=40, now=None):
        """The best-liked recent posts of the listed creators, most liked first (a post's date comes from X; undated posts count as recent)."""
        since = ((now or datetime.datetime.utcnow()) - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
        return self.all("SELECT * FROM creator_posts WHERE (created = '' OR substr(created, 1, 10) >= ?) ORDER BY likes DESC, tid DESC LIMIT ?", (since, int(limit)))

    # ---- events (announced in the Pixels Post / on X): the date and start time (SAST), whether the owner was told, whether the day-of reminder went out (0 no, 1 sent, 2 missed) ----
    def add_event(self, key, title, link, day, hm, got="", now=None):
        if self.one("SELECT n FROM events WHERE key = ?", (key,)):
            return None
        return self.exec("INSERT INTO events (key, title, link, day, hm, got, detected) VALUES (?, ?, ?, ?, ?, ?, ?)", (key, title, link or "", day or "", hm or "", got or "", now_iso(now)))

    def events(self, status=None):
        sql, params = "SELECT * FROM events", ()
        if status:
            sql, params = sql + " WHERE status = ?", (status,)
        return self.all(sql + " ORDER BY n", params)

    def event(self, n):
        return self.one("SELECT * FROM events WHERE n = ?", (int(n),))

    def set_event(self, n, **fields):
        for k, v in fields.items():
            self.exec("UPDATE events SET %s = ? WHERE n = ?" % k, (v, int(n)))

    # ---- the monthly X giveaway (see giveaways.py for how the tables are used now and in P5) ----
    def add_giveaway(self, date, now=None):
        if self.one("SELECT n FROM giveaways WHERE date = ?", (date,)):
            return None
        return self.exec("INSERT INTO giveaways (date, rules, created) VALUES (?, ?, ?)", (date, json.dumps([]), now_iso(now)))

    def giveaways(self):
        return self.all("SELECT * FROM giveaways ORDER BY date, n")

    def giveaway(self, n):
        return self.one("SELECT * FROM giveaways WHERE n = ?", (int(n),))

    def giveaway_by_date(self, date):
        return self.one("SELECT * FROM giveaways WHERE date = ?", (date,))

    def set_giveaway(self, n, **fields):
        for k, v in fields.items():
            self.exec("UPDATE giveaways SET %s = ? WHERE n = ?" % k, (v, int(n)))

    def draw_for(self, giveaway_n, method, create=False, now=None):
        """The draw of this method for the giveaway: {id, method, winners: [{place, handle}], status, ...}. create=True makes an empty one."""
        r = self.one("SELECT * FROM giveaway_draws WHERE giveaway_n = ? AND method = ? ORDER BY id DESC LIMIT 1", (int(giveaway_n), method))
        if not r and create:
            did = self.exec("INSERT INTO giveaway_draws (giveaway_n, method, created) VALUES (?, ?, ?)", (int(giveaway_n), method, now_iso(now)))
            r = self.one("SELECT * FROM giveaway_draws WHERE id = ?", (did,))
        if r:
            r["winners"] = json.loads(r.get("winners") or "[]")
        return r

    def set_draw_winners(self, draw_id, winners):
        self.exec("UPDATE giveaway_draws SET winners = ? WHERE id = ?", (json.dumps(winners), int(draw_id)))

    # ---- feed items already seen ----
    def seen(self, source, key):
        return bool(self.one("SELECT 1 AS x FROM seen WHERE source = ? AND key = ?", (source, key)))

    def mark_seen(self, source, key, now=None):
        self.exec("INSERT OR IGNORE INTO seen (source, key, first_seen) VALUES (?, ?, ?)", (source, key, now_iso(now)))

    # ---- the seed: what Lizzy already covered and what she wants covered ----
    def seed(self):
        """Idempotent. The spec's ledger entry and idea backlog."""
        self.seed_basics()
        if self.get("seeded_v1") == "yes":
            return False
        lid = self.add_ledger("2026-11-15", "wiki + X thread", "https://www.pixelsdojo.xyz/pages/ama-recap-11-nov-2026", "AMA recap 11 Nov 2026", source="seed")
        backlog = [
            ("The new HUD", "lizzy", "screenshots"), ("The new backpack", "lizzy", "screenshots"), ("The new player controls", "lizzy", "screenshots"),
            ("The Neon Zone update", "lizzy", "screenshots"),
            ("AMA recap between 16 Sep and 11 Nov: first of the 2 missing AMAs", "lizzy", "transcript"),
            ("AMA recap between 16 Sep and 11 Nov: second of the 2 missing AMAs", "lizzy", "transcript"),
            ("Current community board requests round-up", "lizzy", "community_boards"),
            ("Honey wiki article", "coverage", None),
            ("Guilds wiki article", "coverage", "lizzy_input"), ("Chapters wiki article", "coverage", "lizzy_input"),
            ("Premium membership wiki article", "coverage", "lizzy_input"),
            ("Add summaries (meta descriptions) to the 19 wiki pages without one", "coverage", "site_edits"),
            ("Beef up the 9 thin wiki pages, beginner guides first", "coverage", "site_edits"),
            ("Merge the Staked App and How to Use the Stacked App duplicate", "coverage", "site_edits"),
        ]
        for text, src, needs in backlog:
            self.add_idea(text, src, needs=needs)
        self.add_idea("AMA recap 11 Nov 2026", "lizzy", covered=True, ledger_id=lid)
        self.put("seeded_v1", "yes")
        return True

    def seed_basics(self):
        """Idempotent. Beginner material that daily posts and the idea bank must never use (the owner's list, 16 Nov); grows with 'basic' replies."""
        if self.get("seeded_basics_v1") == "yes":
            return False
        for term, note in (("Clayum", "owner: too basic, never post"), ("starter resources", "owner: beginner material"), ("first day tasks", "owner: beginner material")):
            self.add_too_basic(term, note)
        self.put("seeded_basics_v1", "yes")
        return True
