"""Boot-time clean-up of Pixin's own chat memory (MEMORY.md and USER.md in HERMES_HOME/memories, entries separated by a line holding only the section sign).
A memory entry that tells him to open sentences with a catchphrase ("Hop") makes him start almost every sentence with it: such an entry is REMOVED. Only an entry that holds the
word AND talks about style (start, say, open, greet, catchphrase, sentence, word, phrase, always, every, reply, answer) is touched; a file is rewritten only when something goes.
Never raises; the original file is kept as <name>.bak. Standard library only."""
import os
import re
import sys

DELIM = "\n§\n"
CATCH_RE = re.compile(r"(?i)\bhop\b")
STYLE_RE = re.compile(r"(?i)\b(start|starts|begin|begins|open|opens|opening|say|says|greet|greeting|catchphrase|catch-phrase|sentence|sentences|word|phrase|always|every|each|reply|replies|answer|answers|sound|voice|style)\b")


def is_catchphrase_entry(entry):
    return bool(CATCH_RE.search(entry) and STYLE_RE.search(entry))


def clean_text(text):
    """-> (new text, [the removed entries])"""
    entries = text.split(DELIM)
    keep = [e for e in entries if not is_catchphrase_entry(e)]
    return DELIM.join(keep), [e for e in entries if is_catchphrase_entry(e)]


def clean_dir(memories_dir, log=print):
    """-> the number of entries removed."""
    removed_total = 0
    for name in ("MEMORY.md", "USER.md"):
        path = os.path.join(memories_dir, name)
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            continue
        new, removed = clean_text(text)
        if not removed:
            continue
        try:
            with open(path + ".bak", "w", encoding="utf-8") as fh:
                fh.write(text)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(new)
            st = os.stat(path)
            os.replace(tmp, path)
            try:
                os.chown(path, st.st_uid, st.st_gid)
            except OSError:
                pass
            removed_total += len(removed)
            log("[pixin-memory] removed %d catchphrase entr%s from %s (the old file is kept as %s.bak)" % (len(removed), "y" if len(removed) == 1 else "ies", name, name))
        except OSError as err:
            log("[pixin-memory] could not clean %s: %s" % (name, err))
    return removed_total


if __name__ == "__main__":
    clean_dir(os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "memories"))
    sys.exit(0)
