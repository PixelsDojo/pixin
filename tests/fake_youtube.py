#!/usr/bin/env python3
"""A fake YouTube for the gate: python3 tests/fake_youtube.py <port>  (oEmbed, the watch page with caption tracks, the caption file, the player endpoint)."""
import os
import sys
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_transcript import make_fake  # noqa: E402

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8110
    helper, _state, _url = make_fake("ok")          # only to get the request handler class
    handler = helper.RequestHandlerClass
    helper.shutdown()
    helper.server_close()
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
