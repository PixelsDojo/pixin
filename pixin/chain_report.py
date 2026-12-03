#!/usr/bin/env python3
"""Prints, in words, which models Pixin answers with and WHY every other provider is not in the chain. No network, no calls.

  /opt/hermes/.venv/bin/python /opt/pixin/chain_report.py

Printed at every boot, after every real probe, and by PIXIN_RUN_ONCE=chain. Every line starts with "[pixin-chain]".
Reads PIXIN_DATA_DIR/models.json (written by probe_models.py) and the providers list; never prints a key.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import chain_roles  # noqa: E402
import probe_models as pm  # noqa: E402

P = "[pixin-chain] "


def describe_model(r):
    """One model's result in words: why it is usable, or why it was not."""
    name = r.get("model", "?")
    bits = []
    if r.get("error") == "not-served":
        return "%s: not served for this key (%s)" % (name, r.get("detail") or "the provider refused it")
    if r.get("error") and not r.get("easyOk") and r.get("error") != "wrong-answer":
        return "%s: no answer (%s%s)" % (name, r["error"], ": " + r["detail"] if r.get("detail") else "")
    if not r.get("easyOk"):
        return "%s: answered the easy canary wrongly" % name
    bits.append("easy ok")
    if r.get("hardTested"):
        bits.append("hard %s/6" % r.get("hardScore", "?"))
    elif r.get("error") not in (None, "wrong-answer"):
        bits.append("hard test: %s" % r["error"])
    if r.get("toolInvented"):
        bits.append("INVENTS TOOL NAMES%s (ranked last)" % (" (" + r["detail"] + ")" if r.get("detail") else ""))
    elif r.get("toolTested") and not r.get("toolOk"):
        bits.append("tool call: did not call the right tool")
    elif r.get("toolOk"):
        bits.append("tools ok")
    elif r.get("kind") == "gemini":
        bits.append("tools: taken as ok (the agent's own path)")
    else:
        bits.append("tools: not tested yet")
    if r.get("source") == "site":
        bits.append("canaries from the website's probe")
    tier = pm.tier_of(r)
    bits.append("-> " + (pm.TIER_NAMES[tier] if tier is not None else "not usable"))
    return "%s: %s" % (name, ", ".join(bits))


def lines(models, providers, now=None, ledger=None, budgets=None):
    now = now or time.time()
    if isinstance(models, dict):
        models, _changed = pm.without_gemini(models)
    out = [P + "===== which models Pixin answers with, and why the others are out ====="]
    sel = (models or {}).get("selection") if isinstance(models, dict) else None
    by_name = {st["name"]: st for st in (models or {}).get("providers", [])} if isinstance(models, dict) else {}
    if not models:
        out.append(P + "no models.json yet: the model probe has not finished (first boot probes within 2 minutes)")
    chain = ([sel["primary"]] + list(sel.get("fallbacks") or [])) if sel else []
    for i, c in enumerate(chain):
        out.append(P + "%s %s/%s (%s)" % ("PRIMARY " if i == 0 else "fallback %d" % i, c["provider"], c["model"], c["tier"]))
    if not chain:
        out.append(P + "NO MODEL: nothing usable yet (see the reasons below)")
    in_chain = {c["provider"] for c in chain}
    out.append(P + "providers in the chain: %d of %d (the goal on a normal day is at least 3)%s" % (
        len(in_chain), sum(1 for p in providers if pm.key_info(p)["state"] != "missing"),
        "" if len(in_chain) >= 3 else "  <-- BELOW THE GOAL: see why each provider is out below; PIXIN_RUN_ONCE=probe tries the missing ones now"))
    probed = (models or {}).get("probed_at") if isinstance(models, dict) else None
    if probed:
        out.append(P + "last full probe: %s (the probe re-tests every 6 hours, when the keys change, or when a retry time is reached)" % pm.utc(probed))
    for p in providers:
        if not pm.provider_used(p):
            out.append(P + "OUT %s: not used (the key stays set and is never called)" % p["name"])
            continue
        st = by_name.get(p["name"])
        calls = ""
        if ledger is not None:
            calls = " | probe calls today %d/%d" % (ledger.get(p["name"], 0), (budgets or {}).get(p["name"], pm.DAILY_CALLS_DEFAULT))
        if p["name"] in in_chain:
            out.append(P + "IN  %s%s" % (p["name"], calls))
            continue
        if st is None:
            ki = pm.key_info(p)
            if ki["state"] == "missing":
                out.append(P + "OUT %s: no key set (%s)" % (p["name"], ki["msg"]))
            else:
                out.append(P + "OUT %s: has a key but has not been probed yet" % p["name"])
            continue
        reason = pm.exclusion_reason(st)
        retry = ""
        if st.get("retryAt") and st["retryAt"] > now:
            retry = " | next automatic try not before %s (PIXIN_RUN_ONCE=probe tries now)" % pm.utc(st["retryAt"])
        elif st.get("keyState") == "ok":
            retry = " | next automatic try: the next 6-hourly pass (PIXIN_RUN_ONCE=probe tries now)"
        out.append(P + "OUT %s: %s%s%s" % (p["name"], reason, retry, calls))
        results = [r for r in st.get("results", [])]
        for r in results[:4]:
            out.append(P + "      " + describe_model(r))
        if len(results) > 4:
            out.append(P + "      ... and %d more tested models" % (len(results) - 4))
    out += role_lines(sel, by_name, now)
    out.append(P + xflux_line())
    for st in by_name.values():                          # models of providers that ARE in the chain but were not chosen
        if st["name"] in in_chain:
            bad = [r for r in st.get("results", []) if r.get("tier") is None or r.get("tier") == 3]
            chosen = {(c["provider"], c["model"]) for c in chain}
            for r in bad[:3]:
                tag = "in the chain only as a last resort" if (st["name"], r.get("model")) in chosen else "not in the chain"
                out.append(P + "      (%s, %s) %s" % (st["name"], tag, describe_model(r)))
    return out


def role_lines(sel, by_name, now):
    """The chains by job (chat / writer / checker / reader), the real-size test results, and the models that did not answer in the chat and are moved to the end for a while."""
    out = []
    roles = (sel or {}).get("roles") or {}
    for role, label in (("chat", "CHAT (what you talk to; the Llama family is left out)"), ("writer", "WRITER (night posts)"), ("checker", "CHECKER (second reader: strong models, never the writer's provider)"),
                        ("reader", "AMA READER (transcript parts, alternating between the %d providers with the biggest free allowance)" % int(roles.get("reader_spread") or 2))):
        lst = roles.get(role) or []
        if lst:
            out.append(P + "%s: %s" % (label, " > ".join("%s/%s" % (e["provider"], e["model"]) for e in lst[:6])))
    tested = []
    for st in by_name.values():
        for r in st.get("results", []):
            if r.get("realTested") and st.get("name") != "gemini":
                tested.append("%s/%s %s %.1f s%s" % (st["name"], r["model"], "answered" if r.get("realOk") else "FAILED", (r.get("realMs") or 0) / 1000.0,
                                                    (" (%s)" % r["realError"]) if r.get("realError") else ""))
    if tested:
        out.append(P + "real-size request (about 5,900 tokens with the ten tools, the chat's own limit of %d s): %s" % (chain_roles.chat_stale_seconds(), "; ".join(tested[:10])))
    else:
        out.append(P + "real-size request: not tested yet (the probe runs it for the best models of each provider, a few a day)")
    marks = chain_roles.read_marks(now)
    if marks:
        out.append(P + "moved to the END of the chat chain because they did not answer in the chat: " + ", ".join("%s (until %s)" % (k.replace("|", "/"), pm.utc(v)) for k, v in sorted(marks.items())))
    return out


def xflux_line():
    """How much of the day's xflux allowance is used (read-only; the tracker is where the hard cap is counted)."""
    try:
        import sqlite3
        from night import calendar, store, xflux
        path = store.DB_PATH
        day = calendar.day_str(calendar.now_sast())
        n = 0
        if os.path.exists(path):
            con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
            row = con.execute("SELECT n FROM counters WHERE day = ? AND name = ?", (day, xflux.CAP_NAME)).fetchone()
            con.close()
            n = row[0] if row else 0
        return "xflux (X research, read-only): %d of %d calls used today (hard cap per day, SAST)" % (n, xflux.DAILY_CAP)
    except Exception as err:
        return "xflux counter not readable yet (%s)" % type(err).__name__


def read_ledger():
    """Today's probe call counts, read-only (no lock, nothing written: this may run as root at boot)."""
    try:
        with open(pm.ledger_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return dict(data.get("calls") or {}) if data.get("day") == pm.today_utc() else {}


def main(argv=()):
    providers = pm.load_providers()
    models = pm.read_previous()
    ledger, budgets = read_ledger(), {p["name"]: pm.daily_budget(p) for p in providers}
    for line in lines(models, providers, ledger=ledger, budgets=budgets):
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as err:  # never stop the container from starting
        print(P + "chain report failed: %s" % type(err).__name__, flush=True)
        sys.exit(0)
