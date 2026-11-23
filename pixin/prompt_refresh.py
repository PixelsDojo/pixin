#!/usr/bin/env python3
"""After a release that changes SOUL.md, the tools or the plugin: make existing chats use the new ones.

Hermes stores each chat's system prompt and its tool list and reuses them for every later message of that chat, so a chat opened before a release keeps the OLD
SOUL.md and the OLD tools until a new chat is opened. At boot this script compares a fingerprint of what the model is given (SOUL.md, the tool definitions, the
plugin) with the one from the last boot. If it changed, it clears the STORED system prompt and tool list of every chat (Hermes' own SessionDB calls), and Hermes
rebuilds them from the new files on the next message of each chat.

The chat history (every message, every title, every session) is not touched: only those two stored items are cleared. Runs as the hermes user, before the
services start (nothing else is writing). Never stops the boot: a problem is printed and the fingerprint is NOT saved, so the next boot tries again."""
import hashlib
import os
import sqlite3
import sys

HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR") or os.path.join(HERMES_HOME, "pixin")
FINGERPRINT = os.path.join(DATA_DIR, "prompt-fingerprint")
PIXIN_DIR = os.environ.get("PIXIN_DIR") or os.path.dirname(os.path.abspath(__file__))


def fingerprint():
    """Hash of everything that decides what the model is given: the SOUL.md Hermes reads, the tool definitions, the plugin."""
    h = hashlib.sha256()
    paths = [os.path.join(HERMES_HOME, "SOUL.md"), os.path.join(PIXIN_DIR, "pixin_mcp.py"), os.path.join(PIXIN_DIR, "status.py")]
    plugins = os.path.join(HERMES_HOME, "plugins")
    for plug in sorted(os.path.join(plugins, d) for d in (os.listdir(plugins) if os.path.isdir(plugins) else []) if d.startswith("pixin-")):
        for root, dirs, files in sorted(os.walk(plug)):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            paths += [os.path.join(root, f) for f in sorted(files) if not f.endswith(".pyc")]
    for p in paths:
        h.update(p.replace(HERMES_HOME, "~").encode())
        try:
            with open(p, "rb") as fh:
                h.update(fh.read())
        except OSError:
            h.update(b"<missing>")
    return h.hexdigest()


def session_ids(db_path):
    con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=10)
    try:
        return [r[0] for r in con.execute("SELECT id FROM sessions")]
    finally:
        con.close()


def clear_stored_prompts(db_path=None):
    """-> how many chats had their stored system prompt and tool list cleared. History is not touched."""
    db_path = db_path or os.path.join(HERMES_HOME, "state.db")
    if not os.path.exists(db_path):
        return 0
    ids = session_ids(db_path)
    if not ids:
        return 0
    from hermes_state import SessionDB                               # Hermes' own code: the clear is the same call Hermes makes itself
    db = SessionDB()
    try:
        for sid in ids:
            db.update_system_prompt(sid, None)
            db.update_session_tool_names(sid, None)
    finally:
        close = getattr(db, "close", None)
        if close:
            close()
    return len(ids)


def main():
    now = fingerprint()
    try:
        with open(FINGERPRINT, "r", encoding="utf-8") as fh:
            before = fh.read().strip()
    except OSError:
        before = ""
    if before == now:
        print("[pixin-prompt] SOUL.md, tools and plugin unchanged since the last boot: chats keep their stored prompts", flush=True)
        return 0
    try:
        n = clear_stored_prompts()
    except Exception as err:                                          # the boot goes on; the next boot tries again
        print("[pixin-prompt] WARNING: could not refresh the stored prompts (%s: %s); will retry at the next boot" % (type(err).__name__, str(err)[:120]), flush=True)
        return 0
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(FINGERPRINT, "w", encoding="utf-8") as fh:
        fh.write(now + "\n")
    print("[pixin-prompt] SOUL.md, tools or plugin changed: cleared the stored system prompt and tool list of %d chat(s); chat history kept; each chat rebuilds them on its next message" % n, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
