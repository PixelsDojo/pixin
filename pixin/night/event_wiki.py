"""Multi-creator fact-checked event wikis. Standard library only.

Takes 2+ creator posts about the same Pixels event or update, cross-checks claims across
sources, writes a clean English wiki draft, and appends a Credits & Creator Codes section.
Single-source wiki drafts are left to the existing flow.
"""
import os
import re

from . import dojo_picks, llm, rules, store as store_mod

try:
    import creator_codes
except ImportError:
    from pixin import creator_codes  # type: ignore

SEEN = "event-wiki"
CREDITS_HEADING = "Credits & Creator Codes"
EVENT_RE = re.compile(
    r"(?i)\b(event|festival|tournament|competition|contest|update|patch|season|"
    r"live now|starts?|opens?|weekend|drop|release)\b")
AMA_RE = re.compile(r"(?i)\b(ama|ask me anything|live stream)\b")
STOP = store_mod.STOP


def _handle(post):
    return creator_codes.normalize_handle(post.get("handle") or post.get("username") or "")


def _url(post):
    url = (post.get("url") or "").strip()
    if url.startswith("http"):
        return url
    handle, tid = _handle(post), str(post.get("tid") or post.get("id") or "")
    if handle and tid:
        return "https://twitter.com/%s/status/%s" % (handle, tid)
    return ""


def is_event_post(post):
    text = (post or {}).get("text") or ""
    if AMA_RE.search(text) and not EVENT_RE.search(text):
        return False
    if dojo_picks.is_spam(text):
        return False
    return bool(EVENT_RE.search(text)) and len(text.strip()) >= 24


def _tokens(text):
    words = [w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if w not in STOP and len(w) > 2]
    return set(words)


def _cluster_key(posts):
    shared = None
    for p in posts:
        tok = _tokens(p.get("text"))
        shared = tok if shared is None else (shared & tok)
    if shared:
        return " ".join(sorted(shared)[:8])
    blob = " ".join((p.get("text") or "") for p in posts)
    return store_mod.topic_key(blob)[:80]


def group_posts(posts):
    """Creator posts -> clusters of 2+ creators talking about the same event. One post stays out."""
    rows = []
    for p in posts or []:
        handle = _handle(p)
        if not handle or not is_event_post(p):
            continue
        rows.append(dict(p, handle=handle, url=_url(p), tokens=_tokens(p.get("text"))))
    clusters = []
    used = set()
    for i, a in enumerate(rows):
        if i in used:
            continue
        group = [a]
        handles = {a["handle"]}
        for j, b in enumerate(rows):
            if j <= i or j in used:
                continue
            if b["handle"] in handles:
                continue
            overlap = a["tokens"] & b["tokens"]
            if len(overlap) >= 2 or (EVENT_RE.search(a.get("text") or "") and EVENT_RE.search(b.get("text") or "")
                                     and len(overlap) >= 1):
                group.append(b)
                handles.add(b["handle"])
                used.add(j)
        if len(handles) >= 2:
            used.add(i)
            clusters.append(group)
    return clusters


def _sentences(text):
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    return [re.sub(r"\s+", " ", p).strip() for p in parts if len(p.strip()) >= 12]


def _claim_key(sentence):
    nums = tuple(re.findall(r"\d+(?:[.,]\d+)?", sentence))
    words = tuple(sorted(_tokens(sentence)))[:10]
    return nums, words


def _similar_claim(a, b):
    na, wa = _claim_key(a)
    nb, wb = _claim_key(b)
    if na and nb and na != nb:
        return False
    sa, sb = set(wa), set(wb)
    if not sa or not sb:
        return False
    return len(sa & sb) / float(len(sa | sb)) >= 0.45 or (na and na == nb and len(sa & sb) >= 2)


def cross_check(posts):
    """-> {confirmed: [...], uncertain: [...], sources: [...]}. Never invents a claim."""
    claims = []
    for p in posts:
        handle = _handle(p)
        for sent in _sentences(p.get("text") or ""):
            claims.append({"text": sent, "handle": handle, "url": _url(p)})
    confirmed, uncertain = [], []
    taken = set()
    for i, c in enumerate(claims):
        if i in taken:
            continue
        supporters = {c["handle"]}
        matched = [c]
        for j, other in enumerate(claims):
            if j <= i or j in taken:
                continue
            if other["handle"] == c["handle"]:
                continue
            if _similar_claim(c["text"], other["text"]):
                supporters.add(other["handle"])
                matched.append(other)
                taken.add(j)
        taken.add(i)
        row = {"text": c["text"], "handles": sorted(supporters), "sources": len(supporters)}
        if len(supporters) >= 2:
            confirmed.append(row)
        else:
            uncertain.append(row)
    return {"confirmed": confirmed, "uncertain": uncertain}


def credits_lines(posts, codes=None):
    """One credit line per contributing player. Creator code only when the directory lists it."""
    codes = codes if codes is not None else {}
    seen, lines = set(), []
    for p in posts:
        handle = _handle(p)
        if not handle or handle in seen:
            continue
        seen.add(handle)
        bits = ["@%s" % handle]
        url = _url(p)
        if url:
            bits.append(url)
        code = codes.get(handle) or ""
        if code:
            bits.append("creator code %s" % code)
        lines.append(" — ".join(bits) if len(bits) > 1 else bits[0])
    return lines


def credits_block(posts, codes=None):
    lines = credits_lines(posts, codes)
    body = "\n".join("- %s" % line for line in lines) if lines else "- (no contributing players listed)"
    return "## %s\n%s" % (CREDITS_HEADING, body)


def append_credits(article_text, posts, codes=None):
    text = (article_text or "").rstrip()
    if CREDITS_HEADING.lower() in text.lower():
        text = re.split(r"(?im)^##\s*Credits\s*&\s*Creator Codes\s*$", text)[0].rstrip()
    return text + "\n\n" + credits_block(posts, codes) + "\n"


def facts_text(posts, checked):
    lines = ["Creator posts about the same Pixels event. Use ONLY confirmed facts as facts.",
             "Flag every single-source claim as uncertain. Do not invent details.", ""]
    for p in posts:
        lines.append("SOURCE @%s %s" % (_handle(p), _url(p)))
        lines.append((p.get("text") or "")[:800])
        lines.append("")
    lines.append("CONFIRMED (said by 2 or more creators):")
    if checked["confirmed"]:
        for c in checked["confirmed"]:
            lines.append("- %s (sources: %s)" % (c["text"], ", ".join("@" + h for h in c["handles"])))
    else:
        lines.append("- none. Do not state a detail as confirmed.")
    lines.append("UNCERTAIN / SINGLE-SOURCE (flag these; do not invent extra detail):")
    if checked["uncertain"]:
        for c in checked["uncertain"]:
            lines.append("- %s (only @%s)" % (c["text"], c["handles"][0] if c["handles"] else "?"))
    else:
        lines.append("- none")
    return "\n".join(lines)


def _soul_voice():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, "SOUL.md")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return rules.baseline_voice()


def write_prompt(posts, checked):
    return (
        "TASK: EVENT WIKI\n"
        "Write a clean English wiki draft about this Pixels event or update.\n"
        "Use ONLY the facts below. Cross-check: a detail said by only one creator is uncertain.\n"
        "Do not invent numbers, dates, items or names.\n"
        "Reply in exactly this form:\n"
        "TITLE: <title>\n"
        "SUMMARY: <40 to 160 characters>\n"
        "TLDR: <one sentence>\n"
        "## <heading>\n"
        "<short paragraphs>\n"
        "- <short list items>\n"
        "If a claim is uncertain, put it under a heading Uncertain details and say it is single-source.\n"
        "Do NOT write a Credits section: the code adds Credits & Creator Codes.\n\n"
        "FACTS:\n%s" % facts_text(posts, checked)[:3500]
    )


def _fallback_article(posts, checked):
    title_bits = []
    for p in posts:
        m = EVENT_RE.search(p.get("text") or "")
        if m:
            title_bits.append(m.group(0).title())
            break
    title = "Pixels %s" % (title_bits[0] if title_bits else "event")
    confirmed = checked["confirmed"]
    uncertain = checked["uncertain"]
    tldr = confirmed[0]["text"] if confirmed else "Creators posted about this Pixels event; some details are still single-source."
    lines = ["TITLE: %s" % title,
             "SUMMARY: What creators reported about this Pixels event, with confirmed facts and flagged single-source claims.",
             "TLDR: %s" % tldr[:180],
             "## What creators confirmed"]
    if confirmed:
        for c in confirmed:
            lines.append("- %s" % c["text"])
    else:
        lines.append("No detail was repeated by two creators, so nothing is stated as confirmed.")
    lines.append("## Uncertain details")
    if uncertain:
        for c in uncertain:
            lines.append("- Single-source: %s" % c["text"])
    else:
        lines.append("No single-source claims were left over.")
    return "\n".join(lines)


def _blocks_from_text(text):
    from .runner import blocks_from_text
    return blocks_from_text(text)


def build_wiki(posts, codes=None, complete=None):
    """2+ creator posts -> wiki draft dict with Credits & Creator Codes at the bottom.
    -> {article, text, facts, checked, flags, writer}"""
    posts = [p for p in (posts or []) if _handle(p)]
    handles = {_handle(p) for p in posts}
    if len(handles) < 2:
        raise ValueError("a multi-creator wiki needs posts from 2 or more creators")
    if codes is None:
        codes = creator_codes.fetch_codes()
    checked = cross_check(posts)
    facts = facts_text(posts, checked)
    prompt = write_prompt(posts, checked)
    writer_name = "code/fallback"
    raw = ""
    fn = complete
    if fn is None:
        try:
            fn = llm.complete
        except Exception:
            fn = None
    if fn:
        try:
            res = fn(_soul_voice(), prompt, max_tokens=1400, temperature=0.3)
            raw = (res.get("text") if isinstance(res, dict) else str(res)) or ""
            if isinstance(res, dict) and res.get("provider"):
                writer_name = "%s/%s" % (res.get("provider"), res.get("model") or "")
        except Exception:
            raw = ""
    if "TITLE:" not in raw.upper() and "TITLE:" not in raw:
        raw = _fallback_article(posts, checked)
        writer_name = "code/fallback"
    text = append_credits(raw, posts, codes)
    title, summary, blocks = _blocks_from_text(text)
    if not any(b.get("type") == "h2" and CREDITS_HEADING.lower() in (b.get("text") or "").lower() for b in blocks):
        blocks.append({"type": "h2", "text": CREDITS_HEADING})
        blocks.append({"type": "ul", "items": credits_lines(posts, codes) or ["(no contributing players listed)"]})
    summary = rules.fit_summary(summary, title or "Pixels event", blocks)
    flags = []
    if checked["uncertain"]:
        flags.append("%d single-source claim(s) flagged as uncertain" % len(checked["uncertain"]))
    if not checked["confirmed"]:
        flags.append("no claim was repeated by two creators")
    article = {
        "title": title or "Pixels event",
        "summary": summary,
        "category": "Events",
        "difficulty": "Intermediate",
        "keywords": [w for w in re.findall(r"[A-Za-z]+", title or "event") if len(w) > 3][:4] or ["event"],
        "blocks": blocks,
    }
    return {"article": article, "text": text, "facts": facts, "checked": checked,
            "flags": flags, "writer": writer_name, "credits": credits_lines(posts, codes)}


def cluster_id(posts):
    handles = ",".join(sorted({_handle(p) for p in posts}))
    return (_cluster_key(posts) + "|" + handles)[:180]


def draft_cluster(store, day, posts, codes=None, complete=None):
    """Save one wiki_article item for a 2+ creator cluster. -> item id or None."""
    key = cluster_id(posts)
    if store.seen(SEEN, key):
        return None
    made = build_wiki(posts, codes=codes, complete=complete)
    article = made["article"]
    text = (article.get("title") or "Pixels event") + "\n" + (article.get("summary") or "")
    payload = {"facts": made["facts"][:3500], "article": article, "multi_creator": True,
               "credits": made["credits"], "uncertain": made["checked"]["uncertain"]}
    item_id = store.add_item(day, "event_wiki", "wiki_article", "wiki", "wiki: " + (article.get("title") or "event"),
                             text, writer=made["writer"], flags=made["flags"], payload=payload)
    store.mark_seen(SEEN, key)
    return item_id


def draft_from_store(store, day, codes=None, complete=None, log=None):
    """Look at recent creator posts and draft a wiki when 2+ creators cover the same event.
    -> list of item ids. Never raises."""
    log = log or (lambda m: None)
    try:
        posts = store.creator_posts(days=7, limit=80)
    except Exception as err:
        log("event wiki: could not read creator posts (%s)" % str(err)[:80])
        return []
    if codes is None:
        try:
            codes = creator_codes.fetch_codes()
        except Exception:
            codes = {}
    ids = []
    for group in group_posts(posts):
        try:
            iid = draft_cluster(store, day, group, codes=codes, complete=complete)
        except Exception as err:
            log("event wiki: draft failed (%s)" % str(err)[:100])
            continue
        if iid:
            ids.append(iid)
            log("event wiki: drafted '%s' from %d creators" % ((store.item(iid) or {}).get("topic"), len({_handle(p) for p in group})))
    return ids
