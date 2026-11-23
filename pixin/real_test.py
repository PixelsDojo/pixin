"""The probe's REAL-SIZE test: the small canaries pass a model that then hangs on Pixin's real chat request (about 5,900 tokens: the system prompt plus nine tool definitions).
This sends a request of that size, with the real tools, and gives the model the time the chat gives it (PIXIN_CHAT_STALE_SECONDS). A model that does not answer in time, or fails, is
not a strong chat model: probe_models.tier_of moves it to the last-resort tier. Standard library only; one call per model, counted in its own daily ledger."""
import os
import re
import time

import chain_roles
import probe_models as pm

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM_CHARS = 12000          # measured by the gate: the chat's system prompt is about 2,990 tokens
TOOLS_CHARS = 11600           # and its tool definitions about 2,900 tokens
PREFIX = "mcp__pixin__"
QUESTION = "What pages have I written so far, and are they published? Use the right tool to look."
EXPECTED = "list_my_drafts"
FILLER = ("Context for this session: you answer in short, plain sentences. You keep the owner's rules in mind. When a question is about your own jobs, drafts or health you use your tool "
          "and answer only from what it returns. ")
STUB_NOTE = ("Use this tool only when it is the right one for the request. Arguments must match the schema exactly. Read the result carefully and answer from it. "
             "Never invent a value. If the tool says nothing was found, say so. Keep every answer short. ")


def soul_text():
    for path in (os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), "SOUL.md"), os.path.join(HERE, "SOUL.md")):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            continue
    return ""


def system_text(chars=SYSTEM_CHARS):
    text = soul_text()
    while len(text) < chars:
        text += "\n" + FILLER
    return text[:chars]


def tools(total_chars=TOOLS_CHARS):
    """Pixin's real tools (named as the agent names them) plus the three built-in ones, padded to the real size."""
    import pixin_mcp
    out = [{"type": "function", "function": {"name": PREFIX + d["name"], "description": d["description"], "parameters": d["inputSchema"]}} for d in pixin_mcp.tool_definitions()]
    stubs = [("memory", "Save or recall a durable note."), ("session_search", "Search past conversations."), ("clarify", "Ask the owner one clarifying question.")]
    have = len(str(out))
    per = max(200, (total_chars - have) // len(stubs))
    for name, what in stubs:
        desc = what + " "
        while len(desc) < per - 200:
            desc += STUB_NOTE
        out.append({"type": "function", "function": {"name": name, "description": desc[:per - 200],
                                                       "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "text": {"type": "string"}}, "required": []}}})
    return out


def request_chars():
    return len(system_text()) + len(str(tools()))


def run(p, key, model, timeout=None):
    """One real-size request. -> {"ok": bool, "ms": int, "error": str or None}. ok = it answered in time with a plausible answer (text, or a call of the right tool)."""
    timeout = timeout or chain_roles.chat_stale_seconds()
    t0 = time.time()
    base = p["baseUrl"].rstrip("/")
    try:
        if p["kind"] == "gemini":
            url = base + "/models/" + pm.urllib.request.quote(model, safe="") + ":generateContent"
            body = {"systemInstruction": {"parts": [{"text": system_text()}]}, "contents": [{"parts": [{"text": QUESTION}]}], "generationConfig": {"maxOutputTokens": 1024, "temperature": 0}}
            data = pm.http_json(url, pm.auth_headers(p, key), body, key, timeout=timeout)
            parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []) if isinstance(data, dict) else []
            ok = bool(pm.strip_thinking("".join(x.get("text", "") for x in parts if isinstance(x, dict))))
            return {"ok": ok, "ms": int((time.time() - t0) * 1000), "error": None if ok else "empty"}
        body = {"model": model, "messages": [{"role": "system", "content": system_text()}, {"role": "user", "content": QUESTION}], "tools": tools(), "tool_choice": "auto",
                "temperature": 0, "max_tokens": 512}
        try:
            data = pm.http_json(base + "/chat/completions", pm.auth_headers(p, key), body, key, timeout=timeout)
        except pm.CallError as err:
            if err.cls == "http-4xx" and err.detail and re.search(r"max_completion_tokens|max_tokens", err.detail):
                body.pop("max_tokens")
                body["max_completion_tokens"] = 512
                data = pm.http_json(base + "/chat/completions", pm.auth_headers(p, key), body, key, timeout=timeout)
            else:
                raise
    except pm.CallError as err:
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "error": err.cls, "detail": err.detail, "code": err.code}
    msg = ((data.get("choices") or [{}])[0].get("message") or {}) if isinstance(data, dict) else {}
    names = [((c.get("function") or {}).get("name")) for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
    known = {t["function"]["name"] for t in tools()}
    if any(n and n not in known for n in names):
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "error": "invents-tool-names"}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
    ok = bool(names) or bool(pm.strip_thinking(content) if isinstance(content, str) else "")
    return {"ok": ok, "ms": int((time.time() - t0) * 1000), "error": None if ok else "empty"}
