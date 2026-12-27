"""A tiny stand-in for the site's wiki door, for unit tests only (the gate runs the REAL site instead).
It behaves like the real door where the tests need it: bearer token, published pages only, drafts forced to 'draft',
refuses status/author fields, no publish/edit/delete."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

TOKEN = "t" * 40


def make(pages=None):
    state = {"pages": pages if pages is not None else [
        {"slug": "farming-basics", "title": "Farming basics", "summary": "How farming works.", "category": "Farming", "difficulty": "Intermediate",
         "updated_at": "2026-01-01 10:00:00", "text": "Plant seeds in soil. " * 40, "words": 160, "keywords": "farming"},
        {"slug": "tiny", "title": "Tiny page", "summary": "", "category": "Crafting", "difficulty": "Beginner",
         "updated_at": "2020-01-01 10:00:00", "text": "Short.", "words": 1, "keywords": ""}],
        "drafts": [], "calls": [], "lookup_found": True, "token_seen": [], "inbox": [], "amas": None, "acked": [], "states": {}, "files": {}, "images": [], "image_fail": False,
        "settings": None, "publish_fail": None, "published_today": 0, "picks": [], "picks_missing": False, "picks_fail": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth(self):
            state["token_seen"].append(self.headers.get("Authorization", ""))
            return self.headers.get("Authorization") == "Bearer " + TOKEN

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            state["calls"].append(("GET", u.path))
            if not self._auth():
                return self._send(401, {"error": "unauthorized"})
            if u.path == "/api/pixin/health":
                return self._send(200, {"ok": True, "door": "pixin", "game_lookup": True})
            if u.path == "/api/pixin/wiki/search":
                term = (q.get("q") or [""])[0].lower()
                rows = [p for p in state["pages"] if term in (p["title"] + p["text"]).lower()]
                lim = int((q.get("limit") or ["10"])[0])
                off = int((q.get("offset") or ["0"])[0])
                return self._send(200, {"total": len(rows), "results": [dict(r, url="https://www.pixelsdojo.xyz/pages/" + r["slug"], snippet=r["text"][:80])
                                                                         for r in rows[off:off + lim]]})
            if u.path.startswith("/api/pixin/wiki/page/"):
                slug = u.path.rsplit("/", 1)[-1]
                for p in state["pages"]:
                    if p["slug"] == slug:
                        return self._send(200, dict(p, url="https://www.pixelsdojo.xyz/pages/" + slug, headings=[{"level": 2, "text": "Soil"}], links=[{"href": "/pages/x"}], truncated=False))
                return self._send(404, {"error": "not found"})
            if u.path == "/api/pixin/game/lookup":
                if state.get("lookup_response") is not None:
                    return self._send(200, state["lookup_response"])
                if not state["lookup_found"]:
                    return self._send(200, {"found": False, "mode": "fallback", "answer": "I'm not sure", "sources": []})
                return self._send(200, {"found": True, "mode": "code", "answer": "Clayum Matrix is mined in the Clayum Mine.", "sources": [{"type": "catalog", "id": "1", "title": "Clayum Matrix"}]})
            if u.path == "/api/pixin/llm/probe":
                if state.get("llm_probe_error"):
                    return self._send(state["llm_probe_error"], {"error": "unavailable"})
                return self._send(200, state.get("llm_probe") or {"available": False, "reason": "the site language-model probe is not running on this server", "providers": []})
            if u.path.startswith("/api/pixin/inbox/file/"):
                data = state["files"].get(int(u.path.rsplit("/", 1)[-1]))
                if data is None:
                    return self._send(404, {"error": "not found"})
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            if u.path == "/api/pixin/inbox/pending":
                return self._send(200, {"ok": True, "items": list(state["inbox"][:3])})
            if u.path == "/api/pixin/wiki/drafts":
                return self._send(200, {"drafts": [dict(d, public_url=("https://www.pixelsdojo.xyz/pages/" + d["slug"]) if d.get("status") == "published" else None) for d in state["drafts"]]})
            if u.path == "/api/pixin/settings":
                if state.get("settings") is None:
                    return self._send(404, {"error": "not found"})
                return self._send(200, dict(state["settings"], published_today=state.get("published_today") or 0))
            if u.path == "/api/pixin/picks":
                if state.get("picks_missing"):
                    return self._send(404, {"error": "not found"})
                return self._send(200, {"picks": list(state.get("picks") or [])})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            if u.path == "/api/pixin/images":
                state["calls"].append(("POST", u.path, len(raw)))
                if not self._auth():
                    return self._send(401, {"error": "unauthorized"})
                if state["image_fail"] or not self.headers.get("Content-Type", "").startswith("image/"):
                    return self._send(400, {"error": "the file is not a picture"})
                state["images"].append((self.headers.get("Content-Type"), raw))
                return self._send(201, {"ok": True, "url": "/images/pages/pixin-%016x.png" % len(state["images"]), "bytes": len(raw)})
            body = json.loads(raw or b"{}")
            state["calls"].append(("POST", u.path, body))
            if not self._auth():
                return self._send(401, {"error": "unauthorized"})
            if u.path == "/api/pixin/inbox/amas":
                state["amas"] = body.get("amas")
                return self._send(200, {"ok": True, "count": len(body.get("amas") or [])})
            if u.path == "/api/pixin/inbox/state":
                state["states"][body.get("key")] = body.get("value")
                return self._send(200, {"ok": True, "key": body.get("key")})
            if u.path == "/api/pixin/inbox/ack":
                state["acked"] += body.get("ids") or []
                state["inbox"] = [i for i in state["inbox"] if i["id"] not in (body.get("ids") or [])]
                return self._send(200, {"ok": True})
            if u.path == "/api/pixin/picks":
                if state.get("picks_missing"):
                    return self._send(404, {"error": "not found"})
                if state.get("picks_fail"):
                    code, err = state["picks_fail"]
                    return self._send(code, {"error": err})
                settings = state.get("settings") or {}
                mode = settings.get("publish_mode") or "approval"
                who = body.get("approved_by")
                if mode == "off" or (mode == "approval" and who != "telegram"):
                    return self._send(403, {"error": "publishing is not allowed"})
                row = dict(body, id=len(state.setdefault("picks", [])) + 1)
                state["picks"].append(row)
                return self._send(200, {"ok": True, "id": row["id"], "url": "https://www.pixelsdojo.xyz/tweets"})
            m = re.match(r"^/api/pixin/wiki/drafts/(\d+)/publish$", u.path)
            if m:
                if state.get("publish_fail"):
                    code, err = state["publish_fail"]
                    return self._send(code, {"error": err})
                settings = state.get("settings") or {}
                mode = settings.get("publish_mode") or "off"
                who = body.get("approved_by")
                if mode == "off" or (mode == "approval" and who == "auto"):
                    return self._send(403, {"error": "publishing is not allowed"})
                limit = int(settings.get("daily_publish_limit") or 0)
                if limit and int(state.get("published_today") or 0) >= limit:
                    return self._send(429, {"error": "daily publish limit reached"})
                did = int(m.group(1))
                draft = next((d for d in state["drafts"] if d["id"] == did), None)
                if not draft:
                    return self._send(404, {"error": "not found"})
                draft["status"] = "published"
                state["published_today"] = int(state.get("published_today") or 0) + 1
                slug = draft["slug"]
                return self._send(200, {"ok": True, "id": did, "slug": slug, "url": "https://www.pixelsdojo.xyz/pages/" + slug, "status": "published"})
            if u.path != "/api/pixin/wiki/drafts":
                return self._send(404, {"error": "not found"})
            bad = [k for k in body if k in ("status", "author", "author_id", "is_admin", "published", "content", "html")]
            if bad:
                return self._send(400, {"error": "invalid draft", "problems": ['"%s" is not accepted: Pixin can only create drafts' % bad[0]]})
            state.setdefault("idem", []).append(body.get("idempotency_key"))
            d = {"id": len(state["drafts"]) + 1, "slug": "draft-%d" % (len(state["drafts"]) + 1), "title": body.get("title"), "status": "draft", "blocks": body.get("blocks")}
            state["drafts"].append(d)
            return self._send(201, {"ok": True, "id": d["id"], "slug": d["slug"], "status": "draft", "admin_edit_path": "/admin?edit=%d" % d["id"], "preview_path": "/pages/%s" % d["slug"]})

        def do_PUT(self):
            self._send(405, {"error": "drafts are create-only"})
        do_DELETE = do_PATCH = do_PUT

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state, "http://127.0.0.1:%d" % srv.server_address[1]
