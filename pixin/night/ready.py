"""The ONE file "Ready to post.md" in the WebUI workspace: every approved post, newest first, each as its own block holding ONLY the final text
(no numbers, no notes inside the block), threads split per tweet with a "Tweet 1/5" label above each block. Rejected or pending items never appear.
Rebuilt from the tracker every time (so it can never drift), written atomically."""
import json
import os

from . import calendar, rules

FILE = os.environ.get("PIXIN_READY_FILE") or os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "workspace", "Ready to post.md")
KIND = {"post": "Post", "news": "News post", "thread": "Thread", "wiki_article": "Post sharing a new wiki article"}
HEADER = ("# Ready to post\n\nNewest first. Each box holds only the final text: copy it and paste it into X. "
          "Approve or reject on Telegram; rejected posts never appear here.\n")


def fence(text):
    f = "```"
    while f in text:
        f += "`"
    return "%s\n%s\n%s" % (f, text, f)


def render(store, limit=60):
    out = [HEADER]
    items = store.approved_posts(limit)
    if not items:
        out.append("Nothing approved yet.\n")
    for it in items:
        tweets = rules.split_thread(it["text"])
        out.append("## %s · %s" % (KIND.get(it["kind"], "Post"), calendar.pretty(it["day"])) + (" (%d tweets)" % len(tweets) if len(tweets) > 1 else ""))
        if it["kind"] == "wiki_article":
            out.append("_Post this after you publish the wiki article in /admin._")
        if len(tweets) == 1:
            out.append(fence(tweets[0]))
        else:
            for i, t in enumerate(tweets, 1):
                out.append("**Tweet %d/%d**\n\n%s" % (i, len(tweets), fence(t)))
        out.append("")
    return "\n\n".join(out).rstrip() + "\n"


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
    not the default, so the file is also placed in those."""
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
    """Writes the file; returns its path. Raises OSError if it cannot be written (the caller says so). The same file is also written into the other workspace
    folders the WebUI knows (only folders that already exist and can be written; a failure there never matters)."""
    path = path or FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    text = render(store)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    if path == FILE:
        for folder, _ in webui_workspaces():
            target = os.path.join(folder, os.path.basename(path))
            if os.path.realpath(target) == os.path.realpath(path) or not os.path.isdir(folder):
                continue
            try:
                with open(target + ".tmp", "w", encoding="utf-8") as fh:
                    fh.write(text)
                os.replace(target + ".tmp", target)
            except OSError:
                pass
    return path
