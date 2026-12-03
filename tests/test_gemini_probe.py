"""Gemini is never called and never listed in a chain, even when GEMINI_API_KEY is set and models.json still names it."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import chain_report  # noqa: E402
import probe_models as pm  # noqa: E402
import test_pixin as TP  # noqa: E402


STALE = {
    "probe_version": 6,
    "probed_at": 1,
    "configured": ["nvidia", "gemini"],
    "providers": [
        {"name": "nvidia", "kind": "openai", "results": [{"model": "nemo", "tier": 0, "easyOk": True}], "keyState": "ok"},
        {"name": "gemini", "kind": "gemini", "results": [
            {"model": "gemini-3.5-flash-lite", "tier": 0, "easyOk": True, "realTested": True, "realOk": True, "realMs": 900}],
         "keyState": "ok", "calls": 3},
    ],
    "selection": {
        "primary": {"provider": "nvidia", "model": "nemo", "tier": "strong"},
        "fallbacks": [{"provider": "gemini", "model": "gemini-3.5-flash-lite", "tier": "strong"}],
        "roles": {
            "chat": [{"provider": "nvidia", "model": "nemo"}, {"provider": "gemini", "model": "gemini-3.5-flash-lite"}],
            "writer": [{"provider": "gemini", "model": "gemini-3.5-flash-lite"}, {"provider": "nvidia", "model": "nemo"}],
            "checker": [{"provider": "nvidia", "model": "nemo"}],
            "reader": [{"provider": "gemini", "model": "gemini-3.5-flash-lite"}, {"provider": "nvidia", "model": "nemo"}],
        },
    },
}


class ProbeSkipsGemini(TP.ProbeEnv):
    def test_the_probe_makes_no_call_when_the_gemini_key_is_set(self):
        gem = self.add("gemini", kind="gemini", models=["gemini-3.5-flash-lite"], entry_extra={"use": False})
        self.add("nvidia", models=["nemo-70b"])
        self.finish_setup()
        os.environ["GEMINI_API_KEY"] = os.environ["PIXINTEST_GEMINI"]
        res = pm.run_probe()
        self.assertEqual(self.calls(gem), 0)
        gemini = [st for st in res["providers"] if st["name"] == "gemini"][0]
        self.assertEqual(gemini["calls"], 0)
        self.assertEqual(gemini["results"], [])
        self.assertEqual(gemini["keyState"], "unused")
        chain = [res["selection"]["primary"]["provider"]] + [f["provider"] for f in res["selection"]["fallbacks"]]
        self.assertEqual(chain[0], "nvidia")
        self.assertNotIn("gemini", chain)
        roles = res["selection"].get("roles") or {}
        for role, lst in roles.items():
            if isinstance(lst, list):
                self.assertNotIn("gemini", [e.get("provider") for e in lst], role)

    def test_probe_provider_returns_before_any_network_call(self):
        os.environ["GEMINI_API_KEY"] = "gemini-test-key-not-printed"
        st = pm.probe_provider({"name": "gemini", "kind": "gemini", "baseUrl": "http://127.0.0.1:9", "keyEnv": "GEMINI_API_KEY"}, None)
        self.assertEqual((st["keyState"], st["calls"], st["results"]), ("unused", 0, []))
        self.assertNotIn(os.environ["GEMINI_API_KEY"], json.dumps(st))


class StaleModelsFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = pm.DATA_DIR
        pm.DATA_DIR = os.path.join(self.tmp, "pixin")
        os.makedirs(pm.DATA_DIR)

    def tearDown(self):
        pm.DATA_DIR = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_saved_models_json_loses_gemini_on_load_and_the_file_is_rewritten(self):
        pm.write_result(STALE)
        loaded = pm.read_previous()
        chain = [loaded["selection"]["primary"]["provider"]] + [e["provider"] for e in loaded["selection"]["fallbacks"]]
        self.assertEqual(chain, ["nvidia"])
        self.assertNotIn("gemini", loaded["configured"])
        for role in ("chat", "writer", "reader"):
            self.assertNotIn("gemini", [e["provider"] for e in loaded["selection"]["roles"][role]], role)
        gemini = [st for st in loaded["providers"] if st["name"] == "gemini"][0]
        self.assertEqual(gemini["results"], [])
        self.assertEqual(gemini["keyState"], "unused")
        with open(pm.models_path(), encoding="utf-8") as fh:
            disk = json.load(fh)
        disk_chain = [disk["selection"]["primary"]["provider"]] + [e["provider"] for e in disk["selection"]["fallbacks"]]
        self.assertEqual(disk_chain, ["nvidia"])
        self.assertFalse(any(e.get("provider") == "gemini" for role in disk["selection"]["roles"].values() if isinstance(role, list) for e in role))

    def test_the_chain_log_does_not_list_gemini_in_any_chain(self):
        cleaned, changed = pm.without_gemini(STALE)
        self.assertTrue(changed)
        providers = [
            {"name": "gemini", "kind": "gemini", "baseUrl": "http://gemini.example", "keyEnv": "GEMINI_API_KEY", "use": False},
            {"name": "nvidia", "kind": "openai", "baseUrl": "http://nvidia.example", "keyEnv": "NVIDIA_API_KEY"},
        ]
        text = "\n".join(chain_report.lines(STALE, providers, now=time.time(), ledger={"gemini": 3, "nvidia": 1}, budgets={"gemini": 15, "nvidia": 15}))
        self.assertIn("OUT gemini: not used (the key stays set and is never called)", text)
        self.assertNotIn("IN  gemini", text)
        self.assertNotIn("gemini-3.5-flash-lite", text)
        self.assertNotIn("probe calls today 3/15", text)
        for label in ("CHAT", "WRITER", "AMA READER"):
            for line in text.splitlines():
                if line.startswith("[pixin-chain] " + label):
                    self.assertNotIn("gemini", line, line)
        self.assertIn("nvidia/nemo", text)
        self.assertEqual(cleaned["selection"]["roles"]["writer"][0]["provider"], "nvidia")


if __name__ == "__main__":
    unittest.main()
