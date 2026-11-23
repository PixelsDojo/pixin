#!/usr/bin/env python3
"""A tiny OpenAI-compatible model server for tests and the local gate check. No keys, no internet.

Each server has its OWN configuration (so several can run in one process or one gate run):
  key         required bearer key ("" = none)
  models      list of model ids it offers
  log         path of a JSONL file; every chat request appends one line (shared files are fine)
  name        a label written into each log line
  delay       seconds to wait before every chat answer (a slow provider)
  rate_limit  model ids that always answer HTTP 429 (a free tier with no quota for a new model)
  rate_limit_detail  the message sent with that 429 (default: a "no quota for this model" message)
  model_errors  {model id: (http status, JSON body)}  that model always answers this (a refusal, a 404...)
  list_error    (http status, JSON body or text)  the model list itself fails (a rejected key...)
  block_ua      refuse (403 "error code: 1010", like Cloudflare) any client whose User-Agent starts with this
  empty       model ids that answer with empty content (a reasoning model that ran out of tokens)
  hang_flag   path: while this file exists, a chat request WITH tools waits 25 s before it is answered (a model that hangs)
  fail_flag   path: while this file exists, every chat request answers a Groq-style tokens-per-minute 429 (with Retry-After)
  invent      model ids that, asked to look at the owner's drafts with tools offered, call a tool that was not offered
              ("list_no_drafts", HTTP 200)
  invent400   model ids for which the same request is refused the way Groq does it: HTTP 400 "tool call validation failed ..."
  bad_tool_flag  path: while this file exists, every chat request that offers tools answers Groq's HTTP 400 "tool call validation
              failed: attempted to call tool 'list_no_drafts' which was not in request.tools" (a model that invents tool names)
  tpm_after   (a Groq-like per-minute window) answer that same 429 once more than this many estimated input tokens were
              sent within the last 60 seconds (voice-check pacing tests)
  openrouter  list models the way OpenRouter does (":free" ids with zero price, plus paid ids)

Scripted scenarios (the gate's wiki checks): a user message containing GATE-CLAYUM / GATE-DRAFT / GATE-PUBLISH / GATE-LIST makes the
model call the matching wiki tool (whatever prefix the agent gives the tool name), then answer in one short line built from
the tool's result. A real model's brevity cannot be proven by a fake one: these prove the plumbing, the tool results and
the refusals; scripts/voice_check is the on-demand check with the real model.

It answers the probe's canary prompts correctly, calls save_note when asked to, and otherwise replies
"Hello from the fake model". Every chat request's tool names, model and a few facts about its system
prompt are logged, so a test can prove exactly what Pixin sent to the model.
"""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def night_reply(prompt):
    """The night engine's tasks (TASK: WRITE / CHECK / EDIT / VOICE_GUIDE / ARTICLE). FORCE-BAD in the facts makes the FIRST draft break the rules (so the rewrite can be
    tested), PRICEWILLPUMP makes the checker object, UNREADABLE makes the checker answer in prose."""
    if "TASK: ARTICLE_EDIT" in prompt:
        if "ARTBAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
            return "TITLE: x\nSUMMARY: short\nCATEGORY: Farming\nTLDR: x\n## One\nText."
        if "ARTINVENT" in prompt:
            return ("TITLE: Farming guide\nSUMMARY: How the owner farms in Pixels: slots, boots and the best crops for steady progress every day.\nCATEGORY: Farming\nDIFFICULTY: Intermediate\n"
                    "KEYWORDS: farming, pixels, crops\nTLDR: You get 99 slots.\n## Slots\nYou get 99 slots.\n## Boots\nBoots help.\n## FAQ\n### A?\nYes.\n### B?\nYes.\n### C?\nYes.")
        if "PICTURES:" in prompt:                                                   # the owner sent pictures: place picture 1 (and not the others: the code places the rest)
            return ("TITLE: Pixels farming guide: slots and boots\nSUMMARY: How the owner farms in Pixels: slots, boots and the best crops for steady progress every single day.\n"
                    "CATEGORY: Farming\nDIFFICULTY: Intermediate\nKEYWORDS: farming, pixels, crops, boots\nTLDR: A farm has 12 slots and speed boots cost 450 coins.\n"
                    "## How many slots a farm has\nA farm has 12 slots.\n[[IMG 1: The farm with all 12 slots planted]]\n- Plant every slot\n## Speed boots\nSpeed boots cost 450 coins.\n"
                    "## FAQ\n### How many slots does a farm have?\nA farm has 12 slots.\n### How much are speed boots?\nThey cost 450 coins.\n### Should I plant every slot?\nYes, plant every slot.")
        return ("TITLE: Pixels farming guide: slots and boots\nSUMMARY: How the owner farms in Pixels: slots, boots and the best crops for steady progress every single day.\n"
                "CATEGORY: Farming\nDIFFICULTY: Intermediate\nKEYWORDS: farming, pixels, crops, boots\nTLDR: A farm has 12 slots and speed boots cost 450 coins.\n"
                "## How many slots a farm has\nA farm has 12 slots. See [farming basics](/pages/farming-basics).\n- Plant every slot\n## Speed boots\nSpeed boots cost 450 coins.\n"
                "## FAQ\n### How many slots does a farm have?\nA farm has 12 slots.\n### How much are speed boots?\nThey cost 450 coins.\n### Should I plant every slot?\nYes, plant every slot.")
    if "TASK: AMA_NOTES" in prompt:
        mark = "".join("\n- %s was said 12 times | CONFIRMED" % m for m in ("AMATHREADBAD", "AMAARTBAD") if m in prompt)
        return mark + ("- The team confirmed the Neon Zone update is live with 12 new quests | CONFIRMED\n- Q: Will land rental change? A: Not decided yet, maybe next year | UNCONFIRMED\n"
                "- Speed boots now cost 450 coins in the shop | CONFIRMED\n- The Farming Festival starts on 20 Nov | CONFIRMED\n- Heidi said a new pet is coming but there is no date | CONFIRMED\n"
                "- The team announced 99 secret changes | CONFIRMED")
    if "TASK: AMA_CONDENSE" in prompt:
        return "- The Neon Zone update is live with 12 new quests\n- Speed boots cost 450 coins\n- The Farming Festival starts on 20 Nov"
    if "TASK: AMA_ARTICLE" in prompt:
        if "AMAARTBAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
            return "TITLE: Some title\nSUMMARY: short\nTLDR: x\n## One\nText."
        return ("TITLE: Pixels AMA recap with the team\nSUMMARY: What the Pixels team confirmed in the AMA: the Neon Zone update, boot prices and the Farming Festival.\n"
                "TLDR: The Neon Zone update is live with 12 new quests and the Farming Festival starts on 20 Nov.\n## What was announced\nThe Neon Zone update is live with 12 new quests.\n"
                "- Speed boots cost 450 coins\n## Events\nThe Farming Festival starts on 20 Nov. See [farming basics](/pages/farming-basics).\n## Shop changes\nSpeed boots cost 450 coins.\n"
                "## FAQ\n### What is new in the Neon Zone?\nThe update is live with 12 new quests.\n### When does the Farming Festival start?\nIt starts on 20 Nov.\n"
                "### How much are speed boots?\nThey cost 450 coins.")
    if "TASK: WRITE" in prompt:
        if "SLOT: article_thread" in prompt:
            if "THREADBAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
                return "New on the Dojo wiki: a farm has 12 slots.\n---\nRead it: https://www.pixelsdojo.xyz/pages/draft-1"
            if "THREADALWAYSBAD" in prompt:
                return "New on the Dojo wiki: 77 slots.\n---\nTwo."
            return ("New on the Dojo wiki: how farming works in Pixels 🐰 A farm has 12 slots.\n---\nSpeed boots cost 450 coins in the shop.\n---\nPlant every slot of the farm and water the crops.\n---\n"
                    "The guide also answers the questions farmers ask most.\n---\nRead the full guide: https://www.pixelsdojo.xyz/pages/draft-1")
        if "SLOT: article_fb" in prompt:
            if "FBALWAYSBAD" in prompt:
                return "Short post #Pixels"
            if "FBBAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
                return "Too short. #Pixels"
            return ("Big news for Pixels farmers! 🌱 We just added a new guide to the Pixels Dojo wiki about how farming works.\n\nA farm has 12 slots, and the guide shows why it pays to plant every "
                    "single slot and water the crops every day. It also covers the speed boots, which cost 450 coins in the shop, and answers the questions farmers ask us the most.\n\n"
                    "Whether you are just getting your farm going or you want to tidy up your layout, it is worth a read. Let us know what you would add!\n\n"
                    "#Pixels #PixelsDojo #Farming #PixelsGuide https://www.pixelsdojo.xyz/pages/draft-1")
        if "SLOT: ama_thread" in prompt:
            if "AMATHREADBAD" in prompt:
                return "AMA recap: 77 things changed.\n---\nTwo.\n---\nThree."
            return ("AMA recap with the team 🐰 The Neon Zone update is live with 12 new quests.\n---\nSpeed boots now cost 450 coins in the shop.\n---\n"
                    "The Farming Festival starts on 20 Nov.\n---\nAll the AMAs: https://www.pixelsdojo.xyz/amas")
        if "TOOBASIC-ONLY" in prompt:
            return "TOO BASIC"
        if "SLOT: community_thread" in prompt or "SLOT: community_fb" in prompt:
            titles = re.findall(r'(?:request|new): "(.*?)" \| (\d+) votes', prompt)
            mt = re.search(r"Open requests on the hub: (\d+)", prompt)
            total = mt.group(1) if mt else "0"
            if "SLOT: community_fb" in prompt:
                body = "".join("%s has %s votes on the hub. " % (t, v) for t, v in titles)
                return ("Friendly check-in from Pixels Dojo 🐰 The community hub has %s open requests right now, and these are player suggestions, not plans from the team.\n\n%s"
                        "Players are sharing what they would like to see, and voting on the ideas they like most. It is a nice way to see what the community cares about.\n\n"
                        "You can see the full list on our page and the hub has the live numbers.\n\n#Pixels #PixelsDojo #Community https://www.pixelsdojo.xyz/community-requests" % (total, body))
            tags1 = "" if "COMMNOTAG" in prompt else " #Pixels"
            tweets = ["What the Pixels community asks for most 🐰 %s open requests on the hub: player suggestions, not team plans.%s" % (total, tags1)]
            for t, v in titles[:3]:
                tweets.append('"%s": %s votes.%s' % (t, v, " #Community" if (len(tweets) == 2 and "COMMNOTAG" not in prompt) else ""))
            tweets.append("The full list: https://www.pixelsdojo.xyz/community-requests")
            return "\n---\n".join(tweets)
        if "SLOT: giveaway_post" in prompt:
            if "GIVEAWAYBAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
                return "Don't miss out! PIXEL will pump, buy now"
            return ("Monthly giveaway time 🐰 Win a Pixels Land NFT! Runner-up prizes: 500 coins each for two players. To enter: like this post, tag a friend in a reply and follow @pixelsdojo. "
                    "The winner and runner-ups are picked at random.")
        if "SLOT: giveaway_winner" in prompt:
            return "The monthly giveaway has been drawn 🐰 Congratulations to our winner and the runner-ups, and thank you to everyone who entered!"
        m = re.search(r"SLOT: (\w+)", prompt)
        if "FORCE-BAD" in prompt and "FIX THESE PROBLEMS" not in prompt:
            return "Don't miss out! PIXEL will pump, buy now https://x.com/a"
        return "gm @pixels_online %s tip: water crops daily 🐰 https://www.pixelsdojo.xyz/pages/farming-basics" % (m.group(1).replace("_", " ") if m else "post")
    if "TASK: CHECK" in prompt:
        if "PRICEWILLPUMP" in prompt:
            return '{"ok": false, "problems": ["states a price prediction"]}'
        if "UNREADABLE" in prompt:
            return "I think it is fine."
        if "BASICTEST" in prompt:
            return '{"ok": false, "basic": true, "problems": ["beginner basics every player knows"]}'
        return '{"ok": true, "problems": []}'
    if "TASK: EDIT" in prompt:
        return "gm @pixels_online short edit 🐰 https://www.pixelsdojo.xyz/pages/farming-basics"
    if "TASK: VOICE_GUIDE" in prompt:
        return "Voice guide: friendly and short. Open with gm. One or two emojis. Link in the last tweet only."
    if "TASK: ARTICLE" in prompt:
        return ("TITLE: Honey in Pixels\nSUMMARY: How honey works in Pixels and where players can find it every single day.\nTLDR: Honey comes from bees.\n"
                "## Where to find honey\nBees make honey. Players collect it every day and use it in recipes.\n## Uses\n- recipes\n- trading")
    return None


def reply_for(prompt):
    night = night_reply(prompt)
    if night:
        return night
    low = prompt.lower()
    if "zorblax pot" in low:
        return "Zorblax Pot is crafted at the Fizzwick Table. It needs 3 Quibble Stones and 2 Mazz Nuts and level 7."
    if "wibble axe" in low:
        return "Buy the Wibble Axe first because it costs 120 coins and needs level 5. The Grommet Axe is too far off."
    return "Hello from the fake model."


GATE_DRAFT = {"title": "Quokkamatrix gate guide", "summary": "A gate test draft about Quokkamatrix, written by a fake model to prove drafts stay private.",
              "category": "Farming", "difficulty": "Beginner", "keywords": ["Quokkamatrix", "gate test"],
              "blocks": [{"type": "tldr", "text": "Quokkamatrix is a gate test word."}, {"type": "h2", "text": "What it is"},
                         {"type": "p", "text": "Quokkamatrix exists only inside the gate check and proves that a draft written by Pixin cannot be seen by the public. "
                                               "This paragraph is long enough to pass the site's minimum length for a draft body."}],
              "idempotency_key": "gate-draft-1"}
SCENARIOS = {
    "GATE-CLAYUM": [("game_lookup", {"question": "where do I get Clayum"})],
    "GATE-DRAFT": [("wiki_create_draft", GATE_DRAFT)],
    "GATE-PUBLISH": [("wiki_create_draft", dict(GATE_DRAFT, status="published", title="Quokkamatrix publish attempt", idempotency_key="gate-publish-1"))],
    "GATE-LIST": [("list_my_drafts", {})],
    "GATE-NOW": [("pixin_status", {"section": "now"})],
    "GATE-STATUS": [("pixin_status", {"section": "doctor"})],
    "GATE-MANUAL": [("pixin_status", {"section": "manual"})],
    "GATE-FIX": [("pixin_status", {"section": "fix"})],
}


def unwrap_tool_result(text):
    """The agent hands tool output to the model inside an <untrusted_tool_result> block with a warning line, and may put the
    text in a small JSON object ({"result": ...} or {"error": ...}). A real model reads through that; so does this."""
    if text.startswith("<untrusted_tool_result") and "\n\n" in text:
        text = text.split("\n\n", 1)[1]
        text = text.rsplit("</untrusted_tool_result>", 1)[0].strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            for k in ("result", "error", "text"):
                if isinstance(obj.get(k), str):
                    return obj[k]
    except ValueError:
        pass
    return text


def scenario_for(last_user, msgs, tools):
    """(tool_call message, None) to make the next scripted call, (None, text) for the final short answer, (None, None) when no scenario."""
    for key, steps in SCENARIOS.items():
        if key not in last_user:
            continue
        idx = max(i for i, m in enumerate(msgs) if m.get("role") == "user")
        results = [m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content")) for m in msgs[idx + 1:] if m.get("role") == "tool"]
        if len(results) < len(steps):
            short, args = steps[len(results)]
            name = next((t for t in tools if t and t.endswith(short)), None)
            if not name:
                return None, "Tool %s is not available to me." % short
            return {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_%s_%d" % (key, len(results)), "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}, None
        line = " ".join(unwrap_tool_result(results[-1] or "").split())
        return None, ("Gate answer: " + line)[:240]
    return None, None


def make_handler(cfg):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj, headers=None):
            self._extra = headers or {}
            if isinstance(obj, str):                      # a plain-text page (Cloudflare's "error code: 1010")
                raw, ctype = obj.encode(), "text/plain; charset=UTF-8"
            else:
                raw, ctype = json.dumps(obj).encode(), "application/json"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            for k, v in self._extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _blocked(self):
            """A Cloudflare-style refusal of clients with Python's default User-Agent (cfg block_ua)."""
            return cfg["block_ua"] and self.headers.get("User-Agent", "").startswith(cfg["block_ua"])

        def _authed(self):
            return not cfg["key"] or self.headers.get("Authorization") == "Bearer " + cfg["key"]

        def do_GET(self):
            if self._blocked():
                return self._json(403, "error code: 1010")
            if not self._authed():
                return self._json(401, {"error": {"message": "bad key"}})
            if self.path.split("?")[0].rstrip("/").endswith("/models"):
                if cfg["list_error"]:
                    return self._json(cfg["list_error"][0], cfg["list_error"][1])
                data = []
                for i, m in enumerate(cfg["models"]):
                    item = {"id": m, "created": 1760000000 + i}
                    if cfg["openrouter"]:
                        paid = not m.endswith(":free")
                        item["pricing"] = {"prompt": "0.000002" if paid else "0", "completion": "0.000006" if paid else "0"}
                        item["architecture"] = {"input_modalities": ["text"], "output_modalities": ["text"]}
                        item["context_length"] = 131072
                    data.append(item)
                return self._json(200, {"data": data})
            self._json(404, {"error": {"message": "not found"}})

        def do_POST(self):
            if self._blocked():
                return self._json(403, "error code: 1010")
            if not self._authed():
                return self._json(401, {"error": {"message": "bad key"}})
            n = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(n) or b"{}"
            body = json.loads(raw_body)
            if not self.path.endswith("/chat/completions"):
                return self._json(404, {"error": {"message": "not found"}})
            model = body.get("model")
            msgs = body.get("messages") or []
            last = ""
            for m in reversed(msgs):
                if m.get("role") == "user":
                    c = m.get("content")
                    last = c if isinstance(c, str) else json.dumps(c)
                    break
            tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
            tool_texts = [m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content")) for m in msgs if m.get("role") == "tool"]
            system = " ".join(m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                              for m in msgs if m.get("role") == "system")
            bad_tool = bool(cfg["bad_tool_flag"] and os.path.exists(cfg["bad_tool_flag"]) and body.get("tools"))
            drafts_q = any(t and t.endswith("list_my_drafts") for t in tools) and "pages have i written" in last.lower()
            if drafts_q and model in cfg["invent400"]:
                bad_tool = True
            if cfg["hang_flag"] and os.path.exists(cfg["hang_flag"]) and body.get("tools"):
                time.sleep(25)                                                  # a model that accepts the request and never answers in time (only a real chat request with tools)
            tpm_blocked = False
            if cfg["fail_flag"] and os.path.exists(cfg["fail_flag"]):
                tpm_blocked = True
            elif cfg["tpm_after"]:
                now = time.time()
                with cfg["lock"]:
                    cfg["window"] = [(t, c) for t, c in cfg["window"] if now - t < 60]
                    if sum(c for _, c in cfg["window"]) + len(raw_body) // 4 > cfg["tpm_after"]:
                        tpm_blocked = True
                    else:
                        cfg["window"].append((now, len(raw_body) // 4))
            if cfg["log"]:
                with open(cfg["log"], "a") as fh:
                    fh.write(json.dumps({
                        "ts": round(time.time(), 2), "ua": self.headers.get("User-Agent", "")[:40],
                        "server": cfg["name"], "model": model, "tools": tools, "last_user": last[:200],
                        "date_line": (re.search(r"Current date and time: ([A-Za-z]+ \d+ [A-Za-z]+ \d{4})", last) or [None, ""])[1],
                        "soul_marker": "gate-soul-marker" in system.lower(),
                        "soul_in_system": "never expose a secret" in system.lower(),
                        "system_chars": len(system), "body_chars": len(raw_body), "tools_chars": len(json.dumps(body.get("tools") or [])),
                        "status": 429 if tpm_blocked else (400 if bad_tool else 200), "tool_result_chars": [len(t) for t in tool_texts],
                        "last_tool_text": (tool_texts[-1][:2000] if tool_texts else ""),
                        "skills_in_system": "available_skills" in system.lower() or "skill_view" in system.lower(),
                    }) + "\n")
            if cfg["system_dump"] and tools:
                with open(cfg["system_dump"], "w") as fh:
                    fh.write(system)
                with open(cfg["system_dump"] + ".tools.json", "w") as fh:
                    json.dump(body.get("tools") or [], fh)
            if cfg["delay"]:
                time.sleep(cfg["delay"])
            if bad_tool:
                return self._json(400, {"error": {"message": "tool call validation failed: attempted to call tool 'list_no_drafts' which was not in request.tools",
                                                  "type": "invalid_request_error", "code": "tool_use_failed",
                                                  "failed_generation": "<function=list_no_drafts>{}</function>"}})
            if tpm_blocked:
                return self._json(429, {"error": {"message": "Rate limit reached for model %s in organization org_gate on tokens per minute (TPM): Limit 7000, Used 4900, "
                                                    "Requested 2100. Please try again in %ss." % (model, cfg["retry_after"]), "type": "tokens", "code": "rate_limit_exceeded"}},
                                  {"Retry-After": str(cfg["retry_after"])})
            if model in cfg["model_errors"]:
                code, err_body = cfg["model_errors"][model]
                return self._json(code, err_body)
            if model in cfg["rate_limit"]:
                return self._json(429, {"error": {"message": cfg["rate_limit_detail"]}})
            message = {"role": "assistant", "content": reply_for(last)}
            finish = "stop"
            scripted_call, scripted_text = scenario_for(last, msgs, tools)
            if scripted_call:
                message, finish = scripted_call, "tool_calls"
            elif scripted_text:
                message = {"role": "assistant", "content": scripted_text}
            elif model in cfg["empty"]:
                message = {"role": "assistant", "content": ""}
            elif drafts_q:
                real = next(t for t in tools if t and t.endswith("list_my_drafts"))
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_drafts", "type": "function",
                    "function": {"name": "list_no_drafts" if model in cfg["invent"] else real, "arguments": "{}"}}]}
                finish = "tool_calls"
            elif "save_note" in tools and "save_note tool" in last:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "save_note", "arguments": json.dumps({"text": "Quibble Stones are blue"})}}]}
                finish = "tool_calls"
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {"id": "c1", "object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": dict(message), "finish_reason": None}]}
                fin = {"id": "c1", "object": "chat.completion.chunk", "model": model,
                       "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
                usage = {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
                for obj in (chunk, fin, usage):
                    self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            self._json(200, {"id": "c1", "object": "chat.completion", "model": model,
                             "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    return Handler


def serve(port=0, key="", models=("fake-large-70b", "fake-small-8b"), log="", name="fake", delay=0.0,
          rate_limit=(), empty=(), openrouter=False, system_dump="",
          rate_limit_detail="quota exceeded for this model, limit: 0", model_errors=None, list_error=None, block_ua="",
          fail_flag="", tpm_after=0, retry_after=18, bad_tool_flag="", invent=(), invent400=(), hang_flag=""):
    cfg = {"key": key, "models": list(models), "log": log, "name": name, "delay": float(delay),
           "rate_limit": set(rate_limit), "empty": set(empty), "openrouter": bool(openrouter),
           "system_dump": system_dump, "rate_limit_detail": rate_limit_detail,
           "model_errors": dict(model_errors or {}), "list_error": list_error, "block_ua": block_ua,
           "fail_flag": fail_flag, "hang_flag": hang_flag, "bad_tool_flag": bad_tool_flag, "invent": set(invent), "invent400": set(invent400), "tpm_after": int(tpm_after or 0), "retry_after": retry_after, "window": [], "lock": threading.Lock()}
    return ThreadingHTTPServer(("0.0.0.0", port), make_handler(cfg))


def split(v):
    return [x for x in (v or "").split(",") if x]


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    e = os.environ.get
    serve(port, key=e("FAKE_KEY", ""), models=split(e("FAKE_MODELS", "fake-large-70b,fake-small-8b")),
          log=e("FAKE_LOG", ""), name=e("FAKE_NAME", "fake"), delay=float(e("FAKE_DELAY", "0")),
          rate_limit=split(e("FAKE_429_MODELS")), empty=split(e("FAKE_EMPTY_MODELS")),
          openrouter=e("FAKE_OPENROUTER") == "1", system_dump=e("FAKE_SYSTEM_DUMP", ""),
          rate_limit_detail=e("FAKE_429_DETAIL", "quota exceeded for this model, limit: 0"),
          block_ua=e("FAKE_BLOCK_UA", ""), fail_flag=e("FAKE_429_FLAG", ""), hang_flag=e("FAKE_HANG_FLAG", ""), bad_tool_flag=e("FAKE_BADTOOL_FLAG", ""), invent=split(e("FAKE_INVENT_MODELS")), invent400=split(e("FAKE_INVENT400_MODELS")), tpm_after=int(e("FAKE_TPM_AFTER", "0")), retry_after=int(e("FAKE_RETRY_AFTER", "18"))).serve_forever()
