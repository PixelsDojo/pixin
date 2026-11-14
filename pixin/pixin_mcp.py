#!/usr/bin/env python3
"""Pixin's wiki tools: a tiny MCP server (stdio) with EXACTLY five tools, all going through the wiki door.

  wiki_search        find published wiki pages
  wiki_read          read one published page
  game_lookup        ask the site's game-knowledge engine (code-written answers with named sources, no language model)
  wiki_create_draft  save a wiki DRAFT (never public; the owner approves it in /admin)
  list_my_drafts     see his own drafts and whether they were approved

There is no publish, edit, delete, file, web or shell tool here, and none can be added from the chat. The agent starts
this program with a filtered environment: only PIXIN_WIKI_TOKEN and PIXIN_WIKI_BASE_URL reach it.

Plain JSON-RPC over stdin/stdout (newline-delimited), standard library only, so it does not depend on the agent's MCP SDK
version. Output to the model is short on purpose. Nothing here prints the token.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from door_client import DoorClient, DoorError  # noqa: E402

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


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


TOOLS = {
    "wiki_search": (tool_wiki_search,
                    "Search the PUBLISHED Pixels Dojo wiki. Returns up to 5 pages (title, link, short summary). Use before answering from the wiki.",
                    _schema({"query": {"type": "string", "description": "Words to search for. Empty lists the newest pages."},
                             "limit": {"type": "integer", "description": "1 to 8 (default 5)"}})),
    "wiki_read": (tool_wiki_read,
                  "Read one published wiki page by its slug (the last part of its address). Returns headings and the page text (cut at about 3,500 characters).",
                  _schema({"slug": {"type": "string"}}, ["slug"])),
    "game_lookup": (tool_game_lookup,
                    "Ask the site's game data (items, recipes, where to get things, how things work). Returns a short fact with its named sources, or 'Not found.' Never guesses.",
                    _schema({"question": {"type": "string", "description": "A plain question, e.g. 'where do I get Clayum'"}}, ["question"])),
    "wiki_create_draft": (tool_wiki_create_draft,
                          "Save a wiki DRAFT. It is never public: only the owner can publish it. Structure: title (3-120 chars), summary (40-160 chars), category, "
                          "difficulty, keywords (list), blocks (at least one h2; types h2, h3, p, tldr with text; ul, ol with items), sources (list of {label, url, https}). "
                          "Links inside text only to pixelsdojo.xyz, as [label](url). Give an idempotency_key to make a retry safe.",
                          _schema({"title": {"type": "string"}, "summary": {"type": "string"}, "category": {"type": "string"},
                                   "difficulty": {"type": "string", "enum": ["Beginner", "Intermediate", "Advanced"]},
                                   "keywords": {"type": "array", "items": {"type": "string"}},
                                   "blocks": {"type": "array", "items": {"type": "object", "properties": {
                                       "type": {"type": "string", "enum": list(BLOCK_TYPES)}, "text": {"type": "string"},
                                       "items": {"type": "array", "items": {"type": "string"}}}, "required": ["type"]}},
                                   "sources": {"type": "array", "items": {"type": "object", "properties": {
                                       "label": {"type": "string"}, "url": {"type": "string"}}, "required": ["label", "url"]}},
                                   "idempotency_key": {"type": "string"}}, ["title", "summary", "category", "blocks"])),
    "list_my_drafts": (tool_list_my_drafts,
                       "List the pages you created and their status (draft = waiting for the owner, published = approved).",
                       _schema({})),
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
