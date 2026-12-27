"""The ONE file "Ready to post.md" in the WebUI workspace: every approved post, newest first, each as its own block holding ONLY the final text
(no numbers, no notes inside the block), threads split per tweet with a "Tweet 1/5" label above each block. Rejected or pending items never appear.
Rebuilt from the tracker every time (so it can never drift), written atomically."""
import json
import os

from . import calendar, rules

FILE = os.environ.get("PIXIN_READY_FILE") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "workspace", "Ready to post.md")
STALE_DAYS = int(os.environ.get("PIXIN_READY_STALE_DAYS", "7") or 7)
KIND = {"post": "Post", "news": "News post", "thread": "Thread", "wiki_article": "Post sharing a new wiki article",
        "mention_reply": "Reply to an X mention"}
HEADER = ("# Ready to post\n\nNewest first. Each box holds only the final text: copy it and paste it into X. "
          "Approve or reject on Telegram; rejected posts never appear here.\n\n"
          "When you have posted something: Telegram `posted 14` (the number after # in its heading), `posted all`, or the button \"Mark all as posted\" in /admin -> Pixin. "
          "A posted item leaves this file. Approved items older than %d days that were never marked go to \"Not posted\" at the bottom (nothing is deleted).\n")


def fence(text):
    f = "```"
    while f in text:
        f += "`"
    return "%s\n%s\n%s" % (f, text, f)


def split_by_age(items, now=None):
    """-> (recent, stale): approved items decided within STALE_DAYS days, and the older ones that were never marked as posted."""
    import datetime
    now = now or datetime.datetime.utcnow()
    limit = (now - datetime.timedelta(days=STALE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    recent = [i for i in items if (i.get("decided") or "9999") >= limit]
    return recent, [i for i in items if i not in recent]


def _block(it):
    tweets = rules.split_thread(it["text"])
    fb = it.get("platform") == "Facebook"
    out = ["## #%d · %s · %s" % (it["id"], "Facebook post" if fb else KIND.get(it["kind"], "Post"), calendar.pretty(it["day"])) + (" (%d tweets)" % len(tweets) if len(tweets) > 1 and not fb else "")]
    if fb:
        out.append("_Paste this into Facebook (posted by hand for now). Post it after the article is published._")
        out.append(fence(it["text"]))
        out.append("")
        return out
    if it["kind"] == "wiki_article":
        out.append("_Post this after you publish the wiki article in /admin._")
    if len(tweets) == 1:
        out.append(fence(tweets[0]))
    else:
        for i, t in enumerate(tweets, 1):
            out.append("**Tweet %d/%d**\n\n%s" % (i, len(tweets), fence(t)))
    out.append("")
    return out


def render(store, limit=60, now=None):
    out = [HEADER % STALE_DAYS]
    items = store.approved_posts(limit)
    recent, stale = split_by_age(items, now)
    if not recent:
        out.append("Nothing waiting to be posted.\n")
    for it in recent:
        out += _block(it)
    if stale:
        out.append("# Not posted\n\nApproved more than %d days ago and never marked as posted. Still here, not deleted: `posted <number>` if you did post it." % STALE_DAYS)
        for it in stale:
            out += _block(it)
    return "\n\n".join(out).rstrip() + "\n"


def ready_ids(store, include_stale=False):
    """The item ids in the file: the recent ones (those 'posted all' marks), or all of them."""
    items = store.approved_posts(60)
    recent, stale = split_by_age(items)
    return [i["id"] for i in (items if include_stale else recent)]


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _webui_state_dirs():
    base = os.environ.get("HERMES_WEBUI_STATE_DIR") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "webui")
    out = [base]
    try:
        out += [os.path.join(base, d) for d in sorted(os.listdir(base)) if os.path.isdir(os.path.join(base, d))]      # per-profile state folders
    except OSError:
        pass
    return out


def webui_workspaces():
    """Every workspace folder the WebUI knows: its default (environment), its saved list (workspaces.json), its last-used one (last_workspace.txt) and the
    default in settings.json. -> [(path, where it was found)]. The WebUI's file panel shows the workspace of the open chat, which can be a saved one that is
    not the default (used by the ready_check job to report; the file is written only to FILE)."""
    found = []
    d = os.environ.get("HERMES_WEBUI_DEFAULT_WORKSPACE")
    if d:
        found.append((d, "HERMES_WEBUI_DEFAULT_WORKSPACE"))
    for state in _webui_state_dirs():
        try:
            for w in json.loads(_read(os.path.join(state, "workspaces.json"))):
                if isinstance(w, dict) and w.get("path"):
                    found.append((str(w["path"]), os.path.join(state, "workspaces.json")))
        except (OSError, ValueError, TypeError):
            pass
        try:
            lw = _read(os.path.join(state, "last_workspace.txt")).strip()
            if lw:
                found.append((lw, os.path.join(state, "last_workspace.txt")))
        except OSError:
            pass
        try:
            sd = (json.loads(_read(os.path.join(state, "settings.json"))) or {}).get("default_workspace")
            if sd:
                found.append((str(sd), os.path.join(state, "settings.json")))
        except (OSError, ValueError, AttributeError):
            pass
    seen, out = set(), []
    for p, where in found:
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            out.append((rp, where))
    return out


def write(store, path=None):
    """Writes the file; returns its path. Raises OSError if it cannot be written (the caller says so)."""
    path = path or FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    text = render(store)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path
