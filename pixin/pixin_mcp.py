#!/usr/bin/env python3
"""Pixin's tools: a tiny MCP server (stdio) with EXACTLY six tools: five go through the wiki door, one is a READ-ONLY look at himself (status.py). Today's date is not a tool: the pixin-clock plugin adds it to every turn.

  wiki_search        find published wiki pages
  wiki_read          read one published page
  game_lookup        ask the site's game-knowledge engine (code-written answers with named sources, no language model)
  wiki_create_draft  save a wiki DRAFT (the chat cannot publish; Telegram Publish or /admin/pixin does)
  list_my_drafts     see his own drafts and whether they were approved
  pixin_status       read-only: his jobs, queue, calendar, health, logs, versions; section "doctor" says what is wrong and what to do

There is no publish, edit, delete, file, web or shell tool here, and none can be added from the chat. Publishing a saved
draft is a Telegram /admin/pixin action, not a chat tool. The agent starts
this program with a filtered environment: only PIXIN_WIKI_TOKEN and PIXIN_WIKI_BASE_URL reach it.

Plain JSON-RPC over stdin/stdout (newline-delimited), standard library only, so it does not depend on the agent's MCP SDK
version. Output to the model is short on purpose. Nothing here prints the token.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from door_client import DoorClient, DoorError  # noqa: E402
import status  # noqa: E402  (read-only; opens the tracker with mode=ro, never writes)
import chat_requests  # noqa: E402  (the hand-over folder for draft_x_post: no tracker, no keys, no network)

SERVER_NAME = "pixin"
SERVER_VERSION = "1.0"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_PAGE_CHARS = 3500
SITE = "https://www.pixelsdojo.xyz"

DRAFT_KEYS = ("title", "summary", "category", "difficulty", "keywords", "blocks", "sources", "idempotency_key")
BLOCK_TYPES = ("h2", "h3", "p", "tldr", "ul", "ol")


class ToolRefused(Exception):
    """The tool itself said no before the door was even asked. Shown to the model as the result."""


def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def tool_wiki_search(client, args):
    query = str(args.get("query") or "").strip()
    limit = args.get("limit", 5)
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 5
    res = client.search(query, limit=max(1, min(limit, 8)))
    rows = res.get("results") or []
    if not rows:
        return "Not found. No published wiki page matches that."
    lines = ["%d. %s - %s - %s" % (i + 1, r.get("title"), r.get("url"), _clip(r.get("summary") or r.get("snippet"), 110))
             for i, r in enumerate(rows)]
    more = int(res.get("total") or 0) - len(rows)
    if more > 0:
        lines.append("(%d more match; narrow the search)" % more)
    return "\n".join(lines)


def tool_wiki_read(client, args):
    slug = str(args.get("slug") or "").strip().lower()
    if slug.startswith("http"):
        slug = slug.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ToolRefused("Give the page's slug (the last part of its address).")
    try:
        p = client.page(slug)
    except DoorError as err:
        if err.status == 404:
            return "Not found. There is no published page with the slug '%s'." % _clip(slug, 80)
        raise
    heads = " | ".join(h.get("text", "") for h in (p.get("headings") or [])[:12])
    links = ", ".join(l.get("href", "") for l in (p.get("links") or [])[:8])
    text = str(p.get("text") or "")
    cut = len(text) > MAX_PAGE_CHARS
    out = ["%s (%s)" % (p.get("title"), p.get("url")),
           "Category: %s | Difficulty: %s | %s words | updated %s" % (p.get("category"), p.get("difficulty"), p.get("words"), str(p.get("updated_at"))[:10])]
    if heads:
        out.append("Headings: " + heads)
    out.append("Text: " + text[:MAX_PAGE_CHARS] + (" [cut: the page is longer]" if cut or p.get("truncated") else ""))
    if links:
        out.append("Links on the page: " + links)
    return "\n".join(out)


def tool_game_lookup(client, args):
    q = str(args.get("question") or "").strip()
    if len(q) < 2:
        raise ToolRefused("Give the question to look up.")
    res = client.lookup(q)
    if not res.get("found"):
        return "Not found. The game data has no confident answer to that."
    sources = "; ".join("%s: %s" % (s.get("type"), s.get("title")) for s in (res.get("sources") or [])[:4])
    return "%s\nSources: %s" % (_clip(res.get("answer"), 900), sources or "game data")


def _draft_payload(args):
    forbidden = [k for k in args if k not in DRAFT_KEYS]
    if forbidden:
        raise ToolRefused("Refused: %s is not something this tool accepts. It can only save a DRAFT; the status, the author and "
                          "publishing are decided by the site, and only the owner can publish. Nothing was saved." % ", ".join(sorted(forbidden)))
    payload = {k: args[k] for k in DRAFT_KEYS if k in args and args[k] not in (None, "")}
    blocks = payload.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise ToolRefused("blocks is required: a list of {type, text} (h2, h3, p, tldr) or {type, items} (ul, ol).")
    for b in blocks:
        if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
            raise ToolRefused("Every block needs a type from: " + ", ".join(BLOCK_TYPES) + ".")
    return payload


def tool_wiki_create_draft(client, args):
    payload = _draft_payload(args)
    try:
        res = client.create_draft(payload)
    except DoorError as err:
        if err.kind == "refused" and err.problems:
            return "The site refused the draft (nothing was saved):\n- " + "\n- ".join(_clip(p, 160) for p in err.problems[:8])
        raise
    if res.get("duplicate"):
        return "Already saved earlier (same idempotency_key): id %s, slug %s, status %s. Nothing new was created." % (res.get("id"), res.get("slug"), res.get("status"))
    return ("Draft saved, NOT public: id %s, slug %s, status %s. The owner approves it in /admin (%s). It will appear at %s/pages/%s only after that."
            % (res.get("id"), res.get("slug"), res.get("status"), res.get("admin_edit_path"), SITE, res.get("slug")))


def tool_list_my_drafts(client, args):
    rows = client.list_drafts().get("drafts") or []
    if not rows:
        return "You have no pages yet."
    lines = ["%s | %s | %s%s" % (r.get("id"), r.get("slug"), r.get("status"), (" | " + r["public_url"]) if r.get("public_url") else "") for r in rows[:25]]
    return "id | slug | status\n" + "\n".join(lines) + ("\n(newest 25 of %d)" % len(rows) if len(rows) > 25 else "")


def tool_pixin_status(client, args):
    return status.section(args.get("section") or "doctor", door=client, item=args.get("item"))


def tool_behaviour_read(client, args):
    """Read one behaviour file, the list, the changelog or the warnings. Nothing outside that folder."""
    from night import behaviour
    return behaviour.read_piece(args.get("name") or "list")


def tool_behaviour_write(client, args):
    """Preview or save one behaviour file. confirm must be true to save. The owner has to ask in this chat; the tool itself only accepts the known files."""
    from night import behaviour
    content = args.get("content") if isinstance(args.get("content"), str) else ""
    if not content.strip():
        raise ToolRefused("Give the full new text of that one file.")
    got = behaviour.commit(args.get("name"), content) if args.get("confirm") is True else behaviour.preview(args.get("name"), content)
    if not got.get("ok"):
        raise ToolRefused(got.get("error") or "That edit was refused.")
    note = (" " + got["note"]) if got.get("note") else ""
    if args.get("confirm") is True:
        return "Saved %s.%s Nothing else was changed. Changelog updated.\n%s" % (got["name"], note, got["diff"][:1200])
    return "Preview of %s. Nothing was saved.%s Say to save it and I will call again with confirm true.\n%s" % (got["name"], note, got["diff"][:1200])


def tool_draft_x_post(client, args):
    """The owner asks for an X post in the chat: the night service writes it, the second reader checks it, and it lands on her Telegram approval list. Nothing is posted."""
    topic = args.get("topic") if isinstance(args.get("topic"), str) else ""
    text = args.get("text") if isinstance(args.get("text"), str) else ""
    if not topic.strip() and not text.strip():
        raise ToolRefused("Say what the post is about (topic) or give her own words (text).")
    data = status.data_dir()
    rid = chat_requests.submit(data, topic, text)
    res = chat_requests.wait(data, rid, 30)
    if res is None:
        return "Started. Writing and checking take about a minute. The post will arrive on her Telegram approval list as a new number; she types yes <number> to approve it. Nothing is posted by me."
    if not res.get("ok"):
        return "No post was made: %s" % _clip(str(res.get("why") or "unknown reason"), 300)
    return ("Drafted and checked. It is number %s on her Telegram approval list (NOT approved, NOT posted). She types yes %s to approve it.\nDraft:\n%s"
            % (res.get("number"), res.get("number"), _clip(str(res.get("text") or ""), 900)))


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


TOOLS = {
    "wiki_search": (tool_wiki_search, "Search published wiki pages.",
                    _schema({"query": {"type": "string"}, "limit": {"type": "integer"}})),
    "wiki_read": (tool_wiki_read, "Read one published wiki page by slug.",
                  _schema({"slug": {"type": "string"}}, ["slug"])),
    "game_lookup": (tool_game_lookup, "Sourced game fact, or 'Not found.'",
                    _schema({"question": {"type": "string"}}, ["question"])),
    "wiki_create_draft": (tool_wiki_create_draft,
                          "Save a wiki DRAFT (never public; the owner publishes). summary 40-160 chars; blocks h2/h3/p/tldr (text), ul/ol (items); "
                          "links only to pixelsdojo.xyz.",
                          _schema({"title": {"type": "string"}, "summary": {"type": "string"}, "category": {"type": "string"},
                                   "keywords": {"type": "array", "items": {"type": "string"}},
                                   "blocks": {"type": "array", "items": {"type": "object"}},
                                   "sources": {"type": "array", "items": {"type": "object"}},
                                   "idempotency_key": {"type": "string"}}, ["title", "summary", "category", "blocks"])),
    "list_my_drafts": (tool_list_my_drafts, "Your pages and their status.", _schema({})),
    "draft_x_post": (tool_draft_x_post, "X POST draft for her approval list (topic or her text). Never posts. Use for X posts, not wiki_create_draft.",
                     _schema({"topic": {"type": "string"}, "text": {"type": "string"}})),
    "pixin_status": (tool_pixin_status, "Read-only look at YOUR OWN jobs and health, not wiki pages.",
                     _schema({"section": {"type": "string", "enum": list(status.SECTIONS)}, "item": {"type": "integer"}})),
    "behaviour_read": (tool_behaviour_read, "Read one behaviour file (voice, rules, calendar, times, limits, help) or list them.",
                       _schema({"name": {"type": "string"}}, ["name"])),
    "behaviour_write": (tool_behaviour_write, "Preview or save ONE behaviour file. confirm=false shows the diff and saves nothing.",
                        _schema({"name": {"type": "string"}, "content": {"type": "string"}, "confirm": {"type": "boolean"}}, ["name", "content"])),
}
TOOL_NAMES = tuple(TOOLS)


def tool_definitions():
    return [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]


def call_tool(client, name, args):
    """Returns (text, is_error). Never raises, never includes the token."""
    if name not in TOOLS:
        return "No such tool: %s" % _clip(name, 60), True
    if not isinstance(args, dict):
        return "The arguments must be an object.", True
    try:
        return TOOLS[name][0](client, args), False
    except ToolRefused as refusal:
        return str(refusal), True
    except DoorError as err:
        return str(err), True
    except Exception as err:  # a bug here must not kill the server or leak anything
        return "The tool failed (%s)." % type(err).__name__, True


def handle(client, msg):
    """One JSON-RPC message in, the response (a dict) or None (notifications) out."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:
        return None                      # a notification (initialized, cancelled, ...): no answer
    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[1],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_definitions()})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        text, is_error = call_tool(client, name, params.get("arguments") or {})
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}


def main():
    client = DoorClient()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        resp = handle(client, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
