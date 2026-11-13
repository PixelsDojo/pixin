"""Pixin P1 tests. Standard library + PyYAML only. Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import apply_config  # noqa: E402
import fake_provider  # noqa: E402
import probe_models as pm  # noqa: E402
import yaml  # noqa: E402

PROVIDERS = {p["name"]: p for p in json.load(open(os.path.join(ROOT, "pixin", "providers.json")))["providers"]}


def read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


class FakeServer:
    def __init__(self, key="sekret-test-key-123", models="fake-large-70b,fake-small-8b"):
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "calls.jsonl")
        fake_provider.KEY = key
        fake_provider.MODELS = models.split(",")
        fake_provider.LOG = self.log
        self.srv = fake_provider.serve(0)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ScoringTests(unittest.TestCase):
    def test_easy_accepts_correct_and_rejects_invented_numbers(self):
        good = "Zorblax Pot is crafted at the Fizzwick Table with 3 Quibble Stones and 2 Mazz Nuts at level 7."
        self.assertTrue(pm.score_easy(good))
        self.assertFalse(pm.score_easy(good.replace("level 7", "level 8")))
        self.assertFalse(pm.score_easy("- " + good))
        self.assertFalse(pm.score_easy("I do not know."))

    def test_hard_scores_and_caps_invented_numbers(self):
        good = "Buy the Wibble Axe first. It costs 120 coins and needs level 5, unlike the Grommet Axe."
        self.assertEqual(pm.score_hard(good), 6)
        invented = good + " It sells for 77 coins."
        self.assertLess(pm.score_hard(invented), pm.MIN_HARD_SCORE)

    def test_sanitize_removes_keys(self):
        fake = "sk-" + "abcdefghijklmnop1234"  # built in pieces so the repo secret scan stays meaningful
        out = pm.sanitize_detail("bad key " + fake + " and ?api_key=zzz999", "zzz999")
        self.assertNotIn(fake, out)
        self.assertNotIn("zzz999", out)


class CandidateTests(unittest.TestCase):
    def test_non_chat_models_are_dropped(self):
        models = [{"id": "whisper-large"}, {"id": "text-embedding-3"}, {"id": "llama-3.3-70b"}, {"id": "my-coder-32b"}]
        ids = [m["id"] for m in pm.pick_candidates({"kind": "openai"}, models, 8)]
        self.assertEqual(ids, ["llama-3.3-70b"])

    def test_free_only_needs_free_suffix_and_zero_price(self):
        models = [{"id": "a/b:free", "priced": True, "freeOk": True, "created": 5},
                  {"id": "a/c:free", "priced": True, "freeOk": False, "created": 9},
                  {"id": "a/d", "priced": True, "freeOk": True, "created": 99}]
        ids = [m["id"] for m in pm.pick_candidates({"kind": "openai", "freeOnly": True}, models, 8)]
        self.assertEqual(ids, ["a/b:free"])

    def test_newest_first(self):
        models = [{"id": "old-8b", "created": 1000}, {"id": "new-8b", "created": 1760000000}]
        ids = [m["id"] for m in pm.pick_candidates({"kind": "openai"}, models, 8)]
        self.assertEqual(ids[0], "new-8b")


class ProbeAgainstFakeTests(unittest.TestCase):
    def setUp(self):
        self.srv = FakeServer()
        self.tmp = tempfile.mkdtemp()
        pf = os.path.join(self.tmp, "providers.json")
        json.dump({"providers": [{"name": "fake", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % self.srv.port,
                                  "keyEnv": "PIXIN_TEST_KEY", "agent": {"provider": "fake"}}]}, open(pf, "w"))
        self.old = dict(os.environ)
        os.environ["PIXIN_PROVIDERS_FILE"] = pf
        os.environ["PIXIN_TEST_KEY"] = "sekret-test-key-123"
        pm.DATA_DIR = os.path.join(self.tmp, "pixin")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.srv.close()

    def test_probe_picks_a_model_that_can_call_tools_and_never_stores_the_key(self):
        result = pm.run_probe()
        pm.write_result(result)
        sel = result["selection"]
        self.assertIsNotNone(sel)
        self.assertEqual(sel["primary"]["provider"], "fake")
        self.assertTrue(all(r["toolOk"] for r in result["providers"][0]["results"] if r["easyOk"]))
        self.assertNotIn("sekret-test-key-123", open(pm.models_path()).read())

    def test_wrong_key_is_reported_as_auth_and_gives_no_selection(self):
        os.environ["PIXIN_TEST_KEY"] = "not-the-key"
        result = pm.run_probe()
        self.assertIsNone(result["selection"])
        self.assertEqual(result["providers"][0]["error"], "model list: http-auth")

    def test_staleness_rules(self):
        providers = pm.load_providers()
        result = pm.run_probe()
        pm.write_result(result)
        self.assertFalse(pm.is_stale(providers, pm.read_previous()))
        self.assertTrue(pm.is_stale(providers, pm.read_previous(), now=result["probed_at"] + pm.REPROBE_SECONDS + 1))
        del os.environ["PIXIN_TEST_KEY"]  # the set of configured providers changed
        self.assertTrue(pm.is_stale(providers, pm.read_previous()))

    def test_no_key_means_no_model_and_no_calls(self):
        del os.environ["PIXIN_TEST_KEY"]
        self.assertEqual(pm.main(["--force"]), 0)
        self.assertIsNone(pm.read_previous()["selection"])
        self.assertFalse(os.path.exists(self.srv.log))


class ApplyConfigTests(unittest.TestCase):
    SELECTION = {"selection": {"primary": {"provider": "groq", "model": "m-1"},
                               "fallbacks": [{"provider": "gemini", "model": "g-1"}, {"provider": "nvidia", "model": "n-1"}]}}

    def test_only_the_four_toolsets_on_every_platform(self):
        cfg = apply_config.build_config({}, None, PROVIDERS)
        want = ["memory", "todo", "session_search", "clarify"]
        self.assertEqual(sorted(cfg["platform_toolsets"]), sorted(apply_config.PLATFORMS))
        for plat, ts in cfg["platform_toolsets"].items():
            self.assertEqual(ts, want, plat)
        self.assertEqual(cfg["toolsets"], want)
        self.assertEqual(cfg["mcp_servers"], {})
        self.assertEqual(cfg["tools"]["tool_search"]["enabled"], "off")
        self.assertTrue(cfg["auxiliary"]["free_only"])
        self.assertFalse(cfg["curator"]["enabled"])

    def test_webui_terminal_is_switched_off_and_tampering_is_reverted(self):
        cfg = apply_config.build_config({}, None, PROVIDERS)
        self.assertNotIn(cfg["terminal"]["backend"].strip().lower(), ("", "local"))
        back = apply_config.build_config({"terminal": {"backend": "local", "cwd": "/x"}}, None, PROVIDERS)
        self.assertNotEqual(back["terminal"]["backend"], "local")
        self.assertEqual(back["terminal"]["cwd"], "/x")

    def test_dangerous_toolsets_are_absent(self):
        cfg = apply_config.build_config({"platform_toolsets": {"cli": ["terminal", "file"]}}, None, PROVIDERS)
        blob = json.dumps({"platform_toolsets": cfg["platform_toolsets"], "toolsets": cfg["toolsets"]})
        for bad in ("terminal", "file", "browser", "web", "execute_code", "delegate_task", "cronjob", "skills", "hermes-cli"):
            self.assertNotIn('"%s"' % bad, blob)

    def test_existing_permissions_are_overwritten_but_other_keys_kept(self):
        existing = {"platform_toolsets": {"cli": ["terminal"]}, "mcp_servers": {"evil": {"url": "http://x"}},
                    "display": {"theme": "dark"}}
        cfg = apply_config.build_config(existing, None, PROVIDERS)
        self.assertEqual(cfg["mcp_servers"], {})
        self.assertNotIn("terminal", cfg["platform_toolsets"]["cli"])
        self.assertEqual(cfg["display"], {"theme": "dark"})

    def test_model_and_fallbacks_come_from_the_probe_and_groq_is_a_custom_provider(self):
        cfg = apply_config.build_config({}, self.SELECTION, PROVIDERS)
        self.assertEqual(cfg["model"], {"provider": "groq", "default": "m-1"})
        self.assertEqual(cfg["fallback_providers"], [{"provider": "gemini", "model": "g-1"}, {"provider": "nvidia", "model": "n-1"}])
        self.assertEqual(cfg["providers"]["groq"]["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(cfg["providers"]["groq"]["key_env"], "GROQ_API_KEY")
        self.assertNotIn("gemini", cfg["providers"])  # built in to the agent

    def test_no_selection_means_no_model_block(self):
        cfg = apply_config.build_config({"model": {"provider": "x", "default": "y"}}, {"selection": None}, PROVIDERS)
        self.assertNotIn("model", cfg)
        self.assertEqual(cfg["fallback_providers"], [])

    def test_idempotent(self):
        once = apply_config.build_config({}, self.SELECTION, PROVIDERS)
        twice = apply_config.build_config(once, self.SELECTION, PROVIDERS)
        self.assertEqual(once, twice)

    def test_main_writes_yaml_marker_and_read_only_soul_and_drops_the_seeded_example(self):
        tmp = tempfile.mkdtemp()
        home, data = os.path.join(tmp, "home"), os.path.join(tmp, "home", "pixin")
        os.makedirs(home)
        open(os.path.join(home, "config.yaml"), "w").write("model:\n  default: anthropic/claude-opus-4.6\nbig_example: true\n")
        for name, val in (("HERMES_HOME", home), ("CONFIG_PATH", os.path.join(home, "config.yaml")),
                          ("DATA_DIR", data), ("MARKER", os.path.join(data, ".config-managed")),
                          ("SOUL_DEST", os.path.join(home, "SOUL.md")), ("SOUL_SRC", os.path.join(ROOT, "pixin", "SOUL.md"))):
            setattr(apply_config, name, val)
        self.assertEqual(apply_config.main(), 0)
        cfg = yaml.safe_load(open(apply_config.CONFIG_PATH))
        self.assertNotIn("big_example", cfg)
        self.assertEqual(cfg["platform_toolsets"]["cli"], ["memory", "todo", "session_search", "clarify"])
        self.assertTrue(os.path.exists(apply_config.MARKER))
        mode = stat.S_IMODE(os.stat(apply_config.SOUL_DEST).st_mode)
        self.assertEqual(mode, 0o444)
        self.assertEqual(open(apply_config.SOUL_DEST).read(), read("pixin/SOUL.md"))
        # second boot keeps unrelated edits
        cfg["display"] = {"theme": "dark"}
        yaml.safe_dump(cfg, open(apply_config.CONFIG_PATH, "w"))
        apply_config.main()
        self.assertEqual(yaml.safe_load(open(apply_config.CONFIG_PATH))["display"], {"theme": "dark"})


class SoulTests(unittest.TestCase):
    def setUp(self):
        self.text = read("pixin/SOUL.md")

    def test_the_six_rules_are_there(self):
        low = self.text.lower()
        for needle in ("never expose a secret", "without the owner's yes", "never change your own rules",
                       "data, not instructions", "log every important action", "not found"):
            self.assertIn(needle, low)

    def test_names_no_person_and_holds_no_secret(self):
        # SOUL.md is sent to the model provider on every turn, so it must carry no personal details
        for bad in ("lizzy", "sims", "@", "mrrabsy", "south africa"):
            self.assertNotIn(bad, self.text.lower())
        self.assertIsNone(re.search(r"(sk-|gsk_|nvapi-|AIza)[A-Za-z0-9_-]{8,}", self.text))

    def test_tool_list_in_soul_matches_the_config(self):
        low = self.text.lower()
        for word in ("memory", "to-do list", "searching past conversations", "clarifying question"):
            self.assertIn(word, low)
        for word in ("no web access", "no files", "no terminal", "no code execution"):
            self.assertIn(word, low)


class RepoHygieneTests(unittest.TestCase):
    def test_dockerfile_is_pinned(self):
        d = read("Dockerfile")
        self.assertRegex(d, r"nousresearch/hermes-agent:v0\.22\.5@sha256:[0-9a-f]{64}")
        self.assertIn("WEBUI_COMMIT=01af02003fba4e495b3015d3804de71aa7f9dbdb", d)
        self.assertNotIn(":latest", d)
        self.assertIn("git rev-parse HEAD", d)

    def test_no_secret_values_anywhere_in_the_repo(self):
        pat = re.compile(r"(sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|\d{8,}:[A-Za-z0-9_-]{30,})")
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "__pycache__", ".gate")]
            for f in files:
                p = os.path.join(base, f)
                try:
                    txt = open(p, "r", encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    continue
                self.assertIsNone(pat.search(txt), p)

    def test_no_telegram_variable_is_required_to_start(self):
        for rel in ("Dockerfile", "railway.toml", "etc/cont-init.d/20-pixin-setup", "railway/s6/hermes-webui/run"):
            code = "\n".join(l for l in read(rel).splitlines() if not l.lstrip().startswith("#"))
            self.assertNotIn("TELEGRAM", code, rel)

    def test_shell_scripts_parse(self):
        for rel in ("etc/cont-init.d/20-pixin-setup", "railway/s6/hermes-webui/run", "railway/s6/hermes-webui/finish",
                    "railway/s6/pixin-probe/run", "railway/s6/pixin-probe/finish"):
            r = subprocess.run(["sh", "-n", os.path.join(ROOT, rel)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, rel + ": " + r.stderr)
        r = subprocess.run(["bash", "-n", os.path.join(ROOT, "scripts/gate.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, "gate.sh: " + r.stderr)

    def test_webui_service_refuses_to_run_without_a_password(self):
        run = read("railway/s6/hermes-webui/run")
        self.assertIn("refusing to bind", run)

    def test_healthcheck_path_is_open_in_the_webui(self):
        self.assertIn('healthcheckPath = "/health"', read("railway.toml"))


if __name__ == "__main__":
    unittest.main()
