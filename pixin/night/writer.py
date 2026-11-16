"""Writer and checker. Code fetches the facts; the AI only writes from them and checks the result. The checker runs on a DIFFERENT provider than
the writer when one is available. Every draft also goes through the deterministic rule checks (rules.py). A draft that still has problems after one
rewrite is NOT dropped: it goes to the owner flagged, with the problems written next to it."""
import json
import os
import re

from . import llm, rules

class TooBasic(Exception):
    """The facts (or the draft) are beginner material: daily posts are for mid to advanced players, so nothing is sent to the owner."""


VOICE_FILE = os.environ.get("PIXIN_VOICE_FILE", os.path.join(os.environ.get("PIXIN_DATA_DIR", os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")), "voice-guide.md"))


def voice():
    """The owner-approved voice guide when it exists, else the baseline from the spec."""
    try:
        with open(VOICE_FILE, "r", encoding="utf-8") as fh:
            approved = fh.read().strip()
        if approved:
            return rules.BASELINE_VOICE + "\n\nVoice guide approved by the owner (follow it):\n" + approved[:2500]
    except OSError:
        pass
    return rules.BASELINE_VOICE


def system_prompt():
    return voice() + "\n\n" + rules.RULES


def write_prompt(slot, instruction, facts, extra=""):
    return ("TASK: WRITE\nSLOT: %s\nWhat to write: %s\n\nFACTS (use only these):\n%s\n\n%s"
            "Reply with the post text only. For a thread put each tweet on its own and separate tweets with a line containing ---." % (slot, instruction, facts[:3500], extra))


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


def ai_check(text, facts, writer_provider):
    prompt = ("TASK: CHECK\nYou check a draft post before it reaches the owner. Compare it with FACTS and the rules. Reply with JSON only: "
              '{"ok": true or false, "basic": true or false, "problems": ["..."]}. ok is false if the draft states anything not in FACTS, predicts a price, gives buy/sell advice, '
              "treats a rumour as news, explains an exploit, or breaks the voice (hype, filler). basic is true (and ok is false) if the draft is beginner material every "
              "player already knows (where to get Clayum, starter resources, first-day tasks, basic controls) instead of strategy, efficiency, hidden mechanics, "
              "numbers from the game data, or what is new or changed: the audience is mid to advanced players.\n\nFACTS:\n%s\n\nDRAFT:\n%s" % (facts[:3000], text))
    res = llm.complete(rules.RULES, prompt, avoid=writer_provider, max_tokens=300, temperature=0.0)
    out = parse_check(res["text"])
    out["checker"] = "%s/%s" % (res["provider"], res["model"])
    out["same_provider"] = res["same_provider"]
    return out


def make(slot, instruction, facts, needs_tag=True, platform="X", log=None, basic_terms=None):
    """-> {"text", "writer", "checker", "flags": [..]}. Writes, applies the code checks, rewrites once if needed, then the AI check (other provider),
    and rewrites once more if that found something."""
    log = log or (lambda m: None)
    system = system_prompt()
    res = llm.complete(system, write_prompt(slot, instruction, facts), max_tokens=500, log=log)
    if rules.TOO_BASIC_REPLY.match(res["text"] or ""):
        raise TooBasic("the writer says the facts are only beginner basics")
    text, writer = rules.clean(res["text"]), res["provider"]
    wlabel = "%s/%s" % (res["provider"], res["model"])
    problems = rules.rule_check(text, platform, needs_tag, basic_terms)
    for _ in range(2):
        if not problems:
            break
        fix = write_prompt(slot, instruction, facts, "FIX THESE PROBLEMS from your last draft: " + "; ".join(problems) + "\nYour last draft was:\n" + text + "\n\n")
        res = llm.complete(system, fix, max_tokens=500, log=log)
        if rules.TOO_BASIC_REPLY.match(res["text"] or ""):
            raise TooBasic("the writer says the facts are only beginner basics")
        text, writer = rules.clean(res["text"]), res["provider"]
        wlabel = "%s/%s" % (res["provider"], res["model"])
        problems = rules.rule_check(text, platform, needs_tag, basic_terms)
    if any(p.startswith("too basic") for p in problems):
        raise TooBasic(problems[0])                         # still about a never-post topic after two rewrites
    checked = {"ok": False, "problems": ["not checked by a second model"], "checker": "", "same_provider": False}
    try:
        checked = ai_check(text, facts, writer)
        if not checked["ok"] and checked.get("readable"):
            fix = write_prompt(slot, instruction, facts, "A CHECKER found: " + "; ".join(checked["problems"]) + "\nYour last draft was:\n" + text + "\n\n")
            res = llm.complete(system, fix, max_tokens=500, log=log)
            if rules.TOO_BASIC_REPLY.match(res["text"] or ""):
                raise TooBasic("the writer says the facts are only beginner basics")
            text, writer = rules.clean(res["text"]), res["provider"]
            wlabel = "%s/%s" % (res["provider"], res["model"])
            problems = rules.rule_check(text, platform, needs_tag, basic_terms)
            checked = ai_check(text, facts, writer)
    except llm.LLMUnavailable as err:
        checked = {"ok": False, "problems": ["no second model could check this draft (%s)" % str(err)[:120]], "checker": "", "same_provider": False}
    if checked.get("basic") or any(p.startswith("too basic") for p in problems):
        raise TooBasic("; ".join(checked.get("problems") or problems)[:200])        # the checker rejects beginner basics: the owner never sees it
    flags = list(problems)
    if not checked["ok"]:
        flags += ["checker: " + p for p in checked["problems"]]
    if checked.get("same_provider"):
        flags.append("checked by the same provider as the writer (no other model was available)")
    flags += rules.human_flags(text)
    return {"text": text, "writer": wlabel, "checker": checked.get("checker", ""), "flags": flags}


def edit(original, instruction, facts="", log=None, basic_terms=None):
    """An edit asked by the owner ("shorter", "less formal"): one rewrite, then the code checks. -> {"text", "writer", "flags"}"""
    prompt = "TASK: EDIT\nRewrite the draft below as the owner asks: %s\nKeep every fact and keep the rules. Reply with the post text only; separate tweets of a thread with a line containing ---.\n\nDRAFT:\n%s" % (instruction, original)
    if facts:
        prompt += "\n\nFACTS:\n" + facts[:2500]
    res = llm.complete(system_prompt(), prompt, max_tokens=500, log=log)
    text = rules.clean(res["text"])
    flags = rules.rule_check(text, basic_terms=basic_terms) + rules.human_flags(text)
    return {"text": text, "writer": "%s/%s" % (res["provider"], res["model"]), "flags": flags}
