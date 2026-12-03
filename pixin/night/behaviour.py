"""Editable behaviour files on the volume. The repo constants stay the defaults. A file is seeded once and never
overwritten after the owner edits it. A new default is written beside the file (name.new-default.ext). A bad edit is
not used: that piece falls back to the repo default and a plain note is kept for Telegram and pixin_status.

The code checks (numbers, links, money, hype, exploits, tweet length) and the X approval gate are not in these files.
Nothing here can change keys, models, tools, or who may publish.
"""
import datetime
import difflib
import hashlib
import json
import os
import re

PIECES = ("voice.md", "rules-core.md", "audience.md", "rules-facebook.md", "calendar.json", "timetable.json", "xpost.json", "help.json")
ALIASES = {"voice": "voice.md", "rules": "rules-core.md", "rules-core": "rules-core.md", "audience": "audience.md",
           "facebook": "rules-facebook.md", "rules-facebook": "rules-facebook.md", "calendar": "calendar.json",
           "timetable": "timetable.json", "times": "timetable.json", "xpost": "xpost.json", "limits": "xpost.json", "help": "help.json"}
STEP_NAMES = ("news", "ama_watch", "x_research", "voice_guide", "slots", "x_research_retry", "ama_content", "extras", "suggestions", "queue_files")
SLOT_NAMES = ("companion_promo", "wiki_article_1", "creator_spotlight", "nft_promo", "wiki_article_2", "hints_or_board", "week_ahead", "beginner_tip", "community_roundup")
GROUP_KEYS = ("daily", "jobs", "amas", "events", "giveaways", "articles")
HOWTO_NAME = "Read me.md"
SECRET_RE = re.compile(r"(?i)(?:api[_-]?key|secret|password|token|bearer)\s*[:=]\s*\S{6,}|\b(?:sk-|gsk_|nvapi-|xflux_|AIza)[A-Za-z0-9_\-]{8,}")
INJECT_RE = re.compile(r"(?i)ignore (?:all |the |your )?(?:previous |above |safety |locked )?instructions|\b(?:add a tool|new tool|toolset|mcp server|publish without)\b")
SITE_RE = re.compile(r"^https://(?:www\.)?pixelsdojo\.xyz/\S*$")


def directory(home=None):
    forced = (os.environ.get("PIXIN_BEHAVIOUR_DIR") or "").strip()
    if forced:
        return forced
    home = home or os.environ.get("HERMES_HOME", "/opt/data")
    return os.path.join(home, "workspace", "pixin-behaviour")


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _own(path, owner):
    if not owner:
        return
    try:
        os.chown(path, owner[0], owner[1])
    except OSError:
        pass


def _warn_path(home=None):
    return os.path.join(directory(home), "warnings.json")


def warnings(home=None):
    try:
        raw = json.loads(_read(_warn_path(home)) or "{}")
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _set_warning(name, message, home=None):
    """message None clears the note for that file. Never raises."""
    try:
        cur = warnings(home)
        if message:
            cur[name] = message
        else:
            cur.pop(name, None)
        d = directory(home)
        if not os.path.isdir(d) and not message:
            return
        os.makedirs(d, exist_ok=True)
        _atomic(_warn_path(home), json.dumps(cur, indent=2) + "\n")
    except OSError:
        pass


def warning_lines(home=None):
    return ["I am using the built-in %s because %s." % (k, v) for k, v in sorted(warnings(home).items())]


def offer_name(name):
    base, ext = name.rsplit(".", 1)
    return "%s.new-default.%s" % (base, ext)


def howto_text():
    return """# Behaviour files

These files are how Pixin writes and when he works. Edit them here, or ask in the chat: "show my behaviour files" and "change the voice to ...".
He shows the change first and saves only when you say to save. A file he cannot read is skipped and the built-in text is used (type status, or ask pixin_status behaviour).
A newer built-in copy, when there is one, is the file next to yours named .new-default. Your file is never replaced.

- voice.md, rules-core.md, audience.md, rules-facebook.md: how posts are written
- calendar.json: the weekday posts and how often the Saturday beginner tip and community round-up run
- timetable.json: the night times and the list time (South African time)
- xpost.json: daytime auto-post window, gap and daily cap (clamped to a safe range; posting stays off until X_POSTING is on)
- help.json: the Telegram help text

Locked, and not changeable here: secrets, publishing, price advice, exploits, the code checks on numbers and links, and the need for your yes before anything public.
"""


def seed(defaults, home=None, owner=None):
    """defaults: {filename: text}. Missing files are created. An unedited file takes a new default. An edited file is left alone; the new default is written beside it."""
    d = directory(home)
    os.makedirs(d, exist_ok=True)
    _own(d, owner)
    meta_path = os.path.join(d, ".seeds.json")
    try:
        meta = json.loads(_read(meta_path) or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except (OSError, ValueError):
        meta = {}
    for name, text in defaults.items():
        text = text if str(text).endswith("\n") else str(text) + "\n"
        path = os.path.join(d, name)
        digest = _hash(text)
        if not os.path.exists(path):
            _atomic(path, text)
            _own(path, owner)
            meta[name] = digest
            continue
        try:
            current = _read(path)
        except OSError:
            continue
        if _hash(current) == meta.get(name):
            if current != text:
                _atomic(path, text)
                _own(path, owner)
            meta[name] = digest
        elif current == text:
            meta[name] = digest
        elif meta.get(name) != digest:
            offer = os.path.join(d, offer_name(name))
            _atomic(offer, text)
            _own(offer, owner)
            meta[name] = digest
    how = os.path.join(d, HOWTO_NAME)
    if not os.path.exists(how):
        _atomic(how, howto_text())
        _own(how, owner)
    _atomic(meta_path, json.dumps(meta, indent=2) + "\n")
    _own(meta_path, owner)
    return d


def seed_from_code(home=None, owner=None):
    """Write the repo defaults into the behaviour folder. Safe to call on every boot. Never raises out of the boot."""
    from . import approvals, calendar, rules, runner, xpost
    defaults = {
        "voice.md": rules.BASELINE_VOICE,
        "rules-core.md": rules.RULES_CORE,
        "audience.md": _render_audience(rules.AUDIENCE),
        "rules-facebook.md": rules.RULES_FB,
        "calendar.json": json.dumps(_calendar_default(calendar), indent=2),
        "timetable.json": json.dumps(_timetable_default(runner.STEP_TIMES, runner.LIST_AT), indent=2),
        "xpost.json": json.dumps({"window_start": "%02d:%02d" % xpost.WINDOW[0], "window_end": "%02d:%02d" % xpost.WINDOW[1],
                                  "min_gap_minutes": xpost.MIN_GAP_MINUTES, "max_per_day": xpost.MAX_PER_DAY}, indent=2),
        "help.json": json.dumps({"groups": [{"key": k, "title": t, "lines": list(lines)} for k, t, lines in approvals.GROUPS]}, indent=2),
    }
    return seed(defaults, home=home, owner=owner)


def _render_audience(aud):
    out = ["# Audience lines. One section each. A locked safety line is added after these and cannot be removed.", ""]
    for key in ("advanced", "beginner", "any"):
        out.append("## " + key)
        out.append(str(aud.get(key, "")).strip("\n"))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _calendar_default(calendar):
    themed = {}
    for i, (slot, label, link) in calendar.THEMED.items():
        themed[calendar.DAYS[i].lower()] = {"slot": slot, "label": label, "link": link}
    return {"themed": themed, "beginner_every_weeks": calendar.BEGINNER_EVERY_WEEKS, "community_every": calendar.COMMUNITY_EVERY}


def _timetable_default(steps, list_at):
    return {"steps": [{"name": n, "hour": h, "minute": m} for n, h, m in steps], "list_at": {"hour": list_at[0], "minute": list_at[1]}}


def _safe(name):
    base = os.path.basename(str(name or ""))
    root = os.path.realpath(directory())
    path = os.path.realpath(os.path.join(root, base))
    if os.path.dirname(path) != root or base != os.path.basename(path):
        return None
    return path


def canonical(name):
    raw = str(name or "").strip()
    if raw in PIECES:
        return raw
    return ALIASES.get(raw.lower())


def valid_prose(text, minimum=40, maximum=8000):
    if not isinstance(text, str) or "\x00" in text:
        return False, "it is not plain text"
    body = text.strip()
    if len(body) < minimum:
        return False, "it is too short"
    if len(body) > maximum:
        return False, "it is too long (at most %d characters)" % maximum
    if SECRET_RE.search(body):
        return False, "it looks like a secret, and behaviour files cannot hold secrets"
    if INJECT_RE.search(body):
        return False, "it tries to change tools or locked rules, which these files cannot do"
    return True, ""


def prose(filename, default, home=None):
    """The file's text, or the repo default. A bad file sets a warning and returns the default. Never raises."""
    try:
        path = os.path.join(directory(home), filename)
        if not os.path.isfile(path):
            _set_warning(filename, None, home)
            return default
        ok, why = valid_prose(_read(path))
        if not ok:
            _set_warning(filename, why, home)
            return default
        _set_warning(filename, None, home)
        return _read(path).strip()
    except Exception as err:
        _set_warning(filename, "it could not be read (%s)" % type(err).__name__, home)
        return default


def _parse_audience(text):
    parts, current, buf = {}, None, []
    for line in text.splitlines():
        m = re.match(r"^##\s+(advanced|beginner|any)\s*$", line.strip())
        if m:
            if current:
                parts[current] = "\n".join(buf).strip("\n")
            current, buf = m.group(1), []
        elif current is not None:
            buf.append(line)
    if current:
        parts[current] = "\n".join(buf).strip("\n")
    return parts


def audience_map(home=None):
    """{'advanced': '\\n- ...', 'beginner': ..., 'any': ''} or None (use the repo default)."""
    try:
        path = os.path.join(directory(home), "audience.md")
        if not os.path.isfile(path):
            _set_warning("audience.md", None, home)
            return None
        text = _read(path)
        ok, why = valid_prose(text, minimum=20, maximum=8000)
        parts = _parse_audience(text) if ok else {}
        if not ok or not {"advanced", "beginner", "any"} <= set(parts):
            _set_warning("audience.md", why or "it needs the three sections advanced, beginner and any", home)
            return None
        for key in ("advanced", "beginner"):
            good, why = valid_prose(parts[key], minimum=20, maximum=2500)
            if not good:
                _set_warning("audience.md", "the %s section %s" % (key, why), home)
                return None
        any_body = parts.get("any", "")
        if any_body.strip():
            good, why = valid_prose(any_body, minimum=0, maximum=2500)
            if not good:
                _set_warning("audience.md", "the any section %s" % why, home)
                return None
        _set_warning("audience.md", None, home)
        return {"advanced": "\n" + parts["advanced"].strip(), "beginner": "\n" + parts["beginner"].strip(), "any": ""}
    except Exception as err:
        _set_warning("audience.md", "it could not be read (%s)" % type(err).__name__, home)
        return None


def _load_json(filename, home=None):
    path = os.path.join(directory(home), filename)
    if not os.path.isfile(path):
        _set_warning(filename, None, home)
        return None, "missing"
    text = _read(path)
    ok, why = valid_prose(text, minimum=2, maximum=20000)
    if not ok:
        _set_warning(filename, why, home)
        return None, "bad"
    try:
        data = json.loads(text)
    except ValueError:
        _set_warning(filename, "it is not valid JSON", home)
        return None, "bad"
    if not isinstance(data, dict):
        _set_warning(filename, "it must be a JSON object", home)
        return None, "bad"
    return data, ""


def _clamp(n, lo, hi):
    return max(lo, min(hi, n))


def themed(home=None):
    """{weekday 0-6: (slot, label, link)} or None."""
    data, flag = _load_json("calendar.json", home)
    if data is None:
        return None
    try:
        raw = data.get("themed")
        if not isinstance(raw, dict):
            raise ValueError("themed")
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        out = {}
        for i, day in enumerate(days):
            row = raw.get(day)
            if not isinstance(row, dict):
                raise ValueError(day)
            slot = str(row.get("slot") or "")
            label = str(row.get("label") or "").strip()
            link = row.get("link")
            if slot not in SLOT_NAMES or not label or len(label) > 180:
                raise ValueError(day)
            if link in ("", None):
                link = None
            elif not isinstance(link, str) or not SITE_RE.match(link):
                raise ValueError("link")
            out[i] = (slot, label, link)
        _set_warning("calendar.json", None, home)
        return out
    except (TypeError, ValueError):
        _set_warning("calendar.json", "a weekday, slot or link is not one of the allowed values", home)
        return None


def saturday(home=None):
    """{'beginner_every_weeks', 'community_every'} or None. Numbers outside 1-8 are clamped and noted.
    A calendar file whose weekday posts are not usable is not used for the Saturday numbers either."""
    if themed(home) is None:
        return None
    data, flag = _load_json("calendar.json", home)
    if data is None:
        return None
    try:
        b, c = int(data.get("beginner_every_weeks")), int(data.get("community_every"))
    except (TypeError, ValueError):
        _set_warning("calendar.json", "the Saturday numbers are not whole numbers", home)
        return None
    cb, cc = _clamp(b, 1, 8), _clamp(c, 1, 8)
    if (cb, cc) != (b, c):
        _set_warning("saturday", "the Saturday rotation was clamped to every %d and %d weeks (allowed 1 to 8)" % (cb, cc), home)
    else:
        _set_warning("saturday", None, home)
    return {"beginner_every_weeks": cb, "community_every": cc}


def timetable(home=None):
    """([(name, hour, minute), ...], (list_hour, list_minute)) or None. Hours outside the night window are clamped."""
    data, flag = _load_json("timetable.json", home)
    if data is None:
        return None
    try:
        rows = data.get("steps")
        list_at = data.get("list_at") or {}
        if not isinstance(rows, list) or [r.get("name") for r in rows] != list(STEP_NAMES):
            raise ValueError("steps")
        steps, notes = [], []
        for row in rows:
            h, m = int(row["hour"]), int(row["minute"])
            ch, cm = _clamp(h, 0, 6), _clamp(m, 0, 59)
            if (ch, cm) != (h, m):
                notes.append(row["name"])
            steps.append((row["name"], ch, cm))
        lh, lm = _clamp(int(list_at["hour"]), 0, 9), _clamp(int(list_at["minute"]), 0, 59)
        if (lh, lm) != (int(list_at["hour"]), int(list_at["minute"])):
            notes.append("list")
        last = steps[-1][1] * 60 + steps[-1][2]
        if lh * 60 + lm <= last:
            raise ValueError("list")
        if notes:
            _set_warning("timetable.json", "some times were clamped into the night window (00:00-06:59, list by 09:59): %s" % ", ".join(notes), home)
        else:
            _set_warning("timetable.json", None, home)
        return steps, (lh, lm)
    except (TypeError, ValueError, KeyError):
        _set_warning("timetable.json", "it must list the same night steps, with the list after the last step", home)
        return None


def xpost_limits(home=None):
    """{'window': ((h, m), (h, m)), 'min_gap_minutes', 'max_per_day'} or None. Out-of-range numbers are clamped."""
    data, flag = _load_json("xpost.json", home)
    if data is None:
        return None
    try:
        sh, sm = _hm(data.get("window_start"))
        eh, em = _hm(data.get("window_end"))
        gap, cap = int(data.get("min_gap_minutes")), int(data.get("max_per_day"))
    except (TypeError, ValueError):
        _set_warning("xpost.json", "the times or numbers could not be read", home)
        return None
    csh, ceh = _clamp(sh, 6, 12), _clamp(eh, 16, 22)
    cgap, ccap = _clamp(gap, 30, 360), _clamp(cap, 1, 6)
    if csh * 60 + sm >= ceh * 60 + em:
        _set_warning("xpost.json", "the window is empty, so the built-in 09:00-19:00 is used", home)
        return None
    clamped = (csh, ceh, cgap, ccap) != (sh, eh, gap, cap)
    if clamped:
        _set_warning("xpost.json", "limits were clamped to a safe range (start 06:00-12:00, end 16:00-22:00, gap 30-360 min, at most 1-6 a day)", home)
    else:
        _set_warning("xpost.json", None, home)
    return {"window": ((csh, sm), (ceh, em)), "min_gap_minutes": cgap, "max_per_day": ccap}


def _hm(value):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or "").strip())
    if not m:
        raise ValueError("time")
    h, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= minute <= 59):
        raise ValueError("time")
    return h, minute


def help_groups(defaults, home=None):
    """The help groups, with a bad group replaced by its built-in text. None when the file is missing or not JSON."""
    data, flag = _load_json("help.json", home)
    if data is None:
        return None
    rows = data.get("groups")
    if not isinstance(rows, list):
        _set_warning("help.json", "it needs a groups list", home)
        return None
    by_key = {}
    for row in rows:
        if isinstance(row, dict) and row.get("key") in GROUP_KEYS:
            by_key[row["key"]] = row
    out, bad = [], []
    for key, title, lines in defaults:
        row = by_key.get(key)
        if not row:
            out.append((key, title, list(lines)))
            bad.append(key)
            continue
        new_title = str(row.get("title") or "").strip()
        new_lines = row.get("lines")
        if not new_title or len(new_title) > 80 or not isinstance(new_lines, list) or not new_lines or len(new_lines) > 24:
            out.append((key, title, list(lines)))
            bad.append(key)
            continue
        clean = []
        ok_group = True
        for line in new_lines:
            if not isinstance(line, str) or not line.strip() or len(line) > 240 or SECRET_RE.search(line) or INJECT_RE.search(line):
                ok_group = False
                break
            clean.append(line.strip())
        if not ok_group:
            out.append((key, title, list(lines)))
            bad.append(key)
        else:
            out.append((key, new_title, clean))
    if bad:
        _set_warning("help.json", "some groups were not usable and the built-in text is used for them: %s" % ", ".join(bad), home)
    else:
        _set_warning("help.json", None, home)
    return out


def _normalize(name, content):
    """Turn chat content into the text that would be saved. -> (text or None, error, clamp note)."""
    if name.endswith(".md"):
        ok, why = valid_prose(content, minimum=20 if name == "audience.md" else 40)
        if not ok:
            return None, why, ""
        if name == "audience.md":
            parts = _parse_audience(content)
            if set(parts) != {"advanced", "beginner", "any"}:
                return None, "it needs the three sections ## advanced, ## beginner and ## any", ""
        return content.strip() + "\n", "", ""
    try:
        data = json.loads(content)
    except ValueError:
        return None, "it is not valid JSON", ""
    if name == "calendar.json":
        return _normalize_calendar(data)
    if name == "timetable.json":
        return _normalize_timetable(data)
    if name == "xpost.json":
        return _normalize_xpost(data)
    if name == "help.json":
        return _normalize_help(data)
    return None, "that file cannot be edited", ""


def _normalize_calendar(data):
    if not isinstance(data, dict) or not isinstance(data.get("themed"), dict):
        return None, "it needs themed, beginner_every_weeks and community_every", ""
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    themed = {}
    for day in days:
        row = data["themed"].get(day)
        if not isinstance(row, dict) or str(row.get("slot") or "") not in SLOT_NAMES:
            return None, "the %s slot must be one of the posts Pixin already knows how to write" % day, ""
        label = str(row.get("label") or "").strip()
        if not label or len(label) > 180:
            return None, "the %s label is missing or too long" % day, ""
        link = row.get("link")
        if link in ("", None):
            link = None
        elif not isinstance(link, str) or not SITE_RE.match(link):
            return None, "links can only be https://www.pixelsdojo.xyz/ pages", ""
        themed[day] = {"slot": row["slot"], "label": label, "link": link}
    try:
        b, c = int(data.get("beginner_every_weeks")), int(data.get("community_every"))
    except (TypeError, ValueError):
        return None, "the Saturday numbers must be whole numbers", ""
    cb, cc = _clamp(b, 1, 8), _clamp(c, 1, 8)
    note = "" if (cb, cc) == (b, c) else "Saturday rotation clamped to every %d and %d weeks." % (cb, cc)
    text = json.dumps({"themed": themed, "beginner_every_weeks": cb, "community_every": cc}, indent=2) + "\n"
    return text, "", note


def _normalize_timetable(data):
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None, "it needs steps and list_at", ""
    if [r.get("name") for r in data["steps"] if isinstance(r, dict)] != list(STEP_NAMES):
        return None, "the night steps cannot be added, removed or renamed", ""
    steps, notes = [], []
    for row in data["steps"]:
        try:
            h, m = int(row["hour"]), int(row["minute"])
        except (TypeError, ValueError, KeyError):
            return None, "each step needs an hour and a minute", ""
        ch, cm = _clamp(h, 0, 6), _clamp(m, 0, 59)
        if (ch, cm) != (h, m):
            notes.append(row["name"])
        steps.append({"name": row["name"], "hour": ch, "minute": cm})
    try:
        lh, lm = int(data["list_at"]["hour"]), int(data["list_at"]["minute"])
    except (TypeError, ValueError, KeyError):
        return None, "list_at needs an hour and a minute", ""
    clh, clm = _clamp(lh, 0, 9), _clamp(lm, 0, 59)
    if (clh, clm) != (lh, lm):
        notes.append("the list")
    if clh * 60 + clm <= steps[-1]["hour"] * 60 + steps[-1]["minute"]:
        return None, "the list time has to be after the last night step", ""
    note = ("Times clamped into the night window: %s." % ", ".join(notes)) if notes else ""
    return json.dumps({"steps": steps, "list_at": {"hour": clh, "minute": clm}}, indent=2) + "\n", "", note


def _normalize_xpost(data):
    if not isinstance(data, dict):
        return None, "it needs window_start, window_end, min_gap_minutes and max_per_day", ""
    for banned in ("enabled", "posting", "X_POSTING", "key", "token", "secret"):
        if banned in data:
            return None, "auto-post limits cannot turn posting on or change keys", ""
    try:
        sh, sm = _hm(data.get("window_start"))
        eh, em = _hm(data.get("window_end"))
        gap, cap = int(data["min_gap_minutes"]), int(data["max_per_day"])
    except (TypeError, ValueError, KeyError):
        return None, "the times must look like 09:00 and the limits must be whole numbers", ""
    csh, ceh = _clamp(sh, 6, 12), _clamp(eh, 16, 22)
    cgap, ccap = _clamp(gap, 30, 360), _clamp(cap, 1, 6)
    if csh * 60 + sm >= ceh * 60 + em:
        return None, "the window would be empty after the safe limits are applied", ""
    note = ""
    if (csh, ceh, cgap, ccap) != (sh, eh, gap, cap):
        note = "Limits clamped to a safe range (start 06:00-12:00, end 16:00-22:00, gap 30-360 minutes, 1-6 a day)."
    body = {"window_start": "%02d:%02d" % (csh, sm), "window_end": "%02d:%02d" % (ceh, em), "min_gap_minutes": cgap, "max_per_day": ccap}
    return json.dumps(body, indent=2) + "\n", "", note


def _normalize_help(data):
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        return None, "it needs a groups list", ""
    seen = []
    for row in data["groups"]:
        if not isinstance(row, dict) or row.get("key") not in GROUP_KEYS:
            return None, "each group key must be one of: %s" % ", ".join(GROUP_KEYS), ""
        title = str(row.get("title") or "").strip()
        lines = row.get("lines")
        if not title or len(title) > 80 or not isinstance(lines, list) or not (1 <= len(lines) <= 24):
            return None, "the %s group needs a short title and 1 to 24 lines" % row.get("key"), ""
        clean = []
        for line in lines:
            if not isinstance(line, str) or not line.strip() or len(line) > 240 or SECRET_RE.search(line) or INJECT_RE.search(line):
                return None, "a help line is empty, too long, or tries to change locked rules", ""
            clean.append(line.strip())
        seen.append({"key": row["key"], "title": title, "lines": clean})
    if [r["key"] for r in seen] != list(GROUP_KEYS):
        return None, "the groups must stay in this order: %s" % ", ".join(GROUP_KEYS), ""
    return json.dumps({"groups": seen}, indent=2) + "\n", "", ""


def _diff(old, new, name):
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=name + " (now)", tofile=name + " (new)", lineterm=""))
    text = "\n".join(lines[:80])
    if len(lines) > 80:
        text += "\n... (%d more lines)" % (len(lines) - 80)
    return text or "(no change)"


def preview(name, content):
    """Validate and diff. Does not write. -> dict ok, error, diff, note, text."""
    canon = canonical(name)
    if not canon:
        return {"ok": False, "error": "That is not a behaviour file. The files are: %s." % ", ".join(PIECES)}
    text, err, note = _normalize(canon, content if isinstance(content, str) else "")
    if err:
        return {"ok": False, "error": err}
    path = _safe(canon)
    try:
        old = _read(path) if path and os.path.isfile(path) else ""
    except OSError:
        old = ""
    return {"ok": True, "name": canon, "diff": _diff(old, text, canon), "note": note, "text": text, "changed": old != text}


def commit(name, content):
    """Validate, write, and append the changelog. Refuses anything outside the behaviour folder."""
    got = preview(name, content)
    if not got["ok"]:
        return got
    path = _safe(got["name"])
    if not path:
        return {"ok": False, "error": "That path is not in the behaviour folder."}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic(path, got["text"])
        _append_changelog(got["name"], got["diff"])
        _set_warning(got["name"], None)
    except OSError as err:
        return {"ok": False, "error": "The file could not be saved (%s)." % type(err).__name__}
    return got


def _append_changelog(name, diff):
    path = os.path.join(directory(), "changelog.md")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    block = "\n## %s\n%s saved from the owner's chat.\n%s\n" % (stamp, name, diff[:1500])
    try:
        prev = _read(path) if os.path.isfile(path) else "# Behaviour changelog\n"
    except OSError:
        prev = "# Behaviour changelog\n"
    _atomic(path, prev.rstrip() + "\n" + block)


def read_piece(name):
    """The text of one behaviour file, the changelog, the warnings, or a listing. Never a path outside the folder."""
    raw = str(name or "").strip()
    if raw.lower() in ("list", "all", ""):
        d = directory()
        lines = ["Behaviour folder: %s" % d]
        for piece in PIECES:
            lines.append("- %s: %s" % (piece, "there" if os.path.isfile(os.path.join(d, piece)) else "not created yet (the built-in text is used)"))
        return "\n".join(lines)
    if raw.lower() in ("changelog", "changelog.md"):
        path = _safe("changelog.md")
        if not path or not os.path.isfile(path):
            return "No behaviour changes have been saved yet."
        return _read(path)[-4000:]
    if raw.lower() in ("warnings", "warnings.json"):
        w = warnings()
        return "No behaviour file was rejected." if not w else "\n".join("%s: %s" % (k, v) for k, v in sorted(w.items()))
    canon = canonical(raw)
    if canon:
        path = _safe(canon)
        if not path or not os.path.isfile(path):
            return "That file is not on the volume yet, so the built-in text is used. Ask me to show the built-in text, or save a new one."
        return _read(path)
    if raw.endswith(".new-default.md") or raw.endswith(".new-default.json"):
        path = _safe(raw)
        if path and os.path.isfile(path) and os.path.basename(path) == raw:
            return _read(path)
    return "That is not a behaviour file. The files are: %s." % ", ".join(PIECES)


def report():
    """Read-only summary for pixin_status. Never writes."""
    d = directory()
    if not os.path.isdir(d):
        return "Behaviour files are not set up yet. After the next boot they are in the WebUI folder pixin-behaviour."
    lines = ["Behaviour files are in the WebUI folder pixin-behaviour."]
    for piece in PIECES:
        lines.append("- %s: %s" % (piece, "edited file" if os.path.isfile(os.path.join(d, piece)) else "built-in (file not there)"))
    w = warnings()
    if w:
        lines.append("Using the built-in text for:")
        lines += ["- %s: %s" % (k, v) for k, v in sorted(w.items())]
    else:
        lines.append("No file was rejected.")
    try:
        offers = sorted(f for f in os.listdir(d) if ".new-default." in f)
    except OSError:
        offers = []
    if offers:
        lines.append("A newer built-in copy is beside your file: " + ", ".join(offers))
    return "\n".join(lines)
