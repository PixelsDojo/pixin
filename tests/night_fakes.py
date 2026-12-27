"""Fake Telegram, xflux and Pixels Post feed for the night-engine tests and the gate (no network)."""
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

XFLUX_KEY = "xflux_test_key_0123456789"
TG_TOKEN = "123456:TEST-token-abcdef"
TG_CHAT = "4242"


def _serve(handler_cls, port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def fake_telegram(port=0):
    """sendMessage/getUpdates/getMe. state['sent'] = texts sent; inject(chat, text) queues an update the bot will read; state['bad_calls'] counts wrong-token calls."""
    state = {"sent": [], "queue": [], "next_id": 100, "calls": [], "bad_calls": 0, "files": {}}
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.startswith("/_state"):
                with lock:
                    return self._json({"sent": state["sent"], "calls": state["calls"], "bad_calls": state["bad_calls"]})
            if self.path.startswith("/file/bot" + TG_TOKEN + "/"):
                data = state["files"].get(self.path.rsplit("/", 1)[-1])
                if data is None:
                    return self._json({"ok": False}, 404)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            self._json({"ok": False}, 404)

        def do_POST(self):
            if self.path.startswith("/_inject_doc"):
                n = int(self.headers.get("Content-Length") or 0)
                q = urllib.parse.parse_qs(self.rfile.read(n).decode())
                with lock:
                    state["next_id"] += 1
                    fid = "file%d" % state["next_id"]
                    state["files"][fid] = q["content"][0].encode("utf-8") if q.get("hex") is None else bytes.fromhex(q["content"][0])
                    msg = {"chat": {"id": int(q["chat"][0])}, "document": {"file_id": fid, "file_name": q["name"][0], "file_size": len(state["files"][fid])}}
                    if q.get("caption"):
                        msg["caption"] = q["caption"][0]
                    state["queue"].append({"update_id": state["next_id"], "message": msg})
                return self._json({"ok": True})
            if self.path.startswith("/_inject"):
                n = int(self.headers.get("Content-Length") or 0)
                q = urllib.parse.parse_qs(self.rfile.read(n).decode())
                with lock:
                    state["next_id"] += 1
                    state["queue"].append({"update_id": state["next_id"], "message": {"chat": {"id": int(q["chat"][0])}, "text": q["text"][0]}})
                return self._json({"ok": True})
            m = self.path.split("/")
            n = int(self.headers.get("Content-Length") or 0)
            form = urllib.parse.parse_qs(self.rfile.read(n).decode())
            if len(m) < 3 or m[1] != "bot" + TG_TOKEN:
                state["bad_calls"] += 1
                return self._json({"ok": False, "description": "Unauthorized"}, 401)
            method = m[2]
            state["calls"].append(method)
            if method == "getMe":
                return self._json({"ok": True, "result": {"username": "pixin_test_bot"}})
            if method == "sendMessage":
                with lock:
                    state["sent"].append({"chat": form.get("chat_id", [""])[0], "text": form.get("text", [""])[0], "markup": form.get("reply_markup", [""])[0]})
                return self._json({"ok": True, "result": {"message_id": 1}})
            if method == "setMyCommands":
                with lock:
                    state["commands"] = form.get("commands", [""])[0]
                return self._json({"ok": True, "result": True})
            if method == "answerCallbackQuery":
                with lock:
                    state.setdefault("answered", []).append(form.get("callback_query_id", [""])[0])
                return self._json({"ok": True, "result": True})
            if method == "getFile":
                fid = form.get("file_id", [""])[0]
                if fid not in state["files"]:
                    return self._json({"ok": False, "description": "file not found"}, 400)
                return self._json({"ok": True, "result": {"file_id": fid, "file_path": fid, "file_size": len(state["files"][fid])}})
            if method == "getUpdates":
                off = int(form.get("offset", ["0"])[0] or 0)
                with lock:
                    out = [u for u in state["queue"] if u["update_id"] >= off]
                return self._json({"ok": True, "result": out})
            return self._json({"ok": False, "description": "unknown"}, 404)

    srv = _serve(H, port)
    state["url"] = "http://127.0.0.1:%d" % srv.server_port
    state["srv"] = srv
    state["inject"] = lambda chat, text: _inject(state["url"], chat, text)
    state["inject_doc"] = lambda chat, name, content, caption="", hex=False: _inject_doc(state["url"], chat, name, content, caption, hex)
    return state


def _inject_doc(url, chat, name, content, caption="", hex=False):
    import urllib.request
    form = {"chat": chat, "name": name, "content": content}
    if caption:
        form["caption"] = caption
    if hex:
        form["hex"] = "1"
    urllib.request.urlopen(urllib.request.Request(url + "/_inject_doc", data=urllib.parse.urlencode(form).encode(), method="POST"), timeout=10).read()


def _inject(url, chat, text):
    import urllib.request
    urllib.request.urlopen(urllib.request.Request(url + "/_inject", data=urllib.parse.urlencode({"chat": chat, "text": text}).encode(), method="POST"), timeout=10).read()


def fake_xflux(port=0, tweets=None):
    """GET /api/v1/users/<name>, /users/<HANDLE>/tweets (two pages for @pixelsdojo), /search; the old numeric-id timeline and /tweets/search answer 502 like the live API. state['calls'] = paths called; state['auth'] = the Authorization headers seen."""
    mine = tweets if tweets is not None else [
        {"id": str(1000 + i), "text": "gm Pixels farmers! Tip %d: water your crops every day, it is simple and it works 🐰 https://www.pixelsdojo.xyz/pages/farming-basics" % i,
         "created_at": "2026-11-0%dT09:00:00Z" % (i % 9 + 1), "like_count": i} for i in range(12)]
    state = {"calls": [], "auth": [], "methods": [], "fail": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path == "/_state":
                return self._json({"calls": state["calls"], "methods": state["methods"]})
            state["calls"].append(u.path + (("?" + u.query) if u.query else ""))
            state["auth"].append(self.headers.get("Authorization", ""))
            state["methods"].append("GET")
            if state["fail"]:
                return self._json({"error": "boom"}, state["fail"])
            if self.headers.get("Authorization") != "Bearer " + XFLUX_KEY:
                return self._json({"error": "bad key"}, 401)
            # like the LIVE API (xflux's docs): a timeline is GET /users/<HANDLE>/tweets?limit=N; a search is GET /search?q=...&limit=N.
            # The old calls (a timeline by numeric id, /tweets/search = "search" read as a tweet id) answer HTTP 502 UPSTREAM_ERROR, exactly as the live API did on 23-26 Nov.
            def upstream():
                return self._json({"error": {"code": "UPSTREAM_ERROR", "message": "TweetResultByRestId failed"}}, 502)
            if re.match(r"^/api/v1/users/\d+/tweets$", u.path) or u.path == "/api/v1/tweets/search":
                return upstream()
            CREATORS = {"pixels_online": "55", "farmqueen": "77", "builderbob": "78", "quietcat": "79", "pixelsdojo": "4242"}
            m_user = re.match(r"^/api/v1/users/([A-Za-z0-9_]+)$", u.path)
            if m_user and m_user.group(1).lower() in CREATORS:                                      # the account itself (a numeric id is a STRING in the answer)
                return self._json({"data": {"id": CREATORS[m_user.group(1).lower()], "username": m_user.group(1), "name": m_user.group(1), "followers_count": 1234}})
            m_tl = re.match(r"^/api/v1/users/(farmqueen|builderbob|quietcat)/tweets$", u.path.lower())
            if m_tl:
                uid = CREATORS[m_tl.group(1)]
                who = {"farmqueen": "FarmQueen", "builderbob": "BuilderBob", "quietcat": "QuietCat"}[m_tl.group(1)]
                likes = {"farmqueen": 321, "builderbob": 150, "quietcat": 5}[m_tl.group(1)]
                return self._json({"data": [{"id": uid + "001", "text": "Look at my amazing farm layout in Pixels, 30 hours of work! @pixels_online", "author_id": uid, "created_at": "2026-11-16T09:00:00Z",
                                             "public_metrics": {"like_count": likes}}, {"id": uid + "002", "text": "RT @someone: nice", "author_id": uid, "public_metrics": {"like_count": 999}}],
                                   "includes": {"users": [{"id": uid, "username": who}]}})
            if u.path == "/api/v1/users/pixelsdojo/tweets":
                page2 = q.get("cursor") == ["p2"]
                chunk = mine[6:] if page2 else mine[:6]
                return self._json({"data": {"tweets": [dict(t, user={"username": "pixelsdojo"}) for t in chunk]}, "next_cursor": None if page2 else "p2"})
            owner = (state.get("owner_handle") or "lizzylizzysims").lower()
            if u.path.lower() == "/api/v1/users/%s/tweets" % owner:
                rows = state.get("owner_tweets")
                if rows is None:
                    return self._json({"data": []})
                return self._json({"data": [dict(t, user={"username": owner}) for t in rows]})
            if u.path == "/api/v1/users/pixels_online/tweets":                                        # the X-API-v2 shape: data + includes.users + meta.next_token
                return self._json({"data": [{"id": "9101", "text": "Official: the Neon Zone update is live on Pixels today with new quests and a new area to explore.", "author_id": "55",
                                             "created_at": "2026-11-16T07:00:00Z", "public_metrics": {"like_count": 480, "retweet_count": 90}},
                                            {"id": "9102", "text": "Farming Festival starts Friday: prizes for the top farmers and new limited items in the shop.", "author_id": "55",
                                             "created_at": "2026-11-15T07:00:00Z", "public_metrics": {"like_count": 300}}],
                                   "includes": {"users": [{"id": "55", "username": "pixels_online", "name": "Pixels"}]}, "meta": {"result_count": 2, "next_token": "n1"}})
            if u.path == "/api/v1/search":
                query = (q.get("q") or [""])[0]
                if query.strip() == "from:pixels_online":
                    return self._json({"data": [{"id": "9001", "text": "Official: the Neon Zone update is live on Pixels today, with new quests and a new area to explore for everyone.",
                                                "created_at": "2026-11-16T07:00:00Z", "like_count": 500, "user": {"username": "pixels_online"}}]})
                return self._json({"data": [{"id": "7001", "text": "Look at my amazing farm layout in Pixels, 30 hours of work! @pixels_online", "created_at": "2026-11-15T07:00:00Z",
                                            "like_count": 321, "user": {"username": "farmqueen"}},
                                           {"id": "7002", "text": "RT @someone: nice", "like_count": 900, "user": {"username": "rt"}}]})
            return self._json({"error": "not found"}, 404)

        def do_POST(self):
            state["methods"].append("POST")
            self._json({"error": "read only"}, 405)

    srv = _serve(H, port)
    state["url"] = "http://127.0.0.1:%d/api/v1" % srv.server_port
    state["srv"] = srv
    return state


def fake_feed(port=0, items=None):
    import email.utils
    import time as _t
    now_s = email.utils.formatdate(_t.time() - 3600, usegmt=True)            # "an hour ago": always fresh news, whatever day the tests run on
    day_s = email.utils.formatdate(_t.time() - 86400, usegmt=True)
    items = items if items is not None else [
        ("The Neon Zone update is here", "https://pixelspost.substack.com/p/neon-zone", now_s,
         "<p>The Neon Zone update brings a new area with new quests. Players can explore the Neon Zone from the world map and complete three new quests for rewards.</p>"),
        ("Community event: Farming Festival starts Friday", "https://pixelspost.substack.com/p/festival", day_s, "<p>The Farming Festival event starts on Friday with prizes for top farmers.</p>"),
    ]
    state = {"items": items, "hits": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            state["hits"] += 1
            if self.path.startswith("/yt"):                       # the Pixels YouTube channel feed: an AMA 3 days ago, a trailer
                import datetime as _d
                t3 = (_d.datetime.utcnow() - _d.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
                t1 = (_d.datetime.utcnow() - _d.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
                body = ('<?xml version="1.0"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
                        '<entry><yt:videoId>GATEAMA0001</yt:videoId><title>Pixels AMA with the team - gate test</title><link rel="alternate" href="https://www.youtube.com/watch?v=GATEAMA0001"/>'
                        '<published>%s</published></entry><entry><yt:videoId>GATETRL0002</yt:videoId><title>Farming trailer</title><link rel="alternate" href="https://www.youtube.com/watch?v=GATETRL0002"/>'
                        '<published>%s</published></entry></feed>' % (t3, t1)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/atom+xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            body = ('<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>Pixels Post</title>' + "".join(
                "<item><title>%s</title><link>%s</link><guid>%s</guid><pubDate>%s</pubDate><content:encoded><![CDATA[%s]]></content:encoded></item>" % (t, l, l, d, c)
                for t, l, d, c in state["items"]) + "</channel></rss>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = _serve(H, port)
    state["url"] = "http://127.0.0.1:%d/feed" % srv.server_port
    state["srv"] = srv
    return state


if __name__ == "__main__":
    import sys
    import time
    tp, xp, fp = (int(a) for a in sys.argv[1:4])
    fake_telegram(tp)
    fake_xflux(xp)
    fake_feed(fp)
    while True:
        time.sleep(3600)
