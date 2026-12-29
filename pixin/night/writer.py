"""Writer and checker. Code fetches the facts; the AI only writes from them and checks the result. The checker runs on a DIFFERENT provider than
the writer when one is available. Every draft also goes through the deterministic rule checks (rules.py). A draft that still has problems after one
rewrite is NOT dropped: it goes to the owner flagged, with the problems written next to it."""
import json
import os
import re

from . import lessons, llm, rules

class Dropped(Exception):
    """The draft still failed the checks after two automatic rewrites (or no second provider could check it): the owner gets one line instead of a post."""


class TooBasic(Exception):
    """The facts (or the draft) are beginner material: daily posts are for mid to advanced players, so nothing is sent to the owner."""


VOICE_FILE = os.environ.get("PIXIN_VOICE_FILE", os.path.join(os.environ.get("PIXIN_DATA_DIR", os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")), "voice-guide.md"))


def voice():
    """The owner-approved voice guide when it exists, else the baseline from the spec."""
    try:
        with open(VOICE_FILE, "r", encoding="utf-8") as fh:
            approved = fh.read().strip()
        if approved:
            return rules.baseline_voice() + "\n\nVoice guide approved by the owner (follow it):\n" + approved[:2500]
    except OSError:
        pass
    return rules.baseline_voice()


def system_prompt(platform="X", audience="advanced", slot=None, allow_thread=None):
    extra = lessons.prompt_block()
    base = voice() + "\n\n" + (rules.rules_fb() if platform == "Facebook" else rules.rules_for(audience))
    if platform != "Facebook" and (slot or allow_thread is not None):
        base += "\n\n" + rules.slot_post_rule(slot, allow_thread=allow_thread)
    return base + (("\n\n" + extra) if extra else "")


PUBLIC_ONLY = ("The post is public text only: never write internal labels, ids or notes about this task (no week codes like 2026-W47, no names with underscores, no words like "
               "voice guide, facts, slot, \"we covered\"). ")


def write_prompt(slot, instruction, facts, extra="", platform="X", allow_thread=None):
    if allow_thread is None:
        allow_thread = rules.thread_allowed(slot)
    if platform == "Facebook":
        tail = "Reply with the post text only: short paragraphs separated by a blank line; the hashtags near the end."
    elif allow_thread:
        tail = "Reply with the post text only. For a thread put each tweet on its own and separate tweets with a line containing ---."
    else:
        tail = "Reply with the post text only: one short tweet, at most 280 characters. Do not write a thread and do not use ---."
    if platform != "Facebook":
        line = rules.x_code_line()
        if line:
            tail += " Leave room for the last line '%s' (code adds it; do not write it yourself)." % line
    return ("TASK: WRITE\nSLOT: %s (an internal name: never write it)\nWhat to write: %s\n\nFACTS (use only these):\n%s\n\n%s%s%s" % (slot, instruction, facts[:3500], extra, PUBLIC_ONLY, tail))


def parse_check(text):
    """The checker's JSON, however it is wrapped: {"ok": bool, "problems": [..]}. An unreadable answer counts as 'not checked', never as ok."""
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            j = json.loads(m.group(0))
            probs = [str(p)[:200] for p in (j.get("problems") or [])][:6]
            basic = bool(j.get("basic"))
            if basic and not any("basic" in p.lower() for p in probs):
                probs.append("beginner basics: the draft is not for mid to advanced players")
            return {"ok": bool(j.get("ok")) and not probs and not basic, "problems": probs, "readable": True, "basic": basic}
        except ValueError:
            pass
    return {"ok": False, "problems": ["the checker's answer could not be read"], "readable": False, "basic": False}


def ai_check(text, facts, writer_provider, limit=None, audience="advanced"):
    """The strict fact-checker (always a DIFFERENT provider than the writer; if none is available this raises LLMUnavailable)."""
    prompt = ("TASK: CHECK\nYou are a strict fact-checker ('Vimes'). You check a draft post before it reaches the owner. Go through the DRAFT and list every number, name, date, "
              "item, place and claim in it. EACH must appear with the SAME value in FACTS (the source article, game data or wiki text below). Anything that is not in FACTS, or is "
              "different (a changed number, a rounded number, another date, an invented name or feature), makes ok false: name it in problems. Also ok is false if the draft predicts a "
              "price, gives buy/sell advice, treats a rumour as news, explains an exploit, or breaks the voice (hype, filler). Do NOT judge length or links: code checks those. ok is false if the draft contains an internal label, id, week code or talk about this task, the voice guide or what was covered (public text only). IGNORE thread numbering (1/5, 1/, 1., 1), Part 1, Tweet 2, number emojis): it is not a fact. "
              'Reply with JSON only: {"ok": true or false, "basic": true or false, "problems": ["..."]}. basic is true (and ok is false) if the draft is beginner material every '
              "player already knows (where to get Clayum, starter resources, first-day tasks, basic controls) instead of strategy, efficiency, hidden mechanics, "
              "numbers from the game data, or what is new or changed: the audience is mid to advanced players.\n\nFACTS:\n%s\n\nDRAFT:\n%s" % (facts[:(limit or CHECK_FACTS)], text))
    if audience != "advanced":                                                    # the owner's own content, news, anything she asked for: it is never "too basic"
        prompt = prompt.replace(' basic is true (and ok is false) if the draft is beginner material every player already knows (where to get Clayum, starter resources, first-day tasks, basic controls) instead of strategy, efficiency, hidden mechanics, numbers from the game data, or what is new or changed: the audience is mid to advanced players.', ' basic is always false (any level of player is fine).')
    res = llm.complete(rules.rules_for(audience), prompt, avoid=writer_provider, max_tokens=500, temperature=0.0, strict=True, role="checker")
    out = parse_check(res["text"])
    out["checker"] = "%s/%s" % (res["provider"], res["model"])
    out["same_provider"] = False
    return out


CHECK_FACTS = 6000          # the checker sees AT LEAST everything the writer saw (the writer gets 3500)
MAX_REWRITES = 2


def make(slot, instruction, facts, needs_tag=True, platform="X", log=None, basic_terms=None, tags=(), allow_basic=False, link="", tweets=None, audience="advanced", check_facts=None, allow_link=True, allow_thread=None):
    """-> {"text", "writer", "checker", "flags": [..]}. Writes, fixes the mechanical things in code (links, thread split, the @ rule), then checks with code rules, the
    number/handle check against the facts, and the strict fact-checker on ANOTHER provider. Any problem: rewrite (at most 2 rewrites). Still failing:
    raise Dropped(reason). Beginner material raises TooBasic."""
    log = log or (lambda m: None)
    if allow_thread is None:
        allow_thread = rules.thread_allowed(slot) or bool(tweets)
    if not allow_link and platform == "X":                                         # X charges more for a post with a link: this kind of post has none
        instruction = re.sub(r"\s*(The one link is \S+|End with the page address\.)", "", instruction) + " Do NOT write any link or URL."
    advanced = audience == "advanced" and not allow_basic                          # the "mid to advanced" rule is only for topics Pixin picks himself
    audience = audience if advanced or audience != "advanced" else "any"
    system = system_prompt(platform, audience, slot=slot, allow_thread=allow_thread)
    if not advanced:
        basic_terms = None                                                          # the too-basic list (Clayum ...) blocks Pixin's own picks only
    res = llm.complete(system, write_prompt(slot, instruction, facts, platform=platform, allow_thread=allow_thread), max_tokens=900 if platform == "Facebook" else 500, log=log)
    last = ""
    for attempt in range(MAX_REWRITES + 1):
        if rules.TOO_BASIC_REPLY.match(res["text"] or "") and advanced:
            raise TooBasic("the writer says the facts are only beginner basics")
        if platform == "Facebook":
            text = rules.fb_normalize(rules.clean(res["text"]), link)
            problems = rules.fb_check(text, link)
        else:
            text = rules.normalize(rules.clean(res["text"]), platform, needs_tag, tags, allow_link=allow_link, allow_thread=allow_thread)
            problems = rules.rule_check(text, platform, needs_tag, basic_terms, allow_thread=allow_thread)
            if tweets and not (tweets[0] <= len(rules.split_thread(text)) <= tweets[1]):
                problems.append("the thread must have %d to %d tweets (it has %d)" % (tweets[0], tweets[1], len(rules.split_thread(text))))
        wlabel, writer = "%s/%s" % (res["provider"], res["model"]), res["provider"]
        cf_numbers, cf_ai = check_facts(text) if check_facts else (facts, facts)              # what the checks may compare with: for a long source the WHOLE text for the numbers, the right parts for the checker model
        if platform != "Facebook":
            line = rules.x_code_line()
            if line:
                cf_ai = (cf_ai or "") + "\nEvery X post ends with this line: " + line
        problems = problems + rules.unsupported_facts(text, cf_numbers)
        for p in problems:
            m = re.match(r"the number ([\d.,%]+) is not in the facts", p)
            if m:
                at = text.find(m.group(1))
                log("draft %d: %s (it stands in: ...%s...)" % (attempt + 1, p, text[max(0, at - 40):at + 40].replace("\n", " ")))
        if any(p.startswith("too basic") for p in problems):
            raise TooBasic(problems[0])
        checked = None
        if not problems:
            try:
                checked = ai_check(text, cf_ai, writer, audience=audience)
                if not checked["readable"]:
                    checked = ai_check(text, cf_ai, writer, audience=audience)                              # an unreadable answer: ask once more
            except llm.LLMUnavailable as err:
                raise Dropped("no other provider could fact-check it (%s)" % str(err)[:120])
            if checked.get("basic") and not advanced:
                checked = dict(checked, ok=True, problems=[], basic=False)              # not Pixin's own pick: the daily-post audience rule does not apply
            if checked.get("basic"):
                raise TooBasic("; ".join(checked["problems"])[:200])
            if not checked["readable"]:
                raise Dropped("the fact-checker's answer could not be read")
            if not checked["ok"]:
                problems = ["fact-checker: " + p for p in checked["problems"]] or ["fact-checker: failed without saying why"]
        if not problems:
            return {"text": text, "writer": wlabel, "checker": checked["checker"], "flags": rules.human_flags(text)}
        last = "; ".join(problems)[:240]
        log("draft %d failed (%s)%s" % (attempt + 1, last[:160], "; rewriting" if attempt < MAX_REWRITES else "; dropped"))
        if attempt == MAX_REWRITES:
            break
        fix = write_prompt(slot, instruction, facts, "FIX THESE PROBLEMS from your last draft: " + "; ".join(problems) + "\nWrite the post again using ONLY the facts. Your last draft was:\n" + text + "\n\n", platform, allow_thread=allow_thread)
        res = llm.complete(system, fix, max_tokens=900 if platform == "Facebook" else 500, log=log)
    raise Dropped(last)


def _edit_is_facebook(original, platform=""):
    if str(platform or "") == "Facebook":
        return True
    text = original or ""
    tags = len(re.findall(r"(?<!\w)#\w+", text))
    return "\n---\n" not in text and len(text) > rules.TWEET_MAX and tags >= 3 and "@pixels_online" not in text.lower()


def _edit_is_thread(original, rewritten, slot="", kind=""):
    blob = (original or "") + "\n" + (rewritten or "")
    return ("\n---\n" in blob or rules.thread_allowed(slot) or str(kind or "") == "thread"
            or (str(kind or "") == "wiki_article" and "\n---\n" in (original or "")))


def edit(original, instruction, facts="", log=None, basic_terms=None, platform="X", slot="", kind=""):
    """An edit asked by the owner ("shorter", "less formal"): one rewrite, then the code checks. -> {"text", "writer", "flags"}
    Only a genuine single-tweet X post is trimmed to 280. Threads, wiki drafts that are threads, and Facebook posts keep their length."""
    prompt = "TASK: EDIT\nRewrite the draft below as the owner asks: %s\nKeep every fact and keep the rules. Reply with the post text only; separate tweets of a thread with a line containing ---.\n\nDRAFT:\n%s" % (instruction, original)
    if facts:
        prompt += "\n\nFACTS:\n" + facts[:2500]
    facebook = _edit_is_facebook(original, platform)
    res = llm.complete(system_prompt(platform="Facebook" if facebook else "X", audience="any"), prompt,
                       max_tokens=900 if facebook else 500, log=log)               # she asked for this edit: no audience rule
    cleaned = rules.clean(res["text"])
    if facebook:
        link = ""
        urls = rules.URL_RE.findall(original or "") or rules.URL_RE.findall(cleaned)
        if urls:
            link = urls[-1].rstrip(".,)")
        text = rules.fb_normalize(cleaned, link)
        flags = rules.fb_check(text, link) + (rules.unsupported_facts(text, facts) if facts else []) + rules.human_flags(text)
        return {"text": text, "writer": "%s/%s" % (res["provider"], res["model"]), "flags": flags}
    thread = _edit_is_thread(original, cleaned, slot=slot, kind=kind)
    text = rules.normalize(cleaned, allow_thread=thread)
    flags = rules.rule_check(text, allow_thread=thread) + (rules.unsupported_facts(text, facts) if facts else []) + rules.human_flags(text)
    return {"text": text, "writer": "%s/%s" % (res["provider"], res["model"]), "flags": flags}
