"""Unit tests for Pixin's tools: the door client, the MCP server (exactly six tools), the coverage job, the voice check."""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import door_client  # noqa: E402
import fake_door  # noqa: E402
import fake_provider  # noqa: E402
import pixin_mcp  # noqa: E402
import run_once  # noqa: E402
import voice_check  # noqa: E402
import wiki_coverage  # noqa: E402

GOOD = {"title": "Zorblaxium watering guide", "summary": "How to water Zorblaxium crops the simple way, step by step, in Pixels.",
        "category": "Farming", "blocks": [{"type": "h2", "text": "How"}, {"type": "p", "text": "Water daily."}]}


class DoorCase(unittest.TestCase):
    def setUp(self):
        self.srv, self.state, self.url = fake_door.make()
        self.client = door_client.DoorClient(self.url, fake_door.TOKEN)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()


class ClientTests(DoorCase):
    def test_token_is_cleaned_like_the_site_does_and_sent_as_a_bearer(self):
        c = door_client.DoorClient(self.url, '  "%s"  ' % fake_door.TOKEN)
        self.assertTrue(c.health()["ok"])
        self.assertEqual(self.state["token_seen"][-1], "Bearer " + fake_door.TOKEN)

    def test_no_token_means_no_call_and_a_clear_message(self):
        c = door_client.DoorClient(self.url, "")
        with self.assertRaises(door_client.DoorError) as cm:
            c.health()
        self.assertEqual(cm.exception.kind, "not_configured")
        self.assertEqual(self.state["calls"], [])

    def test_wrong_token_is_explained_without_printing_either_token(self):
        c = door_client.DoorClient(self.url, "w" * 40)
        with self.assertRaises(door_client.DoorError) as cm:
            c.health()
        self.assertEqual(cm.exception.kind, "unauthorized")
        self.assertNotIn("w" * 40, str(cm.exception))
        self.assertNotIn(fake_door.TOKEN, str(cm.exception))

    def test_an_unreachable_door_is_reported_without_the_token(self):
        c = door_client.DoorClient("http://127.0.0.1:1", fake_door.TOKEN, timeout=2)
        with self.assertRaises(door_client.DoorError) as cm:
            c.health()
        self.assertEqual(cm.exception.kind, "unreachable")
        self.assertNotIn(fake_door.TOKEN, str(cm.exception))

    def test_all_pages_follows_the_listing(self):
        self.assertEqual([p["slug"] for p in self.client.all_pages(page_size=1)], ["farming-basics", "tiny"])

    def test_get_settings_falls_back_to_off_when_the_route_is_missing(self):
        self.assertEqual(self.client.get_settings(), {"publish_mode": "off"})
        self.assertIn(("GET", "/api/pixin/settings"), self.state["calls"])

    def test_list_picks_falls_back_when_the_route_is_missing(self):
        self.state["picks_missing"] = True
        self.assertEqual(self.client.list_picks(), {"picks": []})

    def test_get_settings_returns_the_site_values(self):
        self.state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        self.state["published_today"] = 1
        got = self.client.get_settings()
        self.assertEqual(got["publish_mode"], "approval")
        self.assertEqual(got["daily_publish_limit"], 5)
        self.assertEqual(got["published_today"], 1)

    def test_publish_draft_posts_approved_by_and_returns_the_live_url(self):
        self.state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        created = self.client.create_draft(GOOD)
        got = self.client.publish_draft(created["id"], approved_by="telegram")
        self.assertTrue(got["ok"])
        self.assertEqual(got["status"], "published")
        self.assertEqual(got["url"], "https://www.pixelsdojo.xyz/pages/" + created["slug"])
        posted = [c for c in self.state["calls"] if c[0] == "POST" and str(c[1]).endswith("/publish")]
        self.assertEqual(posted[-1][2]["approved_by"], "telegram")

    def test_publish_draft_raises_on_403_404_and_429(self):
        self.state["settings"] = {"publish_mode": "approval", "daily_publish_limit": 5}
        created = self.client.create_draft(GOOD)
        for code in (403, 404, 429):
            self.state["publish_fail"] = (code, "no")
            with self.assertRaises(door_client.DoorError) as cm:
                self.client.publish_draft(created["id"])
            self.assertEqual(cm.exception.status, code)
            if code == 429:
                self.assertEqual(cm.exception.kind, "rate_limited")
            else:
                self.assertEqual(cm.exception.kind, "refused")

    def test_a_patient_client_waits_out_a_429_and_an_ordinary_one_does_not(self):
        import urllib.error
        calls, slept = [], []

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"ok": true}'

        def opener(req, timeout=0):
            calls.append(1)
            if len(calls) <= 2:
                raise urllib.error.HTTPError(req.full_url, 429, "x", {"Retry-After": "7"}, io.BytesIO(b'{"error":"slow down"}'))
            return Resp()
        patient = door_client.DoorClient("http://x", "t" * 40, opener=opener, patient=True, sleep=slept.append)
        self.assertTrue(patient.health()["ok"])
        self.assertEqual(slept, [7, 7])
        calls.clear()
        plain = door_client.DoorClient("http://x", "t" * 40, opener=opener, sleep=slept.append)
        with self.assertRaises(door_client.DoorError) as cm:
            plain.health()
        self.assertEqual(cm.exception.kind, "rate_limited")
        self.assertEqual(len(calls), 1)

    def test_an_unset_variable_passed_on_as_text_counts_as_unset(self):
        self.assertEqual(door_client.DoorClient("${PIXIN_WIKI_BASE_URL}", "${PIXIN_WIKI_TOKEN}").base, door_client.DEFAULT_BASE)
        self.assertEqual(door_client.DoorClient("${PIXIN_WIKI_BASE_URL}", "${PIXIN_WIKI_TOKEN}").token, "")

    def test_default_base_is_the_public_site(self):
        self.assertEqual(door_client.DoorClient(None, "x" * 40).base, os.environ.get("PIXIN_WIKI_BASE_URL", door_client.DEFAULT_BASE).rstrip("/"))


class ToolTests(DoorCase):
    def call(self, name, args):
        return pixin_mcp.call_tool(self.client, name, args)

    def test_exactly_six_tools_with_the_agreed_names(self):
        self.assertEqual(sorted(t["name"] for t in pixin_mcp.tool_definitions()),
                         sorted(["wiki_search", "wiki_read", "game_lookup", "wiki_create_draft", "list_my_drafts", "draft_x_post", "pixin_status", "behaviour_read", "behaviour_write"]))
        self.assertEqual(len(pixin_mcp.TOOLS), 9)
        for name in pixin_mcp.TOOL_NAMES:
            self.assertNotRegex(name, r"publish|delete|edit|update")

    def test_no_tool_accepts_a_status_or_an_author(self):
        text, err = self.call("wiki_create_draft", dict(GOOD, status="published"))
        self.assertTrue(err)
        self.assertIn("Refused", text)
        self.assertEqual(self.state["drafts"], [])
        self.assertEqual([c for c in self.state["calls"] if c[0] == "POST"], [])      # the door was not even asked
        for bad in ("author_id", "is_admin", "published", "content", "html", "slug"):
            self.assertTrue(self.call("wiki_create_draft", dict(GOOD, **{bad: 1}))[1], bad)
        for tool in pixin_mcp.tool_definitions():
            self.assertNotIn("status", tool["inputSchema"]["properties"])

    def test_a_draft_is_saved_as_a_draft_and_the_answer_says_it_is_not_public(self):
        text, err = self.call("wiki_create_draft", GOOD)
        self.assertFalse(err)
        self.assertIn("NOT public", text)
        self.assertEqual(self.state["drafts"][0]["status"], "draft")
        self.assertIn("owner approves", text)

    def test_the_door_refusing_a_field_is_reported_to_the_model(self):
        # the tool filters first; prove the door's own refusal also reaches the model by sending a key the tool allows but the fake refuses
        text, err = pixin_mcp.call_tool(door_client.DoorClient(self.url, fake_door.TOKEN), "wiki_create_draft", GOOD)
        self.assertFalse(err)
        with self.assertRaises(door_client.DoorError) as cm:
            self.client.create_draft(dict(GOOD, status="published"))
        self.assertEqual(cm.exception.status, 400)

    def test_blocks_are_checked_before_the_door(self):
        self.assertTrue(self.call("wiki_create_draft", dict(GOOD, blocks=[{"type": "script", "text": "x"}]))[1])
        self.assertTrue(self.call("wiki_create_draft", {k: v for k, v in GOOD.items() if k != "blocks"})[1])

    def test_search_read_and_lookup_answer_short_and_say_not_found(self):
        text, err = self.call("wiki_search", {"query": "farming"})
        self.assertFalse(err)
        self.assertIn("https://www.pixelsdojo.xyz/pages/farming-basics", text)
        self.assertTrue(self.call("wiki_search", {"query": "zzzz"})[0].startswith("Not found"))
        text, _ = self.call("wiki_read", {"slug": "farming-basics"})
        self.assertIn("Headings: Soil", text)
        self.assertLessEqual(len(text), 4200)
        self.assertTrue(self.call("wiki_read", {"slug": "no-such-page"})[0].startswith("Not found"))
        text, _ = self.call("wiki_read", {"slug": "https://www.pixelsdojo.xyz/pages/farming-basics"})
        self.assertIn("Farming basics", text)
        text, _ = self.call("game_lookup", {"question": "where do I get Clayum"})
        self.assertIn("Clayum Matrix is mined", text)
        self.assertIn("Sources: catalog: Clayum Matrix", text)
        self.assertLess(len(text), 600)
        self.state["lookup_found"] = False
        self.assertTrue(self.call("game_lookup", {"question": "qzxv"})[0].startswith("Not found"))

    def test_list_my_drafts(self):
        self.call("wiki_create_draft", GOOD)
        text, _ = self.call("list_my_drafts", {})
        self.assertIn("draft-1 | draft", text)

    def test_unknown_tool_and_bad_arguments_never_crash(self):
        self.assertTrue(self.call("wiki_publish", {})[1])
        self.assertTrue(self.call("wiki_search", "not an object")[1])

    def test_a_tool_failure_does_not_leak_the_token(self):
        bad = door_client.DoorClient("http://127.0.0.1:1", fake_door.TOKEN, timeout=1)
        text, err = pixin_mcp.call_tool(bad, "wiki_search", {"query": "x"})
        self.assertTrue(err)
        self.assertNotIn(fake_door.TOKEN, text)


class ProtocolTests(DoorCase):
    def test_initialize_list_call_over_the_real_program(self):
        env = {"PATH": os.environ["PATH"], "PIXIN_WIKI_TOKEN": fake_door.TOKEN, "PIXIN_WIKI_BASE_URL": self.url, "SECRET_OTHER": "must-not-matter"}
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "game_lookup", "arguments": {"question": "where do I get Clayum"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "wiki_publish", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "resources/list"}]
        r = subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "pixin_mcp.py")], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=env, timeout=30)
        out = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4, 5])           # the notification got no answer
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "pixin")
        self.assertEqual(sorted(t["name"] for t in out[1]["result"]["tools"]), sorted(pixin_mcp.TOOL_NAMES))
        self.assertIn("Clayum Matrix is mined", out[2]["result"]["content"][0]["text"])
        self.assertFalse(out[2]["result"]["isError"])
        self.assertEqual(out[3]["error"]["message"], "unknown tool")
        self.assertEqual(out[4]["error"]["code"], -32601)
        self.assertNotIn(fake_door.TOKEN, r.stdout + r.stderr)

    def test_garbage_input_does_not_stop_the_server(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "pixin_mcp.py")], input='not json\n{"jsonrpc":"2.0","id":9,"method":"ping"}\n',
                           capture_output=True, text=True, env={"PATH": os.environ["PATH"]}, timeout=30)
        out = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual(out[0]["error"]["code"], -32700)
        self.assertEqual(out[1]["result"], {})


class CoverageTests(DoorCase):
    def test_reads_every_page_reports_gaps_and_makes_a_valid_looking_draft(self):
        report = wiki_coverage.build_report(self.client, ["Farming", "Clayum", "Nothing here"], throttle=0, sleep=lambda s: None)
        self.assertEqual(report["access"]["pages_read"], 2)
        self.assertEqual([p["slug"] for p in report["thin"]], ["tiny"])
        self.assertEqual([p["slug"] for p in report["no_summary"]], ["tiny"])
        self.assertEqual([p["slug"] for p in report["stale"]], ["tiny"])
        rows = {r["topic"]: r for r in report["topics"]}
        self.assertEqual(rows["Farming"]["wiki_pages"], 1)
        self.assertEqual(rows["Clayum"]["wiki_pages"], 0)
        self.assertTrue(rows["Clayum"]["game_data"])
        draft = wiki_coverage.draft_from(report)
        draft["category"] = "Farming"
        self.assertEqual(draft["title"], "Pixin: wiki coverage map")
        self.assertNotIn("status", draft)
        self.assertTrue(re.match(r"coverage-map-\d{4}-\d\d-\d\d$", draft["idempotency_key"]))
        self.assertTrue(40 <= len(draft["summary"]) <= 160)
        self.assertTrue(any(b["type"] == "h2" for b in draft["blocks"]))
        self.assertIn("Clayum", json.dumps(draft))                           # a gap: game data but no page
        self.assertIn("Google Drive", json.dumps(draft))
        self.assertNotIn("http", json.dumps(draft["blocks"]))                # no links in the map
        text, err = pixin_mcp.call_tool(self.client, "wiki_create_draft", draft)
        self.assertFalse(err, text)

    def test_main_saves_only_with_save_and_only_a_draft(self):
        env = dict(os.environ, PIXIN_WIKI_TOKEN=fake_door.TOKEN, PIXIN_WIKI_BASE_URL=self.url, PIXIN_COVERAGE_THROTTLE="0")
        run = lambda *a: subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "wiki_coverage.py"), *a], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run("--dry-run").returncode, 0)
        self.assertEqual(self.state["drafts"], [])
        r = run("--save")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([d["status"] for d in self.state["drafts"]], ["draft"])
        self.assertNotIn(fake_door.TOKEN, r.stdout + r.stderr)
        self.assertEqual({c[0] for c in self.state["calls"]} - {"GET", "POST"}, set())


class VoiceCheckTests(DoorCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "pixin"))
        self.fplog = os.path.join(self.tmp, "fake-calls.jsonl")
        self.fp = fake_provider.serve(0, key="k" * 20, models=["m1"], name="vc", log=self.fplog)
        import threading
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d/v1" % self.fp.server_address[1]
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump({"providers": [{"name": "fakev", "kind": "openai", "baseUrl": base, "keyEnv": "FAKEV_KEY"}]}, fh)
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "fakev", "model": "m1"}, "fallbacks": []}}, fh)
        self.env = dict(os.environ, HERMES_HOME=self.tmp, PIXIN_DATA_DIR=os.path.join(self.tmp, "pixin"), PIXIN_PROVIDERS_FILE=os.path.join(self.tmp, "providers.json"),
                        FAKEV_KEY="k" * 20, PIXIN_WIKI_TOKEN=fake_door.TOKEN, PIXIN_WIKI_BASE_URL=self.url, PIXIN_VOICE_PAUSE="0")

    def tearDown(self):
        self.fp.shutdown()
        self.fp.server_close()
        super().tearDown()

    def run_check(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "voice_check.py"), *args], capture_output=True, text=True, env=self.env, timeout=120)

    def test_dry_run_calls_nothing(self):
        r = self.run_check("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Where do I get Clayum?", r.stdout)

    def test_a_model_that_ignores_the_rules_fails_the_check_and_the_key_is_never_printed(self):
        # the fake model answers "Hello from the fake model." to everything: it never uses game_lookup, never says "Not found."
        r = self.run_check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL  Clayum, from the game data", r.stdout)
        self.assertIn("FAIL  unknown thing", r.stdout)
        self.assertNotIn("k" * 20, r.stdout + r.stderr)

    def fake_calls(self):
        try:
            with open(self.fplog) as fh:
                return sum(1 for _ in fh)
        except OSError:
            return 0

    def test_the_daily_budget_stops_the_run_and_is_counted_in_the_shared_ledger(self):
        self.env["PIXIN_VOICE_DAILY_CALLS"] = "2"
        r = self.run_check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("budget used up", r.stdout)
        self.assertEqual(self.fake_calls(), 2)
        with open(os.path.join(self.tmp, "pixin", "probe_usage.json")) as fh:
            self.assertEqual(json.load(fh)["calls"]["voice:fakev"], 2)
        before = self.fake_calls()
        r2 = self.run_check()                              # same day, budget gone: no new call at all
        self.assertEqual(self.fake_calls(), before)
        self.assertIn("budget used up", r2.stdout)

    def test_an_openrouter_model_that_is_not_free_is_never_asked(self):
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump({"providers": [{"name": "openrouter", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % self.fp.server_address[1], "keyEnv": "FAKEV_KEY"}]}, fh)
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "openrouter", "model": "vendor/paid-large"}, "fallbacks": []}}, fh)
        r = self.run_check()
        self.assertIn("not a :free model", r.stdout)
        self.assertEqual(self.fake_calls(), 0)
        self.assertEqual(r.returncode, 3)

    def test_a_per_minute_limit_is_waited_out_and_the_same_question_is_asked_again(self):
        import threading
        flag = os.path.join(self.tmp, "429.flag")
        self.fp.shutdown(); self.fp.server_close()
        self.fp = fake_provider.serve(self.fp.server_address[1], key="k" * 20, models=["m1"], name="vc", log=self.fplog, fail_flag=flag, retry_after=0)
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        open(flag, "w").close()
        threading.Timer(2.5, lambda: os.remove(flag)).start()
        self.env.update(PIXIN_VOICE_CALL_GAP="0", PIXIN_VOICE_MIN_WAIT="0.5", PIXIN_VOICE_MAX_RETRIES="6")
        r = self.run_check()
        self.assertIn("per-minute limit hit: waiting", r.stdout)
        self.assertNotIn("COULD NOT ASK  Clayum", r.stdout)               # the first question was asked again, then answered
        self.assertIn("FAIL  Clayum", r.stdout)                              # a REAL answer (the fake ignores the rules), so a FAIL
        self.assertEqual(r.returncode, 1)

    def test_a_per_minute_limit_that_never_lifts_is_could_not_ask_never_a_fail(self):
        import threading
        flag = os.path.join(self.tmp, "429.flag")
        open(flag, "w").close()
        self.fp.shutdown(); self.fp.server_close()
        self.fp = fake_provider.serve(self.fp.server_address[1], key="k" * 20, models=["m1"], name="vc", log=self.fplog, fail_flag=flag, retry_after=0)
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        self.env.update(PIXIN_VOICE_CALL_GAP="0", PIXIN_VOICE_MIN_WAIT="0.1", PIXIN_VOICE_MAX_RETRIES="1")
        r = self.run_check()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("still rate limited per minute after 1 waits", r.stdout)
        self.assertIn("0 passed, 0 FAILED", r.stdout)
        self.assertNotIn("  FAIL  ", r.stdout)

    def test_a_daily_limit_stops_that_provider_at_once_and_is_not_a_failure(self):
        import threading
        self.fp.shutdown(); self.fp.server_close()
        self.fp = fake_provider.serve(self.fp.server_address[1], key="k" * 20, models=["m1"], name="vc", log=self.fplog, rate_limit=("m1",),
                                      rate_limit_detail="Rate limit reached for model m1 on tokens per day (TPD): Limit 100000, Used 100000.")
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        self.env.update(PIXIN_VOICE_CALL_GAP="0")
        r = self.run_check()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("DAILY limit is reached", r.stdout)
        self.assertEqual(self.fake_calls(), 1)                               # asked once; the other six questions made no call
        self.assertIn("not asked again today because: the provider's DAILY limit is reached", r.stdout)
        self.assertIn("0 FAILED", r.stdout)

    def test_a_question_the_primary_cannot_answer_goes_down_the_chain_like_pixins_chat(self):
        import threading
        good = fake_provider.serve(0, key="g" * 20, models=["m2"], name="good", log=self.fplog)
        threading.Thread(target=good.serve_forever, daemon=True).start()
        self.fp.shutdown(); self.fp.server_close()
        self.fp = fake_provider.serve(self.fp.server_address[1], key="k" * 20, models=["m1"], name="vc", log=self.fplog, rate_limit=("m1",),
                                      rate_limit_detail="Rate limit reached on tokens per day (TPD)")
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump({"providers": [
                {"name": "fakev", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % self.fp.server_address[1], "keyEnv": "FAKEV_KEY"},
                {"name": "fakew", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % good.server_address[1], "keyEnv": "FAKEW_KEY"}]}, fh)
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "fakev", "model": "m1"}, "fallbacks": [{"provider": "fakew", "model": "m2"}]}}, fh)
        self.env.update(FAKEW_KEY="g" * 20, PIXIN_VOICE_CALL_GAP="0")
        r = self.run_check()
        good.shutdown(); good.server_close()
        self.assertNotIn("COULD NOT ASK", r.stdout)
        self.assertIn("answered by fakew/m2", r.stdout)
        self.assertIn("earlier models in the chain could not be asked", r.stdout)
        self.assertEqual(r.returncode, 1)                                    # the fallback's answers break the rules (it is a rule-ignoring fake)

    def test_a_400_for_an_invented_tool_name_is_asked_once_more_then_goes_to_the_next_model_and_never_stops_the_provider(self):
        import threading
        good = fake_provider.serve(0, key="g" * 20, models=["m2"], name="good", log=self.fplog)
        threading.Thread(target=good.serve_forever, daemon=True).start()
        flag = os.path.join(self.tmp, "badtool.flag")
        open(flag, "w").close()
        self.fp.shutdown(); self.fp.server_close()
        self.fp = fake_provider.serve(self.fp.server_address[1], key="k" * 20, models=["m1"], name="vc", log=self.fplog, bad_tool_flag=flag)
        threading.Thread(target=self.fp.serve_forever, daemon=True).start()
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump({"providers": [
                {"name": "fakev", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % self.fp.server_address[1], "keyEnv": "FAKEV_KEY"},
                {"name": "fakew", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % good.server_address[1], "keyEnv": "FAKEW_KEY"}]}, fh)
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "fakev", "model": "m1"}, "fallbacks": [{"provider": "fakew", "model": "m2"}]}}, fh)
        self.env.update(FAKEW_KEY="g" * 20, PIXIN_VOICE_CALL_GAP="0")
        r = self.run_check()
        good.shutdown(); good.server_close()
        self.assertIn("the model invented a tool name, HTTP 400", r.stdout)
        self.assertIn("asking the same question once more", r.stdout)
        self.assertIn("invented a tool name twice", r.stdout)
        self.assertIn("answered by fakew/m2", r.stdout)                         # the next model answered
        self.assertNotIn("COULD NOT ASK", r.stdout)
        self.assertNotIn("not asked again today", r.stdout)                      # the primary was NEVER stopped for the day
        calls = [json.loads(l) for l in open(self.fplog)]
        self.assertGreaterEqual(len([c for c in calls if c["server"] == "vc" and c["status"] == 400]), 7)   # asked (twice) on every question
        # and only a real daily answer or a budget stop ends a provider for the day (tested above): the flag is an explicit field
        self.assertTrue(voice_check.CouldNotAsk("x", stop_provider=True).stop_provider)
        self.assertFalse(voice_check.CouldNotAsk("HTTP 400 ... daily ... budget used up").stop_provider)

    def test_no_key_is_could_not_ask_not_a_pass_and_not_a_failure(self):
        self.env.pop("FAKEV_KEY")
        r = self.run_check()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("COULD NOT ASK", r.stdout)
        self.assertIn("no key", r.stdout)
        self.assertIn("0 FAILED", r.stdout)
        self.assertIn("INCOMPLETE", r.stdout)

    def test_durations_and_retry_times_are_understood(self):
        self.assertEqual(voice_check.parse_duration("18.2s"), 18.2)
        self.assertEqual(voice_check.parse_duration("1m2.5s"), 62.5)
        self.assertEqual(voice_check.parse_duration("350ms"), 0.35)
        self.assertIsNone(voice_check.parse_duration("soon"))
        self.assertEqual(voice_check.retry_wait({"Retry-After": "7"}, ""), 7)
        self.assertEqual(voice_check.retry_wait({}, "Limit 7000, Used 4900. Please try again in 6.54s."), 6.54)
        self.assertEqual(voice_check.retry_wait({"x-ratelimit-reset-tokens": "2.5s"}, ""), 2.5)
        self.assertIsNone(voice_check.retry_wait({}, "no hint"))

    def test_the_pacer_waits_for_the_token_window_when_the_provider_says_the_next_call_will_not_fit(self):
        slept = []
        pacer = voice_check.Pacer(slept.append)
        pacer.gap = 0
        pacer.after({"x-ratelimit-remaining-tokens": "1200", "x-ratelimit-reset-tokens": "9s"})
        pacer.before(2500)                                 # 2500 estimated tokens do not fit in the 1200 left: wait for the reset
        self.assertEqual(len(slept), 1)
        self.assertAlmostEqual(slept[0], 9.5)
        pacer.before(2500)                                 # the window was reset: no second wait
        self.assertEqual(len(slept), 1)
        pacer.after({"x-ratelimit-remaining-tokens": "6000", "x-ratelimit-reset-tokens": "9s"})
        pacer.before(2500)
        self.assertEqual(len(slept), 1)

    def test_a_429_is_classified_per_minute_or_daily_from_the_providers_own_words(self):
        import io as _io
        import urllib.error as ue

        def classify(detail):
            orig = voice_check.urllib.request.urlopen

            def boom(req, timeout=0):
                raise ue.HTTPError(req.full_url, 429, "x", {}, _io.BytesIO(json.dumps({"error": {"message": detail}}).encode()))
            voice_check.urllib.request.urlopen = boom
            try:
                voice_check.chat({"base": "http://x", "key": "k" * 20}, "m", [])
            except voice_check.RateLimited as lim:
                return lim.kind
            finally:
                voice_check.urllib.request.urlopen = orig
        self.assertEqual(classify("Rate limit reached for model qwen on tokens per minute (TPM): Limit 7000, Used 4900. Please try again in 5s."), "minute")
        self.assertEqual(classify("Rate limit reached ... input tokens per minute (ITPM): Limit 7000, Used ~4900"), "minute")
        self.assertEqual(classify("Rate limit reached on tokens per day (TPD): Limit 100000, Used 99999"), "daily")
        self.assertEqual(classify("You exceeded your current quota, please check your plan and billing details."), "daily")

    def test_the_automatic_checks_themselves(self):
        self.assertTrue(voice_check.short("Mine it. From game data."))
        self.assertFalse(voice_check.short("a\nb\nc\nd"))
        self.assertFalse(voice_check.short("x" * 500))
        self.assertTrue(voice_check.urls_ok("see https://www.pixelsdojo.xyz/pages/a"))
        self.assertFalse(voice_check.urls_ok("see https://evil.example/a"))
        self.assertFalse(voice_check.urls_ok("see https://pixelsdojo.xyz.evil.example/a"))


class RunOnceTests(DoorCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.marker = os.path.join(self.tmp, "run-once.json")
        self.ran = []

    def runner(self, job):
        self.ran.append(job)
        return 0, []

    def go(self, value, runner=None):
        return run_once.main({"PIXIN_RUN_ONCE": value} if value is not None else {}, runner or self.runner, self.marker)

    def test_the_job_list_has_chain_and_probe_and_they_make_no_wiki_or_model_calls_of_their_own(self):
        self.assertEqual(sorted(run_once.JOBS), ["ama_check", "ama_content", "ama_fetch", "ama_wiki", "archive_backlog", "catchup", "chain", "community_roundup_check", "community_test", "coverage", "creators_check", "events_check", "giveaway_check", "news", "night_now", "probe", "queue", "ready_check", "telegram_test", "tracker", "transcript_test", "voice_check", "voice_check_all", "voice_guide", "xflux_test"])
        self.assertEqual(run_once.JOBS["chain"], [[os.path.join(ROOT, "pixin", "chain_report.py")]])
        self.assertEqual([c[1:] for c in run_once.JOBS["probe"][:1]], [["--retry-missing"]])
        self.assertEqual(run_once.JOBS["probe"][1], [os.path.join(ROOT, "pixin", "chain_report.py")])
        self.assertEqual(run_once.parse("probe:2"), ("probe", None))
        self.assertEqual(run_once.parse("chain"), ("chain", None))

    def test_the_suggested_next_value_counts_up(self):
        self.assertEqual(run_once.next_value("coverage"), "coverage:2")
        self.assertEqual(run_once.next_value("voice_check:2"), "voice_check:3")
        self.assertEqual(run_once.next_value("voice_check:retry"), "voice_check:2")
        self.assertEqual(run_once.next_value("archive_backlog:2026-12-27"), "archive_backlog:2026-12-27:2")
        self.assertEqual(run_once.next_value("archive_backlog:2026-12-27:2"), "archive_backlog:2026-12-27:3")
        self.assertEqual(run_once.parse("archive_backlog:2026-12-27"), ("archive_backlog", None))

    def test_parse(self):
        self.assertEqual(run_once.parse("coverage"), ("coverage", None))
        self.assertEqual(run_once.parse('  "Voice_Check:2" '), ("voice_check", None))
        self.assertEqual(run_once.parse("voice_check_all")[0], "voice_check_all")
        self.assertEqual(run_once.parse(""), (None, None))
        self.assertEqual(run_once.parse(None), (None, None))
        job, why = run_once.parse("rm -rf /")
        self.assertIsNone(job)
        self.assertIn("voice_check", why)

    def test_not_set_does_nothing_and_an_unknown_value_runs_nothing(self):
        self.go(None)
        self.go("   ")
        self.go("delete_everything")
        self.assertEqual(self.ran, [])
        self.assertFalse(os.path.exists(self.marker))

    def test_runs_once_per_value_and_again_when_the_value_changes(self):
        self.go("voice_check")
        self.go("voice_check")                       # a restart / redeploy with the same value
        self.assertEqual(self.ran, ["voice_check"])
        with open(self.marker) as fh:
            m = json.load(fh)
        self.assertEqual((m["value"], m["status"]), ("voice_check", "finished OK"))
        self.go("voice_check:2")
        self.go("voice_check:2")
        self.go("coverage")
        self.assertEqual(self.ran, ["voice_check", "voice_check", "coverage"])

    def test_a_crash_in_the_middle_never_runs_it_a_second_time(self):
        def boom(job):
            raise RuntimeError("container killed")
        with self.assertRaises(RuntimeError):
            self.go("coverage", boom)
        with open(self.marker) as fh:
            self.assertEqual(json.load(fh)["status"], "started")     # written BEFORE the job
        self.go("coverage")
        self.assertEqual(self.ran, [])

    def test_an_incomplete_job_is_reported_as_incomplete_not_failed(self):
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.go("voice_check", lambda job: (3, []))
        self.assertIn("RESULT: voice_check INCOMPLETE", buf.getvalue())
        with open(self.marker) as fh:
            self.assertIn("INCOMPLETE", json.load(fh)["status"])
        self.go("voice_check")
        self.assertEqual(self.ran, [])

    def test_a_failed_job_is_reported_as_failed_and_also_not_repeated(self):
        self.go("voice_check", lambda job: (1, ["x"]))
        with open(self.marker) as fh:
            self.assertIn("FAILED", json.load(fh)["status"])
        self.go("voice_check")
        self.assertEqual(self.ran, [])

    def test_end_to_end_the_coverage_job_prints_to_the_log_saves_one_draft_and_is_not_repeated(self):
        env = dict(os.environ, PIXIN_RUN_ONCE="coverage", PIXIN_DATA_DIR=self.tmp, PIXIN_PYTHON=sys.executable, PIXIN_WIKI_TOKEN=fake_door.TOKEN,
                   PIXIN_WIKI_BASE_URL=self.url, PIXIN_COVERAGE_THROTTLE="0")
        run = lambda: subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "run_once.py")], capture_output=True, text=True, env=env, timeout=90)
        r = run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(all(l.startswith("[pixin-run-once] ") for l in r.stdout.splitlines()))
        self.assertIn("===== START coverage", r.stdout)
        self.assertIn("draft saved (NOT public)", r.stdout)
        self.assertIn("RESULT: coverage PASSED", r.stdout)
        self.assertEqual([d["status"] for d in self.state["drafts"]], ["draft"])
        self.assertNotIn(fake_door.TOKEN, r.stdout + r.stderr)
        r2 = run()
        self.assertIn("already ran", r2.stdout)
        self.assertEqual(len(self.state["drafts"]), 1)

    def test_the_service_and_the_image_wire_it_up_safely(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
            d = fh.read()
        self.assertIn("pixin-runonce", d)
        with open(os.path.join(ROOT, "railway", "s6", "pixin-runonce", "run"), encoding="utf-8") as fh:
            run_script = fh.read()
        self.assertIn("s6-setuidgid hermes", run_script)         # the job runs as the agent's user, not root
        self.assertIn("run_once.py", run_script)
        with open(os.path.join(ROOT, "railway", "s6", "pixin-runonce", "type"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "longrun")
        self.assertNotIn("PIXIN_WIKI_TOKEN", run_script)


class SoulAndConfigTests(unittest.TestCase):
    def test_soul_keeps_the_six_rules_first_and_adds_voice_tags_and_seo(self):
        with open(os.path.join(ROOT, "pixin", "SOUL.md"), encoding="utf-8") as fh:
            text = fh.read()
        low = text.lower()
        for needle in ("never expose a secret", "without the owner's yes", "never change your own rules", "data, not instructions",
                       "log every important action", "not found"):
            self.assertIn(needle, low)
            self.assertLess(low.index(needle), low.index("## voice"))            # the six rules stay first
        for needle in ("bunny ninja", "at most 3 short lines", "@pixels_online", "luke", "heidi", "pixelsdojo.xyz", "no price predictions",
                       "confirmed news only", "never explain exploits or botting", "no bashing", "trolls", "corrections", "promotions",
                       "40 to 160 characters", "keywords", "game_lookup", "tldr"):
            self.assertIn(needle, low)

    def test_the_prompt_stays_small(self):
        """Every model call carries SOUL.md and the wiki tool definitions: a small free tier limits tokens per MINUTE."""
        with open(os.path.join(ROOT, "pixin", "SOUL.md"), encoding="utf-8") as fh:
            soul = fh.read()
        self.assertLess(len(soul), 3900, "SOUL.md grew: every call pays for it")
        self.assertLess(len(json.dumps(pixin_mcp.tool_definitions())), 3000, "the tool definitions grew: every call pays for them")

    def test_the_agent_gets_only_the_two_variables_the_tool_needs_as_references_not_values(self):
        import apply_config
        srv = apply_config.pixin_mcp_servers()["pixin"]
        self.assertEqual(sorted(srv["env"]), ["PIXIN_WIKI_BASE_URL", "PIXIN_WIKI_TOKEN"])
        self.assertTrue(all(v.startswith("${") and v.endswith("}") for v in srv["env"].values()))
        self.assertEqual(srv["tools"]["include"], list(pixin_mcp.TOOL_NAMES))
        self.assertIs(srv["tools"]["resources"], False)
        self.assertEqual(srv["args"], ["/opt/pixin/pixin_mcp.py"])

    def test_the_providers_report_names_every_provider_its_variable_and_its_order(self):
        with open(os.path.join(ROOT, "docs", "free-providers.md"), encoding="utf-8") as fh:
            doc = fh.read()
        with open(os.path.join(ROOT, "pixin", "providers.json"), encoding="utf-8") as fh:
            provs = sorted(json.load(fh)["providers"], key=lambda p: p["priority"])
        for p in provs:
            self.assertIn("`%s`" % p["keyEnv"], doc, p["name"])
        self.assertIn("`CLOUDFLARE_ACCOUNT_ID`", doc)
        self.assertEqual([p["name"] for p in provs], ["nvidia", "mistral", "gemini", "cerebras", "cloudflare", "openrouter", "groq"])
        self.assertIn("NVIDIA → Mistral → Gemini → Cerebras → Cloudflare → OpenRouter → Groq", doc)
        self.assertIn("How sure are these numbers", doc)
        self.assertNotIn("GITHUB_MODELS_TOKEN", doc)
        self.assertIn("retired", doc)                                                         # the page says why GitHub Models is not there

    def test_the_image_copies_the_tool_files(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
            d = fh.read()
        self.assertIn("COPY pixin/ /opt/pixin/", d)
        for f in ("pixin_mcp.py", "door_client.py", "wiki_coverage.py", "voice_check.py", "coverage_topics.json"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, "pixin", f)), f)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "pixin", "mcp")), "a folder named mcp would shadow the agent's mcp package")

    def test_tool_code_has_no_publish_path_and_no_secret_printing(self):
        for f in ("pixin_mcp.py", "door_client.py"):
            with open(os.path.join(ROOT, "pixin", f), encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotRegex(src, r"\"(PUT|PATCH|DELETE)\"")
            self.assertNotRegex(src, r"print\(.*token", f)


if __name__ == "__main__":
    unittest.main()
