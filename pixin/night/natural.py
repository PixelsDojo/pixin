"""Map a plain Telegram message to the existing approval commands. One free LLM call; the reply is parsed into a
fixed set of actions and checked against today's list. Free-form model text is never executed."""
import json
import re

from . import llm, runjobs, words

ALLOWED = ("show", "list", "status", "help", "dropped", "yes", "no", "edit", "run", "posted", "redo", "catchup", "note", "basic")
CONFIRM = ("yes", "no", "run", "posted", "redo", "catchup", "basic")
JSON_RE = re.compile(r"\{[\s\S]*\}")

SYSTEM = (
    "You map the owner's Telegram message to Pixin's existing commands. "
    "Reply with ONE JSON object only, no markdown, no extra text. "
    "Schema: {\"confidence\":\"high\" or \"low\",\"question\":\"\",\"actions\":[...]} . "
    "Each action is one of: "
    "{\"do\":\"show\",\"numbers\":[1]} "
    "{\"do\":\"list\"} {\"do\":\"status\"} {\"do\":\"help\"} {\"do\":\"dropped\"} "
    "{\"do\":\"yes\",\"numbers\":[1,2]} or {\"do\":\"yes\",\"all\":true} "
    "{\"do\":\"no\",\"numbers\":[1]} "
    "{\"do\":\"edit\",\"numbers\":[2],\"instruction\":\"shorter and less formal\"} "
    "{\"do\":\"run\",\"job\":\"ama\"} "
    "{\"do\":\"posted\",\"numbers\":[14]} or {\"do\":\"posted\",\"all\":true} "
    "{\"do\":\"redo\",\"numbers\":[2]} "
    "{\"do\":\"catchup\"} "
    "{\"do\":\"note\",\"numbers\":[4],\"instruction\":\"guilds\"} "
    "{\"do\":\"basic\",\"numbers\":[2]} . "
    "Use only numbers from TODAY'S LIST. "
    "If you are not sure, set confidence to low and put one short clarifying question in question, with actions empty. "
    "Typos and garbled words still count: guess the intended command only when it is clear. "
    "Never invent a command that is not in the list above."
)


def list_context(items):
    """Today's pending list as short lines the mapper can use: number, kind, topic."""
    lines = []
    for it in items or []:
        n = it.get("number")
        if not n:
            continue
        kind = words.KIND_WORDS.get(it.get("kind"), it.get("kind") or "item")
        topic = words.preview(it.get("topic") or it.get("text") or "", 70)
        lines.append("%s. %s - %s" % (n, kind, topic))
    return "\n".join(lines) if lines else "(today's list is empty)"


def fallback_message(items):
    """When the LLM cannot be used: today's behaviour, with a friendlier pointer to an exact command."""
    first = next((it.get("number") for it in (items or []) if it.get("number")), None)
    example = "show %d" % first if first else "list"
    return ("I could not work that out just now. You can type a command, for example: %s, yes 1, list, or help. "
            "You can also just type normally when I am back, like \"show me the wiki one\"." % example)


def confirm_keyboard():
    from . import telegram
    return telegram.confirm_keyboard()


def _extract_json(text):
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        m = JSON_RE.search(raw)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
            return data if isinstance(data, dict) else None
        except ValueError:
            return None


def _numbers(value):
    if value in (None, "", []):
        return []
    if isinstance(value, int):
        return [value]
    if isinstance(value, str) and value.strip().isdigit():
        return [int(value.strip())]
    if isinstance(value, (list, tuple)):
        out = []
        for n in value:
            try:
                out.append(int(n))
            except (TypeError, ValueError):
                return None
        return out
    return None


def _known_numbers(items):
    return {int(it["number"]) for it in (items or []) if it.get("number")}


def validate(data, items):
    """-> ("ok", actions) or ("clarify", question) or ("bad", reason). Never returns free-form commands."""
    if not isinstance(data, dict):
        return "clarify", "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
    confidence = str(data.get("confidence") or "").strip().lower()
    question = str(data.get("question") or "").strip()
    actions = data.get("actions")
    if confidence == "low" or (question and not actions):
        q = question or "I am not sure what you meant. Which number on today's list do you mean?"
        return "clarify", q[:240]
    if not isinstance(actions, list) or not actions:
        return "clarify", question[:240] if question else "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
    known = _known_numbers(items)
    clean = []
    for raw in actions:
        if not isinstance(raw, dict):
            return "bad", "unparsed action"
        do = str(raw.get("do") or raw.get("action") or "").strip().lower()
        if do not in ALLOWED:
            return "bad", "unknown action"
        item = {"do": do}
        if do in ("show", "yes", "no", "edit", "redo", "note", "basic", "posted"):
            if raw.get("all") in (True, "true", "yes", 1, "1") and do in ("yes", "posted"):
                item["all"] = True
            else:
                nums = _numbers(raw.get("numbers") if "numbers" in raw else raw.get("n"))
                if nums is None or (do != "posted" and not nums):
                    return "clarify", "Which number on today's list do you mean?"
                if do != "posted":
                    missing = [n for n in nums if n not in known]
                    if missing:
                        return "clarify", "Number %s is not on today's list. Which one do you mean?" % missing[0]
                item["numbers"] = nums
        if do in ("edit", "note"):
            instruction = str(raw.get("instruction") or raw.get("text") or "").strip()
            if not instruction:
                return "clarify", "What should I change?" if do == "edit" else "What should I note?"
            item["instruction"] = instruction[:500]
        if do == "run":
            job = str(raw.get("job") or "").strip()
            if job:
                row = runjobs.lookup(job)
                if not row:
                    return "clarify", "Which job should I run? Type run to see the list."
                item["job"] = row[0]
            else:
                item["job"] = ""
        if do == "catchup":
            item["rest"] = str(raw.get("rest") or raw.get("n") or "").strip()
        clean.append(item)
    if confidence and confidence not in ("high", "medium", "low"):
        return "clarify", "I am not sure what you meant. Do you want to read one, approve one, or see the list?"
    return "ok", clean


def to_commands(actions):
    """Validated actions -> exact command strings the existing parser already understands."""
    out = []
    for a in actions:
        do = a["do"]
        if do == "list":
            out.append("list")
        elif do == "status":
            out.append("status")
        elif do == "help":
            out.append("help")
        elif do == "dropped":
            out.append("show dropped")
        elif do == "show":
            out.append("show " + " ".join(str(n) for n in a["numbers"]))
        elif do == "yes":
            out.append("yes all" if a.get("all") else "yes " + " ".join(str(n) for n in a["numbers"]))
        elif do == "no":
            out.append("no " + " ".join(str(n) for n in a["numbers"]))
        elif do == "edit":
            out.append("edit %d: %s" % (a["numbers"][0], a["instruction"]))
        elif do == "note":
            out.append("note %d: %s" % (a["numbers"][0], a["instruction"]))
        elif do == "redo":
            out.append("redo %d" % a["numbers"][0])
        elif do == "run":
            out.append(("run " + a["job"]).strip())
        elif do == "posted":
            out.append("posted all" if a.get("all") else "posted " + " ".join(str(n) for n in a["numbers"]))
        elif do == "catchup":
            out.append(("catchup " + a.get("rest", "")).strip())
        elif do == "basic":
            out.append("basic " + " ".join(str(n) for n in a["numbers"]))
    return out


def needs_confirm(actions):
    for a in actions:
        if a["do"] in CONFIRM:
            if a["do"] == "run" and not a.get("job"):
                continue                                         # "run" alone only lists the jobs
            return True
    return False


def understand_sentence(actions, items):
    """One plain sentence of what Pixin understood, for the Yes/No confirmation."""
    by_n = {it.get("number"): it for it in (items or []) if it.get("number")}

    def name(n):
        it = by_n.get(n) or {}
        kind = words.KIND_WORDS.get(it.get("kind"), "item")
        topic = words.preview(it.get("topic") or "", 40)
        return "number %s (%s%s)" % (n, kind, (": " + topic) if topic else "")

    bits = []
    for a in actions:
        do = a["do"]
        if do == "yes":
            bits.append("approve everything on today's list" if a.get("all") else "approve " + " and ".join(name(n) for n in a["numbers"]))
        elif do == "no":
            bits.append("reject " + " and ".join(name(n) for n in a["numbers"]))
        elif do == "run":
            bits.append("start the %s job" % (a.get("job") or "job"))
        elif do == "posted":
            bits.append("mark everything as posted" if a.get("all") else "mark %s as posted" % ", ".join("#%s" % n for n in a["numbers"]))
        elif do == "redo":
            bits.append("make a new topic for number %s" % a["numbers"][0])
        elif do == "catchup":
            bits.append("catch up recent Pixels Post issues")
        elif do == "basic":
            bits.append("mark " + " and ".join(name(n) for n in a["numbers"]) + " as too basic")
        elif do == "show":
            bits.append("show " + " and ".join(name(n) for n in a["numbers"]))
        elif do == "edit":
            bits.append("rewrite number %s" % a["numbers"][0])
        elif do == "list":
            bits.append("show today's list")
        else:
            bits.append(do)
    if not bits:
        return "I understood your message."
    body = bits[0]
    if len(bits) > 1:
        body = body + ", and " + ", and ".join(bits[1:])
    return "I understood: %s." % body


def map_message(text, items, complete_fn=None, log=None):
    """One LLM call. -> ("ok", actions) or ("clarify", question) or ("unavailable", None) or ("bad", reason)."""
    log = log or (lambda m: None)
    complete_fn = complete_fn or llm.complete
    user = "TODAY'S LIST:\n%s\n\nOWNER MESSAGE:\n%s" % (list_context(items), (text or "").strip())
    try:
        res = complete_fn(SYSTEM, user, max_tokens=400, temperature=0.0, role="chat")
    except llm.LLMUnavailable as err:
        log("natural reply: LLM unavailable (%s)" % str(err)[:120])
        return "unavailable", None
    except Exception as err:
        log("natural reply: LLM failed (%s)" % type(err).__name__)
        return "unavailable", None
    raw = (res or {}).get("text") if isinstance(res, dict) else res
    data = _extract_json(raw)
    return validate(data, items)
