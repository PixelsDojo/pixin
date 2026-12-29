"""Suggested edits to EXISTING wiki pages: at most 3 a night. Missing summaries first, then thin pages (beginner guides first).
Nothing changes on a page until the owner presses Approve in /admin/suggestions on the site (the door only stores the suggestion). Never deletes anything.
The text of a suggestion comes from the page itself (a summary) or from the game data (a new paragraph) and goes through the same number check and the
second-provider fact-check as every post."""
import json
import re

from . import llm, rules, writer

MAX_PER_NIGHT = 3
THIN_WORDS = 150                       # same line as the coverage map
SUMMARY_SYSTEM = "You write plain, factual meta descriptions for a game wiki. English. No hype, no emoji, no quotes."
INSERT_SYSTEM = "You add one short factual paragraph to an existing game wiki page. English. Plain words. No hype, no emoji, no markup."


def _pages_done(door):
    """-> {(slug, kind)} that already have a pending suggestion or were decided (a rejected one is never suggested again)."""
    try:
        rows = door.list_suggestions().get("suggestions") or []
    except Exception:
        return None
    return {(r.get("slug"), r.get("kind")) for r in rows}


def candidates(pages):
    """[(kind, page)]: no summary first (shortest page first: those need it most), then thin pages (Beginner first, then the thinnest)."""
    no_sum = [p for p in pages if len((p.get("summary") or "").strip()) < 40]
    no_sum.sort(key=lambda p: int(p.get("words") or 0))
    thin = [p for p in pages if int(p.get("words") or 0) < THIN_WORDS and p not in no_sum]
    thin.sort(key=lambda p: (0 if (p.get("difficulty") or "") == "Beginner" else 1, int(p.get("words") or 0)))
    return [("summary", p) for p in no_sum] + [("insert", p) for p in thin]


def anchor_of(text):
    """The last words of the page text (exact text from the page, one chunk): the new paragraph goes after the block that holds them."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) < 30:
        return ""
    tail = t[-70:]
    tail = tail[tail.find(" ") + 1:] if " " in tail[:20] and len(t) > 70 else tail
    return tail.strip()


def make_summary(page, text, log):
    prompt = ("Write ONE meta description for the wiki page '%s'. 40 to 160 characters. Say what the page covers, using ONLY the page text below. Reply with the sentence only.\n\nPAGE TEXT:\n%s"
              % (page["title"], text[:3500]))
    res = llm.complete(SUMMARY_SYSTEM, prompt, max_tokens=120, temperature=0.2, log=log)
    s = rules.fit_summary(re.sub(r'^[\s"\']+|[\s"\']+$', "", res["text"].strip().splitlines()[0] if res["text"].strip() else ""), page["title"], [])
    problems = rules.unsupported_facts(s, text)
    return {"summary": s, "writer": res["provider"], "problems": problems}


def make_paragraph(page, text, facts, log):
    prompt = ("The wiki page '%s' is short. Write ONE new paragraph (30 to 80 words) that adds useful facts to it. Use ONLY the FACTS below, and do not repeat what the page already says. "
              "If the FACTS hold nothing new, reply exactly: NOTHING\n\nPAGE TEXT:\n%s\n\nFACTS:\n%s" % (page["title"], text[:2500], facts[:3000]))
    res = llm.complete(INSERT_SYSTEM, prompt, max_tokens=300, temperature=0.2, log=log)
    out = re.sub(r"\s+", " ", res["text"]).strip()
    if not out or out.upper().startswith("NOTHING"):
        return None
    problems = rules.unsupported_facts(out, facts + "\n" + text)
    if not problems:
        try:
            ck = writer.ai_check(json.dumps({"page": page["title"], "new_paragraph": out}), facts + "\n\nPAGE TEXT:\n" + text, res["provider"], audience="any")
            if not ck.get("readable") or not ck.get("ok"):
                problems = ["fact-checker: " + ("; ".join(ck.get("problems") or []) or "not sure")]
        except llm.LLMUnavailable as err:
            problems = ["no second provider could check it (%s)" % str(err)[:80]]
    return {"text": out, "writer": res["provider"], "problems": problems}


def run(door, store, log, day, max_new=MAX_PER_NIGHT):
    """-> [one plain line per suggestion made]. Never raises for one page: it is logged and the next page is tried."""
    done = _pages_done(door)
    if done is None:
        log("suggestions: the wiki door could not list the earlier ones: skipped tonight")
        return []
    try:
        pages = door.all_pages()
    except Exception as err:
        log("suggestions: the pages could not be listed (%s): skipped tonight" % str(err)[:100])
        return []
    lines, tried, skipped = [], 0, 0
    log("suggestions: starting (%d published pages)" % len(pages))
    for kind, p in candidates(pages):
        if len(lines) >= max_new or tried >= 8:
            break
        slug = p["slug"]
        if (slug, kind) in done or store.seen("suggest", "%s|%s" % (slug, kind)):
            skipped += 1
            continue
        tried += 1
        try:
            pg = door.page(slug)
            text = pg.get("text") or ""
            if kind == "summary":
                made = make_summary(p, text, log)
                if made["problems"]:
                    log("suggestions: %s summary dropped (%s)" % (slug, "; ".join(made["problems"])[:120]))
                    store.mark_seen("suggest", "%s|%s" % (slug, kind))
                    continue
                body = {"slug": slug, "kind": "summary", "summary": made["summary"], "reason": "This page has no summary, so Google and the wiki search show random text instead.",
                        "idempotency_key": "pixin-sum-%s" % slug}
                what = "a summary for"
            else:
                anchor = anchor_of(text)
                facts = []
                try:
                    r = door.lookup(p["title"])
                    if r.get("found"):
                        facts.append("Game data: %s" % r.get("answer", ""))
                except Exception as err:
                    log("suggestions: game_lookup failed: %s" % str(err)[:80])
                if not anchor or not facts or pg.get("truncated"):
                    store.mark_seen("suggest", "%s|%s" % (slug, kind))
                    continue
                made = make_paragraph(p, text, "\n".join(facts), log)
                if not made or made["problems"]:
                    log("suggestions: %s paragraph dropped (%s)" % (slug, "; ".join(made["problems"])[:120] if made else "nothing new in the game data"))
                    store.mark_seen("suggest", "%s|%s" % (slug, kind))
                    continue
                body = {"slug": slug, "kind": "insert", "anchor": anchor, "text": made["text"], "reason": "This page is short. The game data has more facts that fit it.",
                        "idempotency_key": "pixin-ins-%s" % slug}
                what = "a new paragraph for"
            door.create_suggestion(body)
            store.mark_seen("suggest", "%s|%s" % (slug, kind))
            lines.append("✏️ Suggested edit: %s \"%s\". Approve or reject it in the admin page: Suggested edits." % (what, p["title"]))
            log("suggestions: %s for %s sent to the owner" % (kind, slug))
        except llm.LLMUnavailable as err:
            log("suggestions: %s %s delayed (models busy: %s); will try again tomorrow" % (slug, kind, str(err)[:80]))
        except Exception as err:
            log("suggestions: %s %s failed: %s %s" % (slug, kind, type(err).__name__, str(err)[:120]))
            store.mark_seen("suggest", "%s|%s" % (slug, kind))
    log("suggestions: finished (%d made, %d already done, %d tried)" % (len(lines), skipped, tried))
    return lines
