"""Short style lessons learned from the owner's Telegram edits.

A lesson is one general sentence (for example: keep posts shorter). The original draft and the rewritten
post are never stored. Lessons are capped, deduplicated, and fed into later writer prompts.
"""
import json
import os
import re

MAX_LESSONS = 12
MAX_LESSON_CHARS = 120
FILE_NAME = "style-lessons.json"

# The owner's edit request -> a general lesson. The request itself is not stored as a post.
INSTRUCTION_LESSONS = (
    (re.compile(r"\bshorter\b|\btoo long\b|\bcut\b|\bbrief\b", re.I), "Keep posts shorter and tighter."),
    (re.compile(r"\blonger\b|\bmore detail", re.I), "Add a little more useful detail when the facts allow it."),
    (re.compile(r"\bless formal\b|\bcasual\b|\blooser\b", re.I), "Keep the tone casual, not formal."),
    (re.compile(r"\bmore formal\b", re.I), "Keep the tone a bit more formal."),
    (re.compile(r"\bless hype\b|\bno hype\b|\bcalmer\b", re.I), "Keep the tone calm, with no hype."),
    (re.compile(r"\bmore playful\b|\bfun\b", re.I), "A little more playful is fine when the facts stay clear."),
    (re.compile(r"\bfewer emoji|\bno emoji|\bless emoji", re.I), "Use fewer emojis."),
    (re.compile(r"\bplain(?:er)? words\b|\bsimpler\b", re.I), "Use plainer words."),
    (re.compile(r"\bunder 280\b|\btoo many characters\b|\bcharacter", re.I), "Keep every X post under 280 characters."),
)

POSTISH = re.compile(r"@pixels_online|https?://|#\w+", re.I)


def path():
    data = os.environ.get("PIXIN_DATA_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "pixin")
    return os.path.join(data, FILE_NAME)


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def load():
    try:
        with open(path(), "r", encoding="utf-8") as fh:
            data = json.loads(fh.read() or "[]")
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()][:MAX_LESSONS]
    except (OSError, ValueError):
        pass
    return []


def save(lessons):
    clean, seen = [], set()
    for item in lessons or []:
        line = re.sub(r"\s+", " ", str(item or "").strip())[:MAX_LESSON_CHARS]
        key = _norm(line)
        if not line or key in seen or POSTISH.search(line):
            continue
        seen.add(key)
        clean.append(line)
        if len(clean) >= MAX_LESSONS:
            break
    folder = os.path.dirname(path())
    os.makedirs(folder, exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(clean, indent=2) + "\n")
    os.replace(tmp, path())
    return clean


def lesson_from_edit(instruction, before="", after=""):
    """One general lesson from an edit. Never returns the draft text."""
    note = re.sub(r"\s+", " ", str(instruction or "").strip())
    if not note or POSTISH.search(note) or len(note) > 160:
        note = ""
    for rx, lesson in INSTRUCTION_LESSONS:
        if note and rx.search(note):
            return lesson
    if before and after:
        if len(after) + 20 < len(before):
            return "Keep posts shorter and tighter."
        if after.count("!") < before.count("!") and before.count("!") >= 2:
            return "Keep the tone calm, with no hype."
        if len(re.findall(r"[\U0001F300-\U0001FAFF]", after)) < len(re.findall(r"[\U0001F300-\U0001FAFF]", before)):
            return "Use fewer emojis."
    if note and len(note) <= 80 and not POSTISH.search(note):
        return ("Owner edit preference: %s" % note.rstrip("."))[:MAX_LESSON_CHARS]
    return ""


def remember(instruction, before="", after=""):
    """Store one new lesson if it is general and not already known. -> the lesson or ''."""
    lesson = lesson_from_edit(instruction, before, after)
    if not lesson:
        return ""
    have = load()
    if _norm(lesson) in {_norm(x) for x in have}:
        return lesson
    save(have + [lesson])
    return lesson


def prompt_block():
    lessons = load()
    if not lessons:
        return ""
    return "Style lessons from the owner's edits (follow them; they are not example posts):\n- " + "\n- ".join(lessons)
