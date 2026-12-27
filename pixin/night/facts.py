"""The facts for each slot, gathered by CODE (the wiki through the door, the Pixels Post feed, xflux). The AI never gathers anything: it only writes from
what is handed to it. When there are not enough facts for a slot, nothing is invented: the slot becomes a QUESTION to the owner."""
import datetime
import email.utils
import os
import re

from . import calendar, events as events_mod, news_topics

SITE = "https://www.pixelsdojo.xyz"
NEWS_PAGE = SITE + "/news"            # the site's own Pixels Post feed: news posts link here, never straight to Substack
EXAMPLES = [q.strip() for q in (os.environ.get("PIXIN_COMPANION_EXAMPLES") or "what is Honey used for|how do I craft a Fizzwick Table").split("|") if q.strip()]
FRESH_DAYS = 3
MIN_FACTS = 300           # characters of real facts needed before an article is written
FALLBACK_MARKERS = (
    "used up all the advanced wiki pages",
    "no events or news for the week-ahead",
)
FALLBACK_COOLDOWN_DAYS = 7


def repeat_fallback(store, ask, day):
    """True when this fallback question was already asked in the last FALLBACK_COOLDOWN_DAYS days."""
    low = (ask or "").lower()
    marker = next((m for m in FALLBACK_MARKERS if m in low), None)
    if not marker or not store:
        return False
    try:
        since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=FALLBACK_COOLDOWN_DAYS)).isoformat()
    except ValueError:
        return False
    for row in store.all("SELECT day, text FROM items WHERE kind = 'question' AND day >= ?", (since,)):
        if marker in (row.get("text") or "").lower():
            return True
    return False


def parse_date(s):
    try:
        d = email.utils.parsedate_to_datetime(s)
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


class Facts:
    def __init__(self, store, door, xflux, feed, day, log=None):
        self.store, self.door, self.xf, self.feed, self.day = store, door, xflux, list(feed or []), day
        self.log = log or (lambda m: None)
        self._pages = None
        self.used_slugs = set()
        self.used_news = set()
        self.skip_topics = set()                      # topics the owner threw away with 'redo N' (lower case): not picked again today

    # ---- the wiki ----
    def pages(self):
        if self._pages is None:
            try:
                self._pages = self.door.all_pages() if self.door else []
            except Exception as err:
                self.log("wiki door unavailable: %s" % str(err)[:120])
                self._pages = []
        return self._pages

    def page_text(self, slug):
        return (self.door.page(slug).get("text") or "") if self.door else ""

    def categories(self):
        cats = {}
        for p in self.pages():
            if p.get("category"):
                cats[p["category"]] = cats.get(p["category"], 0) + 1
        return sorted(cats, key=lambda c: -cats[c])

    # ---- the Pixels Post ----
    def fresh_news(self, within_days=FRESH_DAYS):
        now = datetime.datetime.now(datetime.timezone.utc)
        out = []
        for it in news_topics.expand_feed(self.feed):
            d = parse_date(it.get("published"))
            if d and (now - d).days > within_days:
                continue
            if it.get("is_ama"):
                continue
            if news_topics.topic_handled(self.store, it) or it["key"] in self.used_news or it["title"].lower() in self.skip_topics:
                continue
            out.append(it)
        return out

    # ---- the slots ----
    def tip(self, avoid_slugs=()):
        for p in self.pages():
            slug = p["slug"]
            if slug in avoid_slugs or slug in self.used_slugs or self.store.covered("wiki tip " + p["title"]) or ("wiki tip " + p["title"]).lower() in self.skip_topics:
                continue
            if str(p.get("difficulty") or "Beginner").lower() == "beginner" or self.store.is_too_basic(p["title"]) or self.store.seen("tip-basic", slug):
                continue                                   # beginner pages stay on the wiki's beginner pages: daily posts are for mid to advanced players
            text = self.page_text(slug)
            if len(text) < MIN_FACTS:
                continue
            self.used_slugs.add(slug)
            return {"ok": True, "topic": "wiki tip " + p["title"], "link": "%s/pages/%s" % (SITE, slug), "slug": slug,
                    "facts": "Wiki page: %s\nAddress: %s/pages/%s\n%s" % (p["title"], SITE, slug, text[:1800]),
                    "instruction": "Write ONE useful tip for Pixels players taken from this wiki page. End with the page address.", "audience": "advanced"}
        return {"ok": False, "topic": "wiki tip", "ask": "I have used up all the advanced wiki pages for tips. Which advanced topic should I cover next? Type: note N: <topic>"}

    def beginner_tip(self):
        """The weekly Beginner tip: a beginner-level wiki page (these are the ones the other slots never use). The too-basic list does not apply: basics are the point."""
        for p in self.pages():
            slug = p["slug"]
            if slug in self.used_slugs or self.store.covered("beginner tip " + p["title"]) or ("beginner tip " + p["title"]).lower() in self.skip_topics:
                continue
            if str(p.get("difficulty") or "Beginner").lower() != "beginner":
                continue
            text = self.page_text(slug)
            if len(text) < MIN_FACTS:
                continue
            self.used_slugs.add(slug)
            return {"ok": True, "topic": "beginner tip " + p["title"], "link": "%s/pages/%s" % (SITE, slug), "slug": slug, "audience": "beginner",
                    "facts": "Wiki page: %s\nAddress: %s/pages/%s\n%s" % (p["title"], SITE, slug, text[:1800]),
                    "instruction": "Write ONE friendly, simple tip for players who are NEW to Pixels, taken from this wiki page. Plain words, one clear step or fact. End with the page address."}
        return {"ok": False, "topic": "beginner tip", "ask": "I have used up all the beginner wiki pages for tips. Which beginner topic should I cover next? Type: note N: <topic>"}

    def daily(self):
        news = self.fresh_news()
        if news:
            it = news[0]
            self.used_news.add(it["key"])
            source = it.get("source_title") or it["title"]
            return {"ok": True, "topic": it["title"], "link": NEWS_PAGE, "news_key": it["key"], "news_item": it,
                    "facts": "From the Pixels Post (the game team's official newsletter, so this is confirmed news). The news page is %s\nIssue: %s\nTopic: %s\n%s" % (NEWS_PAGE, source, it["title"], it["text"][:1800]),
                    "instruction": "Write ONE short post about THIS topic only. Say it is from the Pixels Post. Stay under 280 characters. The one link is %s" % NEWS_PAGE, "audience": "any"}
        return self.tip()

    def companion_promo(self):
        week = "%s-W%02d" % calendar.datetime.date.fromisoformat(self.day).isocalendar()[:2]
        for q in EXAMPLES:
            if self.store.is_too_basic(q):
                continue
            topic = "companion promo: " + q
            if self.store.covered(topic + " " + week) or self.store.covered(topic) or (topic + " " + week).lower() in self.skip_topics:
                continue
            try:
                r = self.door.lookup(q)
            except Exception as err:
                self.log("game_lookup failed: %s" % str(err)[:100])
                break
            if not r.get("found"):
                continue
            src = "; ".join("%s: %s" % (s.get("type"), s.get("title")) for s in (r.get("sources") or [])[:3])
            return {"ok": True, "topic": topic + " " + week, "link": SITE + "/companion",
                    "facts": "The Pixels Dojo Companion answers Pixels questions from the game's own data.\nExample question: %s\nIts answer: %s\nSources: %s\nAddress: %s/companion" % (q, r.get("answer", "")[:600], src, SITE),
                    "instruction": "Write ONE post promoting the Companion, using this real example question and answer. End with the Companion address.", "audience": "any"}
        return {"ok": False, "topic": "Companion promo", "ask": "I could not get a fresh example answer from the Companion. Send me a question to show off. Type: note N: <question>"}

    def nft_promo(self):
        week = "%s-W%02d" % calendar.datetime.date.fromisoformat(self.day).isocalendar()[:2]
        return {"ok": True, "topic": "NFT printing promo " + week, "link": SITE + "/merch",
                "facts": "Pixels Dojo prints merch with your own Pixels NFTs on it. Start at the Merch page: %s/merch" % SITE,
                "instruction": "Write ONE short post promoting NFT merch printing at Pixels Dojo. End with the Merch address. Do not name products or prices.", "audience": "any"}

    def week_ahead(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        events = [it for it in self.feed if it.get("is_event") and (parse_date(it.get("published")) or now) > now - datetime.timedelta(days=10)]
        lines = ["- %s" % it["title"] for it in events[:5]]
        today = datetime.date.fromisoformat(self.day)
        for r in events_mod.upcoming(self.store, today, 7):                  # events with a date (read from the announcement or given by the owner)
            line = "- Event: %s, %s" % (r["title"], events_mod.when_text(r))
            if line not in lines:
                lines.insert(0, line)
        recent = self.store.all("SELECT topic, date FROM ledger WHERE date >= ? ORDER BY id DESC LIMIT 5", ((now - datetime.timedelta(days=7)).strftime("%Y-%m-%d"),))
        lines += ["- we covered: %s" % r["topic"] for r in recent]
        if not lines:
            return {"ok": False, "topic": "week ahead", "ask": "I have no events or news for the week-ahead post. What is happening this week? Type: note N: <what is on>"}
        return {"ok": True, "topic": "week ahead " + self.day, "link": SITE,
                "facts": "Events and news from the Pixels Post and our own coverage (the news page is %s):\n" % NEWS_PAGE + "\n".join(lines),
                "instruction": "Write ONE 'week ahead' post: what is coming up and what is new. Only use the items listed.", "audience": "any"}

    def creator_spotlight(self):
        """The best-liked recent post of the creators the owner listed (their timelines were read at night; no search needed)."""
        from . import creator_feed, creators as creators_mod
        ask_tail = "Which creator post was the best this week? reply note N: <handle and link>"
        if not self.xf or not self.xf.key:
            return {"ok": False, "topic": "creator spotlight", "ask": "I cannot read X right now, so I cannot find a creator to spotlight. " + ask_tail}
        if not creators_mod.get(self.store):
            return {"ok": False, "topic": "creator spotlight", "ask": "My creator list is empty. Add creators (their X handles) in the admin page, Pixin tab, and I will read their posts. " + ask_tail}
        from . import dojo_picks
        asof = datetime.datetime.combine(datetime.date.fromisoformat(self.day), datetime.time(12, 0))              # the night job's own day (not the wall clock)
        best = None
        ranked = dojo_picks.candidates(self.store, self.door, self.day, days=8)
        for r in ranked:
            if self.store.covered("creator spotlight " + r["tid"]) or ("creator spotlight " + r["tid"]).lower() in self.skip_topics:
                continue
            best = r
            break
        if not best:
            for r in self.store.creator_posts(days=8, now=asof):
                if r["text"].startswith("@") or self.store.covered("creator spotlight " + r["tid"]) or ("creator spotlight " + r["tid"]).lower() in self.skip_topics:
                    continue
                if dojo_picks.is_spam(r["text"]):
                    continue
                best = r
                break
        if not best:
            return {"ok": False, "topic": "creator spotlight", "ask": "None of the %d creators on my list has a new post I can spotlight yet. " % len(creators_mod.get(self.store)) + ask_tail}
        handle, url = best["handle"], best["url"] or ("https://twitter.com/%s/status/%s" % (best["handle"], best["tid"]))
        lang, summary = dojo_picks.describe(best["text"])
        facts = "Creator: @%s\nTheir post (%s): %s\nLikes: %s\nLanguage: %s" % (handle, url, best["text"][:400], best["likes"], lang)
        if lang != "en" and summary:
            facts += "\nEnglish summary: %s" % summary
        return {"ok": True, "topic": "creator spotlight " + best["tid"], "link": SITE, "creator": handle,
                "facts": facts,
                "instruction": "Write ONE post spotlighting this creator's post. Tag the creator (@%s) in the first tweet and say what is good about their post. If the post is not in English, credit the creator in their language when natural and give English readers a clear summary. Never skip the post because of language." % handle,
                "audience": "any"}

    def hints(self):
        return self.tip()

    def wiki_article(self):
        for idea in self.store.ideas(needs_ok=True):
            if "wiki article" not in idea["text"].lower() and "article" not in idea["text"].lower():
                continue
            topic = re.sub(r"(?i)\s*wiki article\s*", "", idea["text"]).strip()
            facts = []
            try:
                r = self.door.lookup(topic)
                if r.get("found"):
                    facts.append("Game data (%s): %s" % ("; ".join("%s: %s" % (s.get("type"), s.get("title")) for s in (r.get("sources") or [])[:3]), r.get("answer", "")))
            except Exception as err:
                self.log("game_lookup failed: %s" % str(err)[:100])
            words = [w for w in re.findall(r"[a-z]+", topic.lower()) if len(w) > 3]
            for it in self.feed:
                if words and any(w in (it["title"] + " " + it["text"]).lower() for w in words):
                    facts.append("Pixels Post '%s' (%s): %s" % (it["title"], it["link"], it["text"][:900]))
                    if len(facts) >= 3:
                        break
            if idea.get("notes"):
                facts.append("From the owner: " + idea["notes"])
            body = "\n\n".join(facts)
            if len(body) < MIN_FACTS:
                return {"ok": False, "topic": idea["text"], "idea_id": idea["id"], "ask": "For the \"%s\" article I do not have enough information. Send me what you know. Type: note N: <what you know>" % topic}
            return {"ok": True, "topic": idea["text"], "idea_id": idea["id"], "facts": body, "link": "", "article_topic": topic, "audience": "advanced"}
        return {"ok": False, "topic": "wiki article", "ask": "I have no wiki article idea ready. Give me a topic. Type: note N: <topic>"}

    def new_topic_for_slot(self, slot, old_topic):
        """'redo N': the same slot, a NEW topic (never the one thrown away). -> the spec, or {"ok": False, "ask": why}. Slots with only one possible topic (the weekly promo, the week ahead) have no other."""
        old = str(old_topic or "").strip().lower()
        self.skip_topics.add(old)
        for _ in range(6):
            spec = self.for_slot(slot)
            if not spec.get("ok"):
                return spec
            if str(spec.get("topic") or "").strip().lower() != old:
                return spec
        return {"ok": False, "topic": old_topic, "ask": "There is no other topic for this post (it is always about the same thing). Use edit N: <what to change> to rewrite it."}

    def for_slot(self, slot):
        return {"daily": self.daily, "companion_promo": self.companion_promo, "nft_promo": self.nft_promo, "week_ahead": self.week_ahead,
                "creator_spotlight": self.creator_spotlight, "hints_or_board": self.hints, "beginner_tip": self.beginner_tip, "wiki_article_1": self.wiki_article,
                "wiki_article_2": self.wiki_article}[slot]()
