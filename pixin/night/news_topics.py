"""Split a Pixels Post newsletter into distinct topics. Code does the split; the writer only sees one topic's facts.

A newsletter that covers land rentals, HUD changes and a new event becomes several focused items. A single-topic
issue stays one item. YouTube AMAs are not split here: they keep their own 1 thread + 1 recap flow.
"""
import re

from . import sources, store as store_mod

MAX_TOPICS = 6
MIN_TOPIC_CHARS = 40

# Distinct newsletter themes. A section is tagged with the first family whose words appear.
FAMILIES = (
    ("land-rentals", re.compile(r"\b(land rentals?|rent(?:ing)? (?:a |your )?land|land lease|lease(?:d|s)? land)\b", re.I)),
    ("hud", re.compile(r"\b(hud|heads[- ]up display|interface|ui update)\b", re.I)),
    ("events", re.compile(r"\b(event|festival|tournament|competition|contest)\b", re.I)),
    ("shop", re.compile(r"\b(shop|store|price|coins? cost)\b", re.I)),
    ("quests", re.compile(r"\b(quest|quests|mission)\b", re.I)),
    ("pets", re.compile(r"\b(pet|pets)\b", re.I)),
    ("guilds", re.compile(r"\b(guild|guilds)\b", re.I)),
)

HEADING = re.compile(r"(?m)^(?:#{1,3}\s+|[A-Z][A-Za-z0-9 /&'-]{2,40}:)\s*(.+)$")
NUMBERED = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*])\s+(.+)$")


def _slug(text):
    words = re.findall(r"[a-z0-9]+", str(text).lower())
    return "-".join(words[:6]) or "topic"


def _headline(text, fallback=""):
    """A short topic title from the first sentence, or the fallback family/issue title."""
    blob = re.sub(r"\s+", " ", str(text or "")).strip()
    sent = re.split(r"(?<=[.!?])\s+", blob)[0].strip(" .") if blob else ""
    title = sent or str(fallback or "").strip()
    if len(title) > 70:
        title = title[:67].rstrip() + "…"
    return title


def family_of(text):
    blob = text or ""
    for name, rx in FAMILIES:
        if rx.search(blob):
            return name
    return ""


def _chunks_from_headings(text):
    lines = (text or "").splitlines()
    chunks, cur_title, cur = [], "", []
    for line in lines:
        m = HEADING.match(line.strip())
        if m and len(line.strip()) < 80:
            if cur and (cur_title or "".join(cur).strip()):
                chunks.append((cur_title, " ".join(cur).strip()))
            cur_title, cur = (m.group(1) or line).strip(" :"), []
        else:
            cur.append(line.strip())
    if cur and (cur_title or "".join(cur).strip()):
        chunks.append((cur_title, " ".join(cur).strip()))
    return [(t, b) for t, b in chunks if len(b) >= MIN_TOPIC_CHARS or t]


def _chunks_from_families(text):
    """Group sentences by the first matching topic family. Used when the issue has no headings."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]
    groups, order = {}, []
    leftover = []
    for sent in sentences:
        fam = family_of(sent)
        if not fam:
            leftover.append(sent)
            continue
        if fam not in groups:
            groups[fam] = []
            order.append(fam)
        groups[fam].append(sent)
    if leftover and order:
        groups[order[0]].extend(leftover)
    elif leftover:
        return []
    return [(_headline(" ".join(groups[fam]), fam.replace("-", " ")), " ".join(groups[fam])) for fam in order if groups[fam]]


def split_topics(item):
    """One Pixels Post item -> [{key, title, text, source_key, source_title, link, published, is_ama, is_event}].

    AMAs stay one topic. A single-theme issue stays one topic. Distinct themes become separate topics.
    """
    item = dict(item or {})
    source_key = item.get("key") or item.get("link") or item.get("title") or "news"
    title = item.get("title") or "Pixels Post"
    text = item.get("text") or ""
    base = {
        "source_key": source_key,
        "source_title": title,
        "link": item.get("link") or "",
        "published": item.get("published") or "",
        "is_ama": bool(item.get("is_ama") or sources.is_ama(item)),
        "is_event": bool(item.get("is_event") or sources.is_event(item)),
    }
    if base["is_ama"]:
        return [dict(base, key=source_key, title=title, text=text, topic_slug="ama")]

    chunks = _chunks_from_headings(text)
    family_chunks = _chunks_from_families(text)
    if len(family_chunks) >= 2:
        chunks = family_chunks
    elif len(chunks) < 2:
        chunks = [(title, text)]

    # Drop near-duplicate chunks and keep a stable order.
    out, seen = [], set()
    for raw_title, body in chunks[:MAX_TOPICS]:
        topic_title = (raw_title or title).strip() or title
        topic_text = (body or text).strip() or text
        fam = family_of(topic_title + " " + topic_text)
        slug = fam or _slug(topic_title)
        if slug in seen:
            continue
        seen.add(slug)
        key = source_key if len(chunks) < 2 and not fam else "%s::%s" % (source_key, slug)
        generic = {title.lower(), (fam or "").replace("-", " "), fam or ""}
        label = topic_title if topic_title.lower() not in generic else _headline(topic_text, title)
        out.append(dict(base, key=key, title=label[:120], text=topic_text, topic_slug=slug, family=fam))
    if not out:
        out.append(dict(base, key=source_key, title=title, text=text, topic_slug="topic"))
    # One remaining topic: keep the original issue key so old news-used marks still match.
    if len(out) == 1:
        out[0]["key"] = source_key
        out[0]["title"] = title
        out[0]["text"] = text
    return out


def expand_feed(feed):
    """Every newsletter as one or more topic items, newest first."""
    out = []
    for it in feed or []:
        out.extend(split_topics(it))
    return out


def topic_handled(store, topic):
    """True when this topic was already drafted, approved, posted or published."""
    key = topic.get("key") or ""
    title = topic.get("title") or ""
    source_key = topic.get("source_key") or key
    if store.seen("news-used", key):
        return True
    # An old whole-issue mark still counts when this is the only topic of that issue.
    if key == source_key and store.seen("news-used", source_key):
        return True
    if store.covered(title):
        return True
    tkey = store_mod.topic_key(title)
    if tkey:
        row = store.one(
            "SELECT id FROM items WHERE topic_key = ? AND status IN ('pending', 'approved', 'posted') LIMIT 1",
            (tkey,))
        if row:
            return True
    return False
