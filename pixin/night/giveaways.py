"""The monthly X giveaway: the reminder a week ahead, the announcement post (draft for approval), and the winner post (draft for approval). Standard library only.

How it works NOW (P3a-2): the owner gives the date, the prize and the runner-up prizes in Telegram; Pixin drafts the post with the entry rules. The owner checks the
entries and spins the wheel herself and tells Pixin the result (`winner @handle`, `runnerup @handle`); Pixin drafts the winner post. Pixin never picks a winner.

Data (built so P5 plugs in without a change): `giveaways` (one row per giveaway: date, ends, prize, runner-up prizes, the entry rules), `giveaway_entries` (P5 fills it:
who liked, who tagged a friend in a reply, who follows, and whether that makes them eligible) and `giveaway_draws` (one row per draw: method 'manual' now, 'auto' in P5,
the random seed, how many entrants, the winners with their places, status 'recorded' or 'proposed' (P5: waits for the owner's yes before anything is announced))."""
import datetime
import os
import re

from . import calendar

HANDLE = re.compile(r"^@?([A-Za-z0-9_]{1,15})$")
OWN_HANDLE = (os.environ.get("PIXIN_X_HANDLE") or "pixelsdojo").lstrip("@")
RULES = ["like this post", "tag a friend in a reply", "follow @%s" % OWN_HANDLE]           # how to enter (from the owner, 19 Nov 2026)
REMIND_DAYS = 7
KEEP_DAYS = 25                    # a giveaway counts as the current one until this many days after its date (then next month's date is asked)


def handle_of(text):
    m = HANDLE.match((text or "").strip())
    return m.group(1) if m else None


def day_of(row):
    return datetime.date.fromisoformat(row["date"])


def current(store, today):
    """The giveaway Pixin works on now: the latest one whose date is not more than KEEP_DAYS days behind us. None when there is none."""
    rows = [r for r in store.giveaways() if day_of(r) >= today - datetime.timedelta(days=KEEP_DAYS)]
    return rows[-1] if rows else None


def sync_meta(store):
    """The owner's `giveaway YYYY-MM-DD` is kept in the tracker's meta table (as before); it becomes a giveaway row."""
    d = store.get("giveaway_date")
    if d and not store.giveaway_by_date(d):
        return store.add_giveaway(d)
    return None


def pretty(date_str):
    return calendar.pretty(datetime.date.fromisoformat(date_str)) if date_str else "no date"


def post_facts(g):
    lines = ["GIVEAWAY FACTS (from the owner, confirmed). This is the monthly Pixels Dojo giveaway on X.",
             "Prize: %s" % g["prize"],
             ("Runner-up prizes: %s" % g["runner_prizes"]) if g.get("runner_prizes") else "Runner-up prizes: none announced (do not mention any)",
             "How to enter (all three): " + "; ".join("%d) %s" % (i, r) for i, r in enumerate(RULES, 1)) + ".",
             "The winner and the runner-ups are picked at random from everyone who qualifies.",
             "The giveaway starts: %s." % pretty(g["date"])]
    if g.get("ends"):
        lines.append("It ends: %s." % pretty(g["ends"]))
    return "\n".join(lines)


POST_INSTRUCTION = ("Write ONE giveaway post for X. Name the prize%s exactly as given in the facts. Say how to enter, with all three steps: like this post, tag a friend in a reply, follow %s. "
                    "Say the winner is picked at random. Add NO other condition, no odds, no 'retweet', no delivery details, no price talk. Friendly and excited, no hype or filler.")


def post_spec(g):
    return {"audience": "any", "topic": "giveaway post " + g["date"], "link": "", "facts": post_facts(g),
            "instruction": POST_INSTRUCTION % (" and the runner-up prizes" if g.get("runner_prizes") else "", "@" + OWN_HANDLE)}


def winners_of(store, g):
    """[(place, handle)] as the owner told Pixin (place 1 = winner, 2... = runner-ups, in the order she gave them)."""
    d = store.draw_for(g["n"], "manual")
    return [(w["place"], w["handle"]) for w in d["winners"]] if d else []


def winner_facts(g, winners):
    lines = ["GIVEAWAY RESULT (from the owner, confirmed). The monthly Pixels Dojo giveaway on X has been drawn at random from everyone who qualified.",
             "Prize: %s" % g["prize"]]
    first = [h for p, h in winners if p == 1]
    ups = [(p, h) for p, h in winners if p > 1]
    lines.append("Winner: @%s" % first[0] if first else "Winner: not given")
    if ups:
        lines.append("Runner-ups: " + ", ".join("%s @%s" % ({2: "2nd", 3: "3rd"}.get(p, "%dth" % p), h) for p, h in ups))
    if g.get("runner_prizes"):
        lines.append("Runner-up prizes: %s" % g["runner_prizes"])
    lines.append("The giveaway started: %s." % pretty(g["date"]))
    return "\n".join(lines)


def winner_spec(g, winners):
    handles = ["@" + h for _, h in winners]
    return {"audience": "any", "topic": "giveaway winner " + g["date"], "link": "", "facts": winner_facts(g, winners), "tags": handles,
            "instruction": ("Write ONE post announcing the giveaway result: congratulate the winner%s and thank everyone who entered. Do NOT write any @handle: the code adds the winners' handles. "
                            "Say the prize as given. Do not say how or when the prize is delivered (not given). Friendly, no hype.") % (" and the runner-ups" if len(winners) > 1 else "")}


def status_text(store, today):
    g = current(store, today)
    if not g:
        return "No giveaway is set up yet. Type the date like this: giveaway 2026-12-12"
    w = winners_of(store, g)
    lines = ["Giveaway: %s%s" % (pretty(g["date"]), (", ends " + pretty(g["ends"])) if g.get("ends") else ""),
             "Prize: %s" % (g["prize"] or "not given yet. Type: giveaway prize: <the prize>"),
             "Runner-up prizes: %s" % (g["runner_prizes"] or "none yet. Type: giveaway runnerups: <the prizes>"),
             "How to enter: " + "; ".join(RULES) + ". You spin the wheel and pick the winner. I never pick.",
             "Winner: %s" % (", ".join("%s @%s" % ("winner" if p == 1 else "runner-up %d" % (p - 1), h) for p, h in w) or "not told yet. Type: winner @name")]
    return "\n".join(lines)


def handle_command(store, cmd, today):
    """The owner's giveaway commands that only record something. cmd: ('giveaway_prize', text) / ('giveaway_runner', text) / ('giveaway_end', 'YYYY-MM-DD') / ('winner', [handle])
    / ('runnerup', [handles]) / ('winner_remove', [handles]) / ('giveaway_status',). -> reply text"""
    sync_meta(store)
    kind = cmd[0]
    if kind == "giveaway_status":
        return status_text(store, today)
    g = current(store, today)
    if not g:
        return "I do not know the giveaway date yet. Type the date like this: giveaway 2026-12-12"
    if kind == "giveaway_prize":
        store.set_giveaway(g["n"], prize=cmd[1][:300])
        return "Prize saved: %s.%s" % (cmd[1][:300], " I will write the giveaway post for your yes tonight. Want it now? Type: giveaway post" if 0 <= (day_of(g) - today).days <= REMIND_DAYS else
                                      " I will write the post for your yes from %s. Want it now? Type: giveaway post" % pretty((day_of(g) - datetime.timedelta(days=REMIND_DAYS)).isoformat()))
    if kind == "giveaway_runner":
        none = re.match(r"(?i)^(none|no|-)$", cmd[1].strip())
        store.set_giveaway(g["n"], runner_prizes="" if none else cmd[1][:300])
        return "Runner-up prizes %s." % ("removed. The post will not mention any" if none else "saved: " + cmd[1][:300])
    if kind == "giveaway_end":
        store.set_giveaway(g["n"], ends=cmd[1])
        return "Got it. The giveaway ends %s and the post will say so." % pretty(cmd[1])
    d = store.draw_for(g["n"], "manual", create=True)
    ws, out = d["winners"], []
    for h in cmd[1]:
        low = h.lower()
        if kind == "winner_remove":
            if any(w["handle"].lower() == low for w in ws):
                ws = [w for w in ws if w["handle"].lower() != low]
                out.append("Removed @%s." % h)
            else:
                out.append("@%s was not on the list." % h)
        elif any(w["handle"].lower() == low for w in ws):
            out.append("@%s is already on the list." % h)
        elif kind == "winner":
            first = [w for w in ws if w["place"] == 1]
            if first:
                out.append("I already have a winner (@%s). To change it, type: winner remove @%s" % (first[0]["handle"], first[0]["handle"]))
                break
            ws.append({"place": 1, "handle": h})
            out.append("Winner @%s saved." % h)
        else:
            ws.append({"place": max([w["place"] for w in ws] + [1]) + 1, "handle": h})
            out.append("Runner-up @%s saved." % h)
    ws.sort(key=lambda w: w["place"])
    store.set_draw_winners(d["id"], ws)
    if kind != "winner_remove" and any(w["place"] == 1 for w in ws):
        out.append("When you have everyone, type: giveaway winners and I will write the winner post. Or I write it tonight.")
    return "\n".join(out)
