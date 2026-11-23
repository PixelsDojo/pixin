"""P3a-2b: a received AMA transcript -> an X thread and a wiki recap draft, for the next 04:30 list.
Code does the heavy lifting and the safety: the transcript is cut into parts, a model lists what was SAID in each part, code keeps only items marked CONFIRMED and
checks that every number appears in the transcript, a second pass condenses them into the FACTS. The thread and the article are written ONLY from those facts, then
checked by the code rules and the strict fact-checker (another provider). Anything unconfirmed, a leak or a plan without a date never reaches a post."""
import hashlib
import json
import math
import os
import re
import time

from . import ama as ama_mod, llm, rules, writer

CHUNK_CHARS = int(os.environ.get("PIXIN_AMA_CHUNK_CHARS", "20000") or 20000)
MAX_CALLS = int(os.environ.get("PIXIN_AMA_MAX_NOTE_CALLS", "24") or 24)
MAX_CHUNK_CHARS = 40000
FACTS_MAX = 3400                       # the writer sees 3500 characters of facts
HOST_DEFAULTS = {"heidi": "@heidichristne", "alricky": "@AlrickChewy"}
NEWS_PAGE_AMAS = "https://www.pixelsdojo.xyz/amas"
UNSURE = re.compile(r"\b(maybe|might|perhaps|hopefully|hope to|we hope|considering|thinking about|no date|not sure|tbd|to be decided|rumou?r|leak|don'?t know yet|"
                    r"not (?:yet )?confirmed|unconfirmed|eventually|at some point|one day|someday|potentially|probably|no promise)\b", re.I)
STAMP_LINE = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s*$")


# ---- who was there ----
def handles(store):
    try:
        extra = json.loads(store.get("host_handles") or "{}")
    except ValueError:
        extra = {}
    out = dict(HOST_DEFAULTS)
    out.update({k.lower(): v for k, v in extra.items()})
    return out


def set_handle(store, name, handle):
    try:
        extra = json.loads(store.get("host_handles") or "{}")
    except ValueError:
        extra = {}
    extra[name.lower()] = "@" + handle.lstrip("@")
    store.put("host_handles", json.dumps(extra))
    return extra[name.lower()]


def hosts_in(store, text):
    """[(name, handle or None)] for the hosts named in the transcript (a name must appear at least twice, so one stray word does not tag anybody)."""
    known = handles(store)
    names = list(dict.fromkeys(list(known) + ["luke"]))
    out = []
    for n in names:
        if len(re.findall(r"\b%s\b" % re.escape(n), text, re.I)) >= 2:
            out.append((n.capitalize() if n != "alricky" else "AlRicky", known.get(n)))
    return out


def find_handle(xf, name, store, log=print):
    """Luke's (or anybody's) handle from the @pixels_online posts: ONE xflux search, remembered. -> '@handle' or None."""
    if not (xf and xf.key) or xf.remaining() <= 6 or store.get("handle_lookup:" + name.lower()):
        return None
    store.put("handle_lookup:" + name.lower(), "tried")
    try:
        tweets, _, _ = xf.search("from:pixels_online %s" % name)
    except Exception as err:
        log("ama_content: could not look up %s's handle: %s" % (name, str(err)[:100]))
        return None
    for t in tweets:
        m = re.search(r"\b%s\b\W{0,3}\(?\s*(@\w{2,15})" % re.escape(name), t["text"], re.I) or re.search(r"(@\w{2,15})\)?\W{0,3}\(?%s\b" % re.escape(name), t["text"], re.I)
        if m and m.group(1).lower() != "@pixels_online":
            return set_handle(store, name, m.group(1))
    return None


# ---- the transcript -> confirmed notes ----
def clean(text):
    """A YouTube 'Show transcript' paste is timestamp lines and text lines: the timestamps go, the text is joined."""
    lines = [l.strip() for l in text.replace("\r", "\n").split("\n")]
    lines = [l for l in lines if l and not STAMP_LINE.match(l)]
    return re.sub(r"[ \t]+", " ", "\n".join(lines))


def chunk_text(text, size=None):
    """Parts of at most `size` characters cut at line ends. -> (parts, truncated)."""
    size = size or CHUNK_CHARS
    if len(text) > MAX_CALLS * size:
        size = min(MAX_CHUNK_CHARS, int(math.ceil(len(text) / float(MAX_CALLS))))
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) + 1 > size and cur:
            parts.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        parts.append(cur)
    truncated = len(parts) > MAX_CALLS
    return [p.strip() for p in parts[:MAX_CALLS]], truncated


NOTES_SYSTEM = "You are a careful note-taker for a Pixels (web3 farming game) community site. You list only what was actually SAID. You never add anything."


def notes_prompt(part, i, n, title):
    return ("TASK: AMA_NOTES\nBelow is part %d of %d of the transcript of the Pixels AMA '%s'. It has no speaker labels unless the text names the speaker. List the concrete things said as "
            "short bullet lines, one fact per line, keeping every number, date, item and name EXACTLY as said. Each line ends with one of: '| CONFIRMED' (the team states it as decided, live, "
            "released or dated), '| UNCONFIRMED' (a plan without a date, a hope, an idea being explored, a maybe, a leak, anything not final). For a community question that was answered write: "
            "'- Q: <question> A: <answer> | CONFIRMED' (or UNCONFIRMED). Skip greetings, jokes and chatter. No intro, only the lines.\n\nTRANSCRIPT PART:\n%s" % (i, n, title, part))


def parse_notes(text):
    """Lines marked CONFIRMED, minus anything that sounds unsure. -> [str]"""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*[-*•]\s*(.+?)\s*\|\s*(CONFIRMED|UNCONFIRMED)\s*\.?\s*$", line.strip(), re.I)
        if not m or m.group(2).upper() != "CONFIRMED":
            continue
        note = m.group(1).strip()
        if len(note) < 15 or UNSURE.search(note):
            continue
        out.append(note)
    return out


def verified(notes, transcript):
    """Every number in a note must be in the transcript (the model cannot invent one). -> (kept, dropped count)"""
    have = rules._numbers(transcript)
    kept = [n for n in notes if rules._numbers(n) <= have]
    return kept, len(notes) - len(kept)


def dedupe(notes):
    seen, out = set(), []
    for n in notes:
        key = re.sub(r"[^a-z0-9]+", " ", n.lower()).strip()[:90]
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def condense(notes, log=print):
    body = "\n".join("- " + n for n in notes)
    if len(body) <= FACTS_MAX - 400:
        return notes
    res = llm.complete(NOTES_SYSTEM, "TASK: AMA_CONDENSE\nCondense these AMA notes into at most %d characters. Keep every number, date, item and name exactly. Keep the most useful items for mid to advanced "
                       "players first. Drop duplicates. Same format: one '- ' line each, no other text.\n\n%s" % (FACTS_MAX - 400, body[:14000]), max_tokens=1200, temperature=0.1, log=log)
    out = [re.sub(r"^\s*[-*•]\s*", "", l).strip() for l in res["text"].splitlines() if re.match(r"^\s*[-*•]\s*\S", l)]
    out = [n for n in out if len(n) > 10]
    return out or notes[:20]


class PartCache:
    """The model's notes for each part of a transcript, kept in the tracker as they come in: a job that is stopped (a restart, a time limit) carries on from the parts it already has
    instead of starting over. Keyed by the transcript and the part's own text, so a changed transcript never reuses old notes."""
    def __init__(self, store, tid):
        self.store, self.prefix = store, "ama_notes:%s:" % tid

    def key(self, i, n, part):
        return "%s%d/%d:%s" % (self.prefix, i, n, hashlib.sha1(part.encode("utf-8", "replace")).hexdigest()[:12])

    def get(self, i, n, part):
        return self.store.get(self.key(i, n, part))

    def put(self, i, n, part, text):
        self.store.put(self.key(i, n, part), text)

    def clear(self):
        self.store.exec("DELETE FROM meta WHERE key LIKE ?", (self.prefix + "%",))


def gather_notes(transcript, title, log=print, cache=None):
    """-> (notes, info dict). A failing part (no model could answer) is skipped and counted; the rest still count. With a PartCache, the parts already read are reused (the job can be
    stopped and run again), and every part's time is logged so the log shows where it is. If the final condensing cannot be done, the first 20 notes are used."""
    text = clean(transcript)
    parts, truncated = chunk_text(text)
    notes, failed, dropped, reused = [], 0, 0, 0
    for i, part in enumerate(parts, 1):
        t0 = time.time()
        raw = cache.get(i, len(parts), part) if cache else None
        if raw is not None:
            reused += 1
            log("ama_content: part %d of %d: notes from an earlier run reused" % (i, len(parts)))
        else:
            try:
                res = llm.complete(NOTES_SYSTEM, notes_prompt(part, i, len(parts), title), max_tokens=900, temperature=0.1, log=log, role="reader", spread=i - 1)
            except llm.LLMUnavailable as err:
                failed += 1
                log("ama_content: part %d of %d could not be read by any model (%s)" % (i, len(parts), str(err)[:100]))
                continue
            raw = res["text"]
            if cache:
                cache.put(i, len(parts), part, raw)
            log("ama_content: part %d of %d read by %s in %d s" % (i, len(parts), res["provider"], time.time() - t0))
        kept, d = verified(parse_notes(raw), text)
        notes += kept
        dropped += d
    try:
        notes = condense(dedupe(notes), log)
    except llm.LLMUnavailable as err:
        log("ama_content: the notes could not be condensed by any model (%s): the first 20 are used" % str(err)[:100])
        notes = dedupe(notes)[:20]
    kept, d2 = verified(notes, text)
    return kept, {"parts": len(parts), "failed": failed, "dropped_numbers": dropped + d2, "truncated": truncated, "chars": len(text), "reused": reused}


def facts_text(title, when, hosts, notes, store):
    lines = ["Pixels AMA: %s (%s). Source: the AMA transcript. Only items the team confirmed are listed." % (title, when)]
    people = [("%s = %s" % (n, h)) if h else n for n, h in hosts]
    if people:
        lines.append("Hosts named in the AMA: " + ", ".join(people))
    lines.append("What was said (confirmed):")
    lines += ["- " + n for n in notes]
    lines.append("The AMA list on the site: " + NEWS_PAGE_AMAS)
    return "\n".join(lines)[:FACTS_MAX + 300]


# ---- what the checks compare with ----
EXCERPT_WINDOW = 170
AI_CHECK_CHARS = 6000                    # what the checker model reads (writer.CHECK_FACTS)


def excerpts_for(text, transcript, limit=2200):
    """The places in the transcript where the numbers, dates and names of the draft are said (about 340 characters around each, merged, at most `limit` characters in all), so the
    checker model sees the source of every claim and not only the short notes."""
    tr = clean(transcript)
    terms = sorted(rules._numbers(text), key=lambda x: -len(x))[:20]
    terms += [w for w in dict.fromkeys(re.findall(r"\b[A-Z][a-zA-Z]{3,}\b", text or "")) if w.lower() not in ("this", "that", "pixels", "tweet", "with", "from", "have", "what", "next")][:20]
    spans = []
    for term in terms:
        pat = r"(?<![\w.])%s(?![\w])" % re.escape(term) if term[0].isdigit() else r"\b%s\b" % re.escape(term)
        for m in list(re.finditer(pat, tr))[:2 if term[0].isdigit() else 1]:
            spans.append((max(0, m.start() - EXCERPT_WINDOW), min(len(tr), m.end() + EXCERPT_WINDOW)))
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    out, used = [], 0
    for a, b in merged:
        piece = tr[a:b].strip().replace("\n", " ")
        if used + len(piece) > limit:
            break
        out.append("..." + piece + "...")
        used += len(piece)
    return "\n".join(out)


def checker_facts(facts, transcript):
    """-> fn(draft text) -> (facts for the number check, facts for the checker model). The number check compares with the notes AND the WHOLE transcript (a number the team said anywhere is
    not invented). The checker model reads the notes plus the excerpts of the transcript around what the draft claims (it cannot read 60,000 characters; that is the right part)."""
    full = clean(transcript)

    def fn(text):
        room = max(400, AI_CHECK_CHARS - len(facts) - 120)
        ex = excerpts_for(text, full, room)
        ai = facts + ("\n\nTRANSCRIPT EXCERPTS (where the draft's numbers, dates and names are said; the source for the checks):\n" + ex if ex else "")
        return facts + "\n" + full, ai
    return fn


# ---- the X thread ----
def make_thread(facts, tags, log=print, basic_terms=None, check_facts=None):
    instruction = ("Write an X THREAD of 4 to 7 tweets recapping this Pixels AMA for mid to advanced players: the confirmed announcements first, then the most useful answers. "
                   "Tweet 1 is the hook and says it is the AMA recap. Do NOT write @handles yourself (code adds the hosts and the account). Only things listed in FACTS; every number "
                   "exactly as in FACTS. The only link is %s and it goes in the LAST tweet. Separate tweets with a line containing ---." % NEWS_PAGE_AMAS)
    return writer.make("ama_thread", instruction, facts, needs_tag=True, log=log, tags=tags, audience="any", check_facts=check_facts)


# ---- the wiki recap draft ----
ARTICLE_RULES = ("Rules: SEO: the TITLE is at most 65 characters and starts with 'Pixels AMA recap'; the SUMMARY is the meta description, 40 to 160 characters; the first block after the title is the "
                 "TLDR (one sentence); then at least three '## ' sections whose headings are what players would search for; then a section '## FAQ' with at least three '### <question>' "
                 "headings, each followed by a short answer paragraph. Internal links only as [text](/pages/slug) and only to pages listed under RELATED PAGES. Only confirmed things from FACTS, every "
                 "number exactly as in FACTS. No hype, no price talk, no leaks, nothing unconfirmed.")


def article_prompt(title, facts, related, outline, extra=""):
    return ("TASK: AMA_ARTICLE\nWrite a wiki recap article for Pixels Dojo about the Pixels AMA: %s. Reply in exactly this form:\nTITLE: <title>\nSUMMARY: <meta description>\nTLDR: <one sentence>\n"
            "## <heading>\n<short paragraphs>\n- <short list items>\n(and the FAQ section as described)\n%s\n%s\nStyle reference (the headings of the previous AMA recap): %s\n"
            "RELATED PAGES you may link: %s\n\nFACTS:\n%s" % (title, ARTICLE_RULES, extra, outline or "TL;DR, what was announced, answers, FAQ", related or "(none)", facts[:3500]))


def article_problems(article, facts):                      # facts: the notes, or (for the whole-transcript check) the notes plus the transcript
    probs = []
    blocks = article["blocks"]
    h2 = [b["text"] for b in blocks if b["type"] == "h2"]
    if not (40 <= len(article["summary"]) <= 160):
        probs.append("the SUMMARY is %d characters (needs 40 to 160)" % len(article["summary"]))
    if len(article["title"]) > 65 or not article["title"].lower().startswith("pixels ama recap"):
        probs.append("the TITLE must start with 'Pixels AMA recap' and be at most 65 characters (it is %d)" % len(article["title"]))
    if not any(b["type"] == "tldr" for b in blocks):
        probs.append("there is no TLDR line")
    if len(h2) < 3:
        probs.append("fewer than three '## ' sections")
    faq_i = next((i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].strip().lower().startswith("faq")), None)
    if faq_i is None or sum(1 for b in blocks[faq_i + 1:] if b["type"] == "h3") < 3:
        probs.append("the '## FAQ' section needs at least three '### question' headings with answers")
    body = " ".join(b.get("text") or " ".join(b.get("items") or []) for b in blocks)
    probs += rules.unsupported_facts(article["title"] + " " + article["summary"] + " " + body, facts)
    if UNSURE.search(body):
        probs.append("it contains unsure wording (%s): only confirmed things" % UNSURE.search(body).group(0))
    return probs


def make_article(title, facts, related, outline, categories, log=print, blocks_from_text=None, max_rewrites=2, check_facts=None):
    """-> {"article", "writer", "checker", "flags"}; raises writer.Dropped when it still fails after two rewrites."""
    system = writer.system_prompt()
    extra, last = "", ""
    for attempt in range(max_rewrites + 1):
        res = llm.complete(system, article_prompt(title, facts, related, outline, extra), max_tokens=1800, temperature=0.3, log=log)
        t, summary, blocks = blocks_from_text(res["text"])
        words = [w for w in re.findall(r"[A-Za-z]+", title) if len(w) > 3][:4] + ["Pixels AMA", "AMA recap"]
        cat = next((c for c in categories if "ama" in c.lower()), categories[0] if categories else "Guides")
        article = {"title": (t or title)[:200], "summary": summary[:160], "category": cat, "difficulty": "Beginner", "keywords": list(dict.fromkeys(words))[:8], "blocks": blocks}
        body_text = json.dumps(article)[:6000]
        cf_numbers, cf_ai = check_facts(body_text) if check_facts else (facts, facts)
        probs = article_problems(article, cf_numbers)
        checked = None
        if not probs:
            try:
                checked = writer.ai_check(body_text, cf_ai, res["provider"], audience="any")
            except llm.LLMUnavailable as err:
                raise writer.Dropped("no other provider could fact-check the article (%s)" % str(err)[:100])
            if checked.get("basic"):
                checked = dict(checked, ok=True, problems=[])
            if not checked["readable"]:
                raise writer.Dropped("the fact-checker's answer on the article could not be read")
            if not checked["ok"]:
                probs = ["fact-checker: " + p for p in checked["problems"]] or ["fact-checker: failed without saying why"]
        if not probs:
            return {"article": article, "writer": "%s/%s" % (res["provider"], res["model"]), "checker": checked["checker"], "flags": []}
        last = "; ".join(probs)[:240]
        log("ama_content: the article draft %d failed (%s)%s" % (attempt + 1, last[:140], "; rewriting" if attempt < max_rewrites else "; dropped"))
        extra = "FIX THESE PROBLEMS from your last draft: " + "; ".join(probs) + "\nWrite the whole article again using ONLY the facts.\n"
    raise writer.Dropped(last)
