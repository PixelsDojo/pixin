"""The ONE file "Ready to post.md" in the WebUI workspace: every approved post, newest first, each as its own block holding ONLY the final text
(no numbers, no notes inside the block), threads split per tweet with a "Tweet 1/5" label above each block. Rejected or pending items never appear.
Rebuilt from the tracker every time (so it can never drift), written atomically."""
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


def write(store, path=None):
    """Writes the file; returns its path. Raises OSError if it cannot be written (the caller says so)."""
    path = path or FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(render(store))
    os.replace(tmp, path)
    return path
