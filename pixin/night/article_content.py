"""P3a-2c: the owner's own article (typed, pasted, a Word .docx / .txt / .md file) -> a Google-friendly wiki article. The owner's FACTS AND MEANING are kept:
the model may restructure and tighten, never add or change a fact. Code checks that no number or @handle appears that is not in her text, reports numbers of hers
that went missing, and the strict fact-checker (another provider) compares the result with her text. Pictures are stored for now (placed once the site's picture
upload is on). The result is a wiki DRAFT (never public); the share post comes through the normal post checks."""
import json
import os
import re

from . import llm, rules, writer, ama_content

SOURCE_MAX = 30000
ALLOWED_DIFFICULTY = ("Beginner", "Intermediate", "Advanced")
LEVELS = ALLOWED_DIFFICULTY                                                   # the "Level" of a "My article": the owner chooses it, an article is never refused for its level
SYSTEM = ("You are an editor for the Pixels Dojo wiki. You turn the owner's own text into a clear, Google-friendly article. You keep every fact, number, name and the meaning EXACTLY; "
          "you never add a fact, never change a claim, never remove one that matters. Simple, translator-friendly English. No hype, no price talk.")


IMG_LINE = re.compile(r"^\s*\[\[\s*IMG\s*(\d+)\s*(?::\s*(.*?))?\s*\]\]\s*$", re.I)


def pictures_note(names):
    if not names:
        return ""
    return ("PICTURES: the owner sent %d picture(s), in this order: %s. You cannot see them. Place each one exactly once, as its own line [[IMG n: short caption]] (n = 1 to %d) between paragraphs, "
            "next to the text that talks about it ('the screenshot', 'picture 2', 'as you can see'); a caption only repeats what her text says: no new facts, no numbers that are not in her text.\n"
            % (len(names), "; ".join("%d = %s" % (i, n[:50]) for i, n in enumerate(names, 1)), len(names)))


GENERIC_WORDS = {"screenshot", "screen", "shot", "screenshots", "image", "images", "img", "photo", "photos", "pic", "pics", "picture", "pictures", "capture", "snip", "untitled", "copy",
                 "download", "whatsapp", "at", "am", "pm", "final", "new", "unnamed", "file", "scan", "jpeg", "jpg", "png"}
STOP = {"a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are", "with", "by", "from", "this", "that", "it", "its", "my", "your", "paragraph", "paragraphs",
        "starts", "start", "starting", "section", "heading", "text", "under", "below", "after", "before", "next", "near", "beside", "inside", "about", "where", "line"}
WHERE_RE = re.compile(r"^\s*(under|below|after|beneath|inside|in|next to|near|beside|at)\s*[:\-]?\s*(.+)$", re.I)


def label_of(filename):
    """'Floating backpack.png' / 'floating_backpack-2.PNG' -> 'Floating backpack'. A camera or screenshot name ('Screenshot 2026-11-18 at 10.15.22', 'IMG_1234') has no label: ''."""
    base = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", (filename or "").strip())
    base = re.sub(r"[_\-\.]+", " ", base)
    base = re.sub(r"\s*\(\d+\)\s*$", "", base)                                  # "image (3)"
    base = re.sub(r"\s+", " ", base).strip()
    words = [w for w in re.findall(r"[A-Za-z]+", base)]
    if not words or all(w.lower() in GENERIC_WORDS for w in words):
        return ""
    base = re.sub(r"\s*\b\d{1,4}\s*$", "", base).strip()                        # a trailing counter ("Floating backpack 2")
    return (base[:1].upper() + base[1:]) if base else ""


def _tokens(text):
    out = set()
    for w in re.findall(r"[a-z0-9]+", str(text).lower()):
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w not in STOP and len(w) > 1:
            out.add(w)
    return out


def _block_text(b):
    return b.get("text") or " ".join(b.get("items") or [])


def find_target(blocks, phrase):
    """The block a picture belongs to: (index, 'heading'|'paragraph', score) or None. Only the body (before the FAQ) is searched; a heading wins a tie."""
    want = _tokens(phrase)
    if not want:
        return None
    faq_i = next((i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].strip().lower().startswith("faq")), len(blocks))
    best = None
    for i, b in enumerate(blocks[:faq_i]):
        if b["type"] not in ("h2", "h3", "p", "ul", "ol"):
            continue
        have = _tokens(_block_text(b))
        hit = len(want & have)
        score = hit / float(len(want))
        heading = b["type"] in ("h2", "h3")
        if score < 0.6 or (not heading and hit < 2 and len(want) > 1):
            continue
        key = (round(score, 3), 1 if heading else 0, -i)
        if best is None or key > best[0]:
            best = (key, i, "heading" if heading else "paragraph", score)
    return (best[1], best[2], best[3]) if best else None


def strip_markers(blocks):
    """The model's picture markers out of the text: -> (blocks without them, {n: position in those blocks}, {n: the model's caption}). Bad or repeated markers are dropped."""
    out, pos, caps = [], {}, {}
    for b in blocks:
        m = IMG_LINE.match(b.get("text") or "") if b.get("type") == "p" else None
        if not m:
            out.append(b)
            continue
        n = int(m.group(1))
        if n not in pos:
            pos[n] = len(out)
            caps[n] = (m.group(2) or "").strip()[:200]
    return out, pos, caps


def place_images(blocks, images, model_pos=None, model_caps=None, videos=()):
    """Puts the pictures AND the YouTube videos into the article: -> (blocks with {"type": "img", "n", "caption"} and {"type": "youtube", "n", "id", "caption"} blocks, {how}).
    The same rules for both: 1. the owner's "where" (e.g. 'under: The new floating backpack') wins; 2. else the LABEL is matched to a heading, or a paragraph, with the same words
    (a picture's label is its cleaned file name, a video's is its caption): directly under the heading / after the paragraph (the FAQ is never used); 3. a picture the model placed
    stays where the model put it; 4. else just before the FAQ. The caption is what the owner wrote, else the label (pictures), else the model's. `how` has int keys for pictures
    and 'v1', 'v2' ... for videos."""
    model_pos, model_caps = model_pos or {}, model_caps or {}
    faq_i = next((i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].strip().lower().startswith("faq")), len(blocks))
    entries = []
    for n, img in enumerate(images, 1):
        entries.append({"kind": "img", "n": n, "key": n, "label": label_of(img.get("name") or img.get("file") or ""), "where": (img.get("where") or "").strip(),
                        "caption": (img.get("caption") or "").strip(), "model": model_pos.get(n), "model_caption": model_caps.get(n, "")})
    for n, vid in enumerate(videos, 1):
        entries.append({"kind": "youtube", "n": n, "key": "v%d" % n, "id": vid.get("id"), "label": (vid.get("caption") or "").strip(), "where": (vid.get("where") or "").strip(),
                        "caption": (vid.get("caption") or "").strip(), "model": None, "model_caption": ""})
    plan, how = [], {}
    for order, e in enumerate(entries):
        m = WHERE_RE.match(e["where"]) if e["where"] else None
        phrase = (m.group(2) if m else e["where"]).strip(" \"'")
        target, kind = None, ""
        if phrase:
            t = find_target(blocks, phrase)
            if t:
                target, kind = t, "where"
        if target is None and e["label"]:
            t = find_target(blocks, e["label"])
            if t:
                target, kind = t, "label"
        if target is not None:
            index = target[0] + 1                                               # directly under the heading / after the paragraph
        elif e["model"] is not None and e["model"] <= len(blocks):
            index, kind = e["model"], "model"
        else:
            index, kind = faq_i, "fallback"
        if e["kind"] == "img":
            blk = {"type": "img", "n": e["n"], "caption": (e["caption"] or (e["label"] if e["kind"] == "img" else "") or e["model_caption"])[:200]}
        else:
            blk = {"type": "youtube", "n": e["n"], "id": e["id"]}
            if e["caption"]:
                blk["caption"] = e["caption"][:200]
        plan.append((index, order, blk))
        how[e["key"]] = kind
    out = list(blocks)
    for index, order, blk in sorted(plan, key=lambda p: (-p[0], -p[1])):         # from the back, so earlier indexes stay valid; same spot: pictures first, in order
        out.insert(index, blk)
    return out, how


def edit_prompt(title_hint, source, categories, related, extra=""):
    return ("TASK: ARTICLE_EDIT\nEdit the owner's text below into a wiki article. Reply in exactly this form:\nTITLE: <title, at most 65 characters, says what the article is about>\n"
            "SUMMARY: <meta description, 40 to 160 characters>\nCATEGORY: <one of: %s>\nDIFFICULTY: <Beginner, Intermediate or Advanced>\nKEYWORDS: <4 to 8 search keywords, comma separated>\n"
            "TLDR: <one sentence>\n## <heading>\n<short paragraphs>\n- <short list items>\n"
            "Rules: at least two '## ' sections whose headings are what players would search for; then a final section '## FAQ' with at least three '### <question>' headings, each followed by a short "
            "answer taken ONLY from the owner's text (if the text cannot answer a question do not ask it); keep her facts, numbers, names and meaning EXACTLY; add nothing that is not in her text; "
            "internal links only as [text](/pages/slug) and only to pages listed under RELATED PAGES.\n%s\nWorking title from the owner: %s\nRELATED PAGES you may link: %s\n\nOWNER'S TEXT:\n%s"
            % (", ".join(categories) or "Guides", extra, title_hint or "(none)", related or "(none)", source))


def parse(text, categories):
    """The model's answer -> (article dict without blocks' parse, fields). Lines TITLE/SUMMARY/TLDR are read by blocks_from_text; CATEGORY, DIFFICULTY and KEYWORDS here."""
    meta = {}
    keep = []
    for line in text.splitlines():
        m = re.match(r"^\s*(CATEGORY|DIFFICULTY|KEYWORDS)\s*:\s*(.+?)\s*$", line, re.I)
        if m:
            meta[m.group(1).upper()] = m.group(2)
        else:
            keep.append(line)
    cat = next((c for c in categories if c.lower() == (meta.get("CATEGORY") or "").lower()), categories[0] if categories else "Guides")
    diff = next((d for d in ALLOWED_DIFFICULTY if d.lower() == (meta.get("DIFFICULTY") or "").strip().lower()), "Intermediate")
    kws = [k.strip() for k in re.split(r"[,;]", meta.get("KEYWORDS") or "") if 2 < len(k.strip()) <= 40][:8]
    text2 = "\n".join(("\n%s\n" % l.strip()) if IMG_LINE.match(l) else l for l in keep)               # a picture marker is always a paragraph of its own
    return text2, cat, diff, kws


def problems_for(article, source):
    probs = []
    blocks = article["blocks"]
    h2 = [b["text"] for b in blocks if b["type"] == "h2"]
    if not (40 <= len(article["summary"]) <= 160):
        probs.append("the SUMMARY is %d characters (needs 40 to 160)" % len(article["summary"]))
    if not article["title"] or len(article["title"]) > 65:
        probs.append("the TITLE must be 1 to 65 characters (it is %d)" % len(article["title"]))
    if not any(b["type"] == "tldr" for b in blocks):
        probs.append("there is no TLDR line")
    if len(h2) < 2:
        probs.append("fewer than two '## ' sections")
    faq_i = next((i for i, b in enumerate(blocks) if b["type"] == "h2" and b["text"].strip().lower().startswith("faq")), None)
    if faq_i is None or sum(1 for b in blocks[faq_i + 1:] if b["type"] == "h3") < 3:
        probs.append("the '## FAQ' section needs at least three '### question' headings with answers")
    body = " ".join([article["title"], article["summary"]] + [b.get("text") or b.get("caption") or " ".join(b.get("items") or []) for b in blocks])
    probs += rules.unsupported_facts(body, source)
    return probs, body


def missing_numbers(body, source):
    """Numbers of the owner's text that are not in the article (reported, not a failure: she may have meant to cut them)."""
    have = rules._numbers(body)
    return sorted(n for n in rules._numbers(source) if n not in have and len(n) > 1)[:8]


def make_article(title_hint, source, categories, related, log, blocks_from_text, max_rewrites=2, images=(), level="", videos=()):
    """-> {"article", "writer", "checker", "flags"}; raises writer.Dropped when it still fails after two rewrites."""
    picture_names = [i.get("name") or i.get("file") or "" for i in images]
    extra, last = pictures_note(picture_names), ""
    for attempt in range(max_rewrites + 1):
        res = llm.complete(SYSTEM, edit_prompt(title_hint, source, categories, related, extra), max_tokens=3500, temperature=0.2, log=log)
        text, cat, diff, kws = parse(res["text"], categories)
        t, summary, blocks = blocks_from_text(text)
        blocks, model_pos, model_caps = strip_markers(blocks)                       # the checks see the TEXT only; the pictures are placed after they pass
        title_now = (t or title_hint or "")[:200]
        article = {"title": title_now, "summary": rules.fit_summary(summary, title_now, blocks), "category": cat, "difficulty": level or diff, "keywords": kws, "blocks": blocks}
        probs, body = problems_for(article, source)
        checked = None
        if not probs:
            try:
                checked = writer.ai_check(json.dumps(article)[:12000], source, res["provider"], limit=SOURCE_MAX + 2000, audience="any")
            except llm.LLMUnavailable as err:
                raise writer.Dropped("no other provider could fact-check the article (%s)" % str(err)[:100])
            if checked.get("basic"):
                checked = dict(checked, ok=True, problems=[])                       # her own article is never "too basic" for the daily-post rule
            if not checked["readable"]:
                raise writer.Dropped("the fact-checker's answer could not be read")
            if not checked["ok"]:
                probs = ["fact-checker: " + p for p in checked["problems"]] or ["fact-checker: failed without saying why"]
        if not probs:
            flags = []
            miss = missing_numbers(body, source)
            if miss:
                flags.append("numbers from your text that are not in the article: %s" % ", ".join(miss))
            base = dict(article, blocks=list(blocks))
            placed_blocks, how = place_images(blocks, list(images), model_pos, model_caps, list(videos)) if (images or videos) else (list(blocks), {})
            return {"article": dict(article, blocks=placed_blocks), "base": base, "model": {"pos": {str(k): v for k, v in model_pos.items()}, "caps": {str(k): v for k, v in model_caps.items()}},
                    "how": how, "writer": "%s/%s" % (res["provider"], res["model"]), "checker": checked["checker"], "flags": flags}
        last = "; ".join(probs)[:240]
        log("article: the draft %d failed (%s)%s" % (attempt + 1, last[:140], "; rewriting" if attempt < max_rewrites else "; dropped"))
        extra = pictures_note(picture_names) + "FIX THESE PROBLEMS from your last version: " + "; ".join(probs) + "\nEdit the owner's text again; add nothing that is not in her text.\n"
    raise writer.Dropped(last)
