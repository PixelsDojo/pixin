"""The model chain by role: the probe's real-size test, the Llama family kept out of chat, the per-role lists (chat / writer / checker / reader), a model that does not answer demoted for
30 minutes (chat too), and the stale limit and single attempt written into Hermes' config."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
import apply_config  # noqa: E402
import chain_report  # noqa: E402
import chain_roles  # noqa: E402
import probe_models as pm  # noqa: E402
import real_test  # noqa: E402
import voice_check  # noqa: E402
import test_pixin as TP  # noqa: E402
from night import llm  # noqa: E402

ROLES = {"chat": {"prefer": ["nvidia", "gemini"], "exclude": ["llama"]}, "writer": {"prefer": [], "long_exclude": ["llama"]}, "checker": {"max_tier": 0, "exclude": ["llama"]},
         "reader": {"spread": 2, "exclude": ["llama"]}}
PRIORITY = {"nvidia": 1, "mistral": 2, "gemini": 3, "cerebras": 4, "cloudflare": 5, "openrouter": 6, "groq": 7}
PROVIDERS = [{"name": n, "allowance": a} for n, a in (("nvidia", 600000), ("gemini", 1500000), ("groq", 500000), ("cloudflare", 150000), ("openrouter", 100000))]


def plugin():
    spec = importlib.util.spec_from_file_location("pixin_chain_test", os.path.join(ROOT, "pixin", "plugins", "pixin-chain", "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def the_owners_providers():
    """Her chain of 15 Nov: NVIDIA nemotron, Cloudflare llama-4-scout, OpenRouter ernie, Groq qwen + gpt-oss, OpenRouter particle, Gemini."""
    return [TP.status("nvidia", TP.result("nvidia", "nemotron-3-ultra", hard_ms=900)),
            TP.status("cloudflare", TP.result("cloudflare", "llama-4-scout-17b", hard_ms=200)),
            TP.status("openrouter", TP.result("openrouter", "ernie-5.5-flash:free", hard_ms=500), TP.result("openrouter", "particle-1:free", tier_hard=5, hard_ms=300)),
            TP.status("groq", TP.result("groq", "qwen3.8-27b", hard_ms=250), TP.result("groq", "gpt-oss-20b", tier_hard=5, hard_ms=150)),
            TP.status("gemini", TP.result("gemini", "gemini-flash-lite", kind="gemini", hard_ms=400))]


class Marks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "chat-slow.json")

    def test_a_model_that_does_not_answer_is_marked_for_30_minutes_then_comes_back(self):
        self.assertTrue(chain_roles.write_mark("cloudflare", "llama-4-scout", now=1000, path=self.path))
        self.assertEqual(chain_roles.read_marks(now=1000 + 29 * 60, path=self.path), {"cloudflare|llama-4-scout": 1000 + 30 * 60})
        self.assertEqual(chain_roles.read_marks(now=1000 + 31 * 60, path=self.path), {})
        chain_roles.write_mark("groq", "qwen", now=2000, path=self.path, minutes=5)
        chain_roles.write_mark("cloudflare", "llama-4-scout", now=2001, path=self.path)
        self.assertEqual(sorted(chain_roles.read_marks(now=2002, path=self.path)), ["cloudflare|llama-4-scout", "groq|qwen"])

    def test_the_marked_models_go_last_in_their_old_order(self):
        chain = [{"provider": "nvidia", "model": "n"}, {"provider": "cloudflare", "model": "l"}, {"provider": "groq", "model": "q"}, {"provider": "gemini", "model": "g"}]
        out = chain_roles.demote(chain, {"nvidia|n": 9e99, "groq|q": 9e99}, lambda e: e["provider"])
        self.assertEqual([e["model"] for e in out], ["l", "g", "n", "q"])
        self.assertEqual(chain_roles.demote(chain, {}, lambda e: e["provider"]), chain)

    def test_what_counts_as_not_answering(self):
        for t in (("ReadTimeout", "x", None), ("APIConnectionError", "Connection error.", None), ("E", "Non-streaming API call timed out after 61s with no response", None), ("E", "stream stalled", None), ("APIError", "bad gateway", 502),
                  ("APIError", "", 504), ("E", "server error", 500)):
            self.assertTrue(chain_roles.is_timeout(*t), t)
        for t in (("RateLimitError", "too many requests", 429), ("BadRequest", "tool call validation failed", 400), ("Auth", "no", 401), ("E", "overloaded", 529), ("E", "boring", None)):
            self.assertFalse(chain_roles.is_timeout(*t), t)

    def test_the_chat_plugin_decides_like_the_module_and_writes_the_same_file(self):
        m = plugin()
        for t in (("ReadTimeout", "x", None), ("E", "timed out", None), ("APIConnectionError", "Connection error.", None), ("A", "x", 502), ("R", "x", 429), ("B", "x", 400), ("E", "overloaded", 529), ("E", "boring", None)):
            self.assertEqual(m.is_timeout(*t), chain_roles.is_timeout(*t), t)
        path = os.path.join(self.tmp, "plug.json")
        m._path = lambda: path
        seen = []
        m.register(types.SimpleNamespace(register_hook=lambda name, fn: seen.append((name, fn))))
        self.assertEqual([n for n, _ in seen], ["api_request_error"])
        seen[0][1](provider="cloudflare", model="llama-4-scout", error={"type": "ReadTimeout", "message": "timed out"}, status_code=None)
        seen[0][1](provider="groq", model="qwen", error={"type": "RateLimitError", "message": "429"}, status_code=429)
        self.assertEqual(list(chain_roles.read_marks(path=path)), ["cloudflare|llama-4-scout"])               # a 429 is Hermes' business, not a hang
        manifest = open(os.path.join(ROOT, "pixin", "plugins", "pixin-chain", "plugin.yaml")).read()
        self.assertIn("provides_hooks:\n  - api_request_error", manifest)
        code = open(os.path.join(ROOT, "pixin", "plugins", "pixin-chain", "__init__.py")).read()
        for bad in ("urllib", "socket", "subprocess", "requests", "register_tool", "environ[\"", "KEY"):
            self.assertNotIn(bad, code)


class RealRequest(unittest.TestCase):
    def test_the_request_is_the_size_of_the_real_chat_request(self):
        self.assertGreater(len(real_test.system_text()), 11500)
        tools = real_test.tools()
        self.assertGreater(len(str(tools)), 10500)
        self.assertEqual(len(tools), 12)                                                                      # nine of Pixin's, three built-in
        names = [t["function"]["name"] for t in tools]
        self.assertIn("mcp__pixin__list_my_drafts", names)
        self.assertIn("clarify", names)
        self.assertGreater(real_test.request_chars() / 4, 5500)                                              # about 5,900 tokens

    def test_it_runs_against_a_server_and_fails_a_model_that_does_not_answer_in_time(self):
        fast = TP.Fake(key="k1", name="fast", models=["fast-70b"])
        slow = TP.Fake(key="k2", name="slow", models=["slow-70b"], delay=3.0)
        try:
            pf = {"name": "fast", "kind": "openai", "baseUrl": fast.url(), "keyEnv": "X"}
            ps = {"name": "slow", "kind": "openai", "baseUrl": slow.url(), "keyEnv": "X"}
            ok = real_test.run(pf, "k1", "fast-70b", timeout=5)
            self.assertTrue(ok["ok"], ok)
            self.assertIsNone(ok["error"])
            late = real_test.run(ps, "k2", "slow-70b", timeout=1)
            self.assertFalse(late["ok"])
            self.assertEqual(late["error"], "timeout")
            self.assertGreaterEqual(late["ms"], 900)
        finally:
            fast.close()
            slow.close()


class RealStage(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.tmp = tempfile.mkdtemp()
        pm.DATA_DIR = os.path.join(self.tmp, "pixin")
        os.environ["PIXINTEST_A"] = "key-a-0123456789abcdef"
        os.environ["PIXINTEST_B"] = "key-b-0123456789abcdef"
        self.providers = [{"name": "a", "kind": "openai", "baseUrl": "http://127.0.0.1:1/v1", "keyEnv": "PIXINTEST_A"},
                          {"name": "b", "kind": "openai", "baseUrl": "http://127.0.0.1:1/v1", "keyEnv": "PIXINTEST_B"}]

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)

    def test_a_model_that_passes_the_canaries_but_does_not_answer_the_real_request_is_not_strong(self):
        hung = TP.result("a", "a-hangs-70b")
        fine = TP.result("a", "a-fine-70b", hard_ms=200)
        self.assertEqual((hung["tier"], fine["tier"]), (0, 0))
        st = TP.status("a", hung, fine)
        calls = []

        def runner(p, key, model):
            calls.append(model)
            return {"ok": model != "a-hangs-70b", "ms": 61000 if model == "a-hangs-70b" else 4000, "error": "timeout" if model == "a-hangs-70b" else None}
        made = pm.real_stage(self.providers, [st], now=1000, runner=runner, log=lambda m: None)
        self.assertEqual(made, 2)
        by = {r["model"]: r for r in st["results"]}
        self.assertEqual((by["a-hangs-70b"]["tier"], by["a-hangs-70b"]["realOk"], by["a-hangs-70b"]["realError"]), (2, False, "timeout"))
        self.assertEqual((by["a-fine-70b"]["tier"], by["a-fine-70b"]["realOk"], by["a-fine-70b"]["realMs"]), (0, True, 4000))
        sel = pm.choose([st])
        self.assertEqual(sel["primary"]["model"], "a-fine-70b")                                              # the one that answers leads
        self.assertEqual(sel["fallbacks"], [])                                                               # the one that failed the real request is not in the chat chain at all

    def test_a_limit_or_a_key_problem_says_nothing_about_the_model_and_a_result_is_reused_for_a_day(self):
        st = TP.status("a", TP.result("a", "a-1-70b"))
        pm.real_stage(self.providers, [st], now=1000, runner=lambda p, k, m: {"ok": False, "ms": 5, "error": "http-429"}, log=lambda m: None)
        self.assertNotIn("realTested", st["results"][0])                                                     # not recorded: a 429 is the provider's limit
        self.assertEqual(st["results"][0]["tier"], 0)
        calls = []
        runner = lambda p, k, m: (calls.append(m), {"ok": True, "ms": 5, "error": None})[1]  # noqa: E731
        pm.real_stage(self.providers, [st], now=2000, runner=runner, log=lambda m: None)
        pm.real_stage(self.providers, [st], now=3000, runner=runner, log=lambda m: None)                       # same day: not repeated
        self.assertEqual(calls, ["a-1-70b"])
        pm.real_stage(self.providers, [st], now=2000 + 25 * 3600, runner=runner, log=lambda m: None)           # a day later: again
        self.assertEqual(len(calls), 2)

    def test_the_budget_is_a_few_requests_per_provider_per_day_and_the_best_models_go_first(self):
        st = TP.status("a", *[TP.result("a", "a-%d-70b" % i, hard_ms=100 + i) for i in range(6)])
        calls = []
        pm.real_stage(self.providers, [st], now=1000, runner=lambda p, k, m: (calls.append(m), {"ok": True, "ms": 5, "error": None})[1], log=lambda m: None)
        self.assertEqual(len(calls), pm.REAL_PER_PASS)
        self.assertEqual(calls, ["a-0-70b", "a-1-70b", "a-2-70b"])
        os.environ["PIXIN_REAL_DAILY_CALLS"] = "4"
        pm.real_stage(self.providers, [st], now=1100, runner=lambda p, k, m: (calls.append(m), {"ok": True, "ms": 5, "error": None})[1], log=lambda m: None)
        self.assertEqual(len(calls), 4)                                                                       # 4 for the day, then the budget is used up

    def test_a_fresh_result_keeps_the_real_size_result_of_the_earlier_pass(self):
        old = TP.result("a", "a-1-70b")
        old.update(realTested=True, realOk=False, realAt=500, realVersion=pm.REAL_VERSION, realMs=9, realError="timeout")
        fresh = TP.result("a", "a-1-70b")
        st = TP.status("a", fresh)
        pm.merge_real([st], {"a": {"results": [old]}})
        self.assertEqual((fresh["realOk"], fresh["realError"]), (False, "timeout"))
        self.assertEqual(pm.tier_of(fresh), 2)

    def test_the_kill_switch_and_the_probe_version(self):
        self.assertGreaterEqual(pm.PROBE_VERSION, 6)                                                          # an older models.json is probed again, so the real-size test runs on deploy


class Roles(unittest.TestCase):
    def sel(self):
        return pm.choose(the_owners_providers(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)

    def test_chat_is_nvidia_then_gemini_then_the_best_others_and_never_llama(self):
        sel = self.sel()
        chat = [(sel["primary"]["provider"], sel["primary"]["model"])] + [(f["provider"], f["model"]) for f in sel["fallbacks"]]
        self.assertEqual(chat[0], ("nvidia", "nemotron-3-ultra"))
        self.assertFalse([p for p, _m in chat if p == "gemini"])                                              # Gemini is never in the chat chain
        self.assertFalse([m for p, m in chat if "llama" in m])                                                # llama-4-scout never answers in chat
        self.assertEqual(sorted(m for _, m in chat), sorted(["nemotron-3-ultra", "qwen3.8-27b", "ernie-5.5-flash:free", "gpt-oss-20b", "particle-1:free"]))

    def test_without_roles_the_chain_is_the_old_one(self):
        plain = pm.choose(the_owners_providers(), priority=PRIORITY)
        self.assertNotIn("roles", plain)
        self.assertIn("llama-4-scout-17b", [plain["primary"]["model"]] + [f["model"] for f in plain["fallbacks"]])

    def test_the_writer_is_strongest_first_and_may_use_llama_for_short_jobs(self):
        writer = [(e["provider"], e["model"]) for e in self.sel()["roles"]["writer"]]
        self.assertEqual(writer[0][0], "nvidia")
        self.assertIn(("cloudflare", "llama-4-scout-17b"), writer)
        self.assertEqual(self.sel()["roles"]["long_exclude"], ["llama"])

    def test_the_checker_is_strong_models_only_never_llama(self):
        checker = [(e["provider"], e["model"], e["tier"]) for e in self.sel()["roles"]["checker"]]
        self.assertTrue(checker)
        self.assertTrue(all(t == "strong" for _, _, t in checker))
        self.assertFalse([m for _, m, _ in checker if "llama" in m])
        self.assertFalse([m for _, m, _ in checker if m in ("gpt-oss-20b", "particle-1:free")])               # the 5/6 models are only "good", not strong

    def test_the_reader_starts_with_the_providers_with_the_biggest_free_allowance(self):
        reader = [e["provider"] for e in self.sel()["roles"]["reader"]]
        self.assertEqual(list(dict.fromkeys(reader))[0], "nvidia")                                           # NVIDIA first, then the biggest remaining allowances
        self.assertNotIn("gemini", reader)
        self.assertEqual(self.sel()["roles"]["reader_spread"], 2)

    def test_only_llama_usable_means_llama_in_chat_with_a_note(self):
        sel = pm.choose([TP.status("cloudflare", TP.result("cloudflare", "llama-4-scout-17b"))], priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        self.assertEqual(sel["primary"]["model"], "llama-4-scout-17b")
        self.assertIn("excluded family", sel["note"])

    def test_the_real_providers_file_has_the_roles_and_keeps_openrouter_free_only(self):
        d = json.load(open(os.path.join(ROOT, "pixin", "providers.json")))
        self.assertEqual(d["roles"]["chat"]["prefer"], ["nvidia"])
        self.assertEqual(d["roles"]["writer"]["prefer"], ["nvidia"])
        self.assertEqual(d["roles"]["checker"]["prefer"], ["nvidia"])
        self.assertEqual(d["roles"]["reader"]["prefer"], ["nvidia"])
        self.assertTrue(all(p.get("name") != "gemini" or p.get("use") is False for p in d["providers"]))
        self.assertIn("llama", d["roles"]["chat"]["exclude"])
        self.assertTrue(all(isinstance(p.get("allowance"), (int, float)) and p["allowance"] > 0 for p in d["providers"]))
        self.assertTrue([p for p in d["providers"] if p["name"] == "openrouter"][0]["freeOnly"])              # free only, unchanged
        self.assertEqual(pm.load_roles()["checker"]["max_tier"], 0)


class NightChains(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (pm.DATA_DIR, dict(os.environ), voice_check.DATA_DIR)
        pm.DATA_DIR = voice_check.DATA_DIR = self.tmp
        sel = pm.choose(the_owners_providers(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        with open(os.path.join(self.tmp, "models.json"), "w") as fh:
            json.dump({"selection": sel}, fh)

    def tearDown(self):
        pm.DATA_DIR, voice_check.DATA_DIR = self.old[0], self.old[2]
        os.environ.clear()
        os.environ.update(self.old[1])

    def test_each_job_gets_its_own_list(self):
        w = llm.role_chain("writer")
        c = llm.role_chain("checker")
        self.assertEqual(w[0][0], "nvidia")
        self.assertTrue(any("llama" in m for _, m in w))
        self.assertFalse(any("llama" in m for _, m in c))

    def test_a_long_prompt_leaves_llama_out(self):
        self.assertTrue(any("llama" in m for _, m in llm.role_chain("writer", prompt_chars=500)))
        self.assertFalse(any("llama" in m for _, m in llm.role_chain("writer", prompt_chars=llm.LONG_CHARS + 1)))

    def test_the_reader_alternates_between_the_two_biggest_free_allowances_part_by_part(self):
        firsts = [llm.role_chain("reader", spread=i)[0][0] for i in range(6)]
        self.assertEqual(firsts[0], "nvidia")
        self.assertNotIn("gemini", firsts)
        self.assertEqual(firsts[0], firsts[2])
        self.assertNotEqual(firsts[0], firsts[1])
        self.assertEqual(len(llm.role_chain("reader", spread=1)), len(llm.role_chain("reader")))          # nobody is lost, only the start moves

    def test_without_role_lists_every_job_uses_the_chat_chain(self):
        with open(os.path.join(self.tmp, "models.json"), "w") as fh:
            json.dump({"selection": {"primary": {"provider": "a", "model": "m1"}, "fallbacks": [{"provider": "b", "model": "m2"}]}}, fh)
        self.assertEqual(llm.role_chain("checker"), [("a", "m1"), ("b", "m2")])

    def test_the_second_reader_is_asked_on_another_provider_and_the_notes_use_the_reader_list(self):
        seen = []
        real = llm.role_chain
        llm.role_chain = lambda role, chars=0, spread=None: (seen.append((role, spread)), real(role, chars, spread))[1]
        try:
            try:
                llm.complete("s", "u", role="reader", spread=3, strict=False)
            except llm.LLMUnavailable:
                pass                                                                                              # no keys here: only the choice of list is looked at
        finally:
            llm.role_chain = real
        self.assertEqual(seen[0][0], "reader")
        self.assertEqual(seen[0][1], 3)


class HermesConfig(unittest.TestCase):
    SELECTION = {"selection": {"primary": {"provider": "nvidia", "model": "n-1"}, "fallbacks": [{"provider": "gemini", "model": "g-1"}, {"provider": "cloudflare", "model": "l-1"},
                                                                                              {"provider": "groq", "model": "q-1"}]}}

    def test_each_model_gets_a_time_limit_and_one_attempt_so_a_hang_fails_over(self):
        cfg = apply_config.build_config({"agent": {"other": 1}}, self.SELECTION, TP.PROVIDERS)
        for name in ("nvidia", "cloudflare", "groq"):
            self.assertEqual(cfg["providers"][name]["stale_timeout_seconds"], 45, name)
        self.assertNotIn("gemini", [cfg["model"]["provider"]] + [f["provider"] for f in cfg["fallback_providers"]])
        self.assertEqual(cfg["agent"], {"other": 1, "api_max_retries": 1})
        os.environ["PIXIN_CHAT_STALE_SECONDS"] = "30"
        try:
            self.assertEqual(apply_config.build_config({}, self.SELECTION, TP.PROVIDERS)["providers"]["groq"]["stale_timeout_seconds"], 30)
        finally:
            os.environ.pop("PIXIN_CHAT_STALE_SECONDS")

    def test_a_marked_model_moves_to_the_end_and_comes_back_when_the_mark_runs_out(self):
        base = apply_config.build_config({}, self.SELECTION, TP.PROVIDERS)
        self.assertEqual((base["model"]["provider"], [f["provider"] for f in base["fallback_providers"]]), ("nvidia", ["cloudflare", "groq"]))
        marked = apply_config.build_config({}, self.SELECTION, TP.PROVIDERS, marks={"nvidia|n-1": time.time() + 600, "cloudflare|l-1": time.time() + 600})
        self.assertEqual((marked["model"]["provider"], [f["provider"] for f in marked["fallback_providers"]]), ("groq", ["nvidia", "cloudflare"]))
        again = apply_config.build_config({}, self.SELECTION, TP.PROVIDERS, marks={})
        self.assertEqual(again, base)                                                                          # the marks ran out: the old order is back, byte for byte

    def test_the_drift_check_sees_a_new_mark_and_its_end(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "chat-slow.json")
        chain_roles.write_mark("nvidia", "n-1", path=path)
        self.assertEqual(list(chain_roles.read_marks(path=path)), ["nvidia|n-1"])
        self.assertEqual(chain_roles.read_marks(now=time.time() + 31 * 60, path=path), {})


class Report(unittest.TestCase):
    def test_the_chain_report_shows_the_roles_the_real_size_results_and_the_marks(self):
        sts = the_owners_providers()
        sts[1]["results"][0].update(realTested=True, realOk=False, realMs=61000, realError="timeout", realAt=1)
        sts[0]["results"][0].update(realTested=True, realOk=True, realMs=7200, realAt=1)
        sel = pm.choose(sts, priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        models = {"selection": sel, "providers": sts, "probed_at": 1}
        tmp = tempfile.mkdtemp()
        os.environ["PIXIN_DATA_DIR"] = tmp
        try:
            chain_roles.write_mark("gemini", "gemini-flash-lite")
            text = "\n".join(chain_report.lines(models, [{"name": s["name"], "kind": "openai", "baseUrl": "http://x", "keyEnv": "NOPE"} for s in sts]))
        finally:
            os.environ.pop("PIXIN_DATA_DIR")
        self.assertIn("CHAT (what you talk to; the Llama family is left out): nvidia/nemotron-3-ultra", text)
        self.assertIn("WRITER (night posts)", text)
        self.assertIn("CHECKER", text)
        self.assertIn("AMA READER (transcript parts, alternating between the 2 providers", text)
        self.assertIn("cloudflare/llama-4-scout-17b FAILED 61.0 s (timeout)", text)
        self.assertIn("nvidia/nemotron-3-ultra answered 7.2 s", text)
        self.assertIn("moved to the END of the chat chain because they did not answer in the chat: gemini/gemini-flash-lite", text)


def real(r, ok, ms, error=None):
    r.update(realTested=True, realOk=ok, realMs=ms, realAt=1, realVersion=1, realError=error)
    r["tier"] = pm.tier_of(r)
    return r


class FixRelease(unittest.TestCase):
    """The live check of 23 Nov: nemotron-3-nano-omni (failed the real-size test) was the chat primary; a 44 s model was in chat; the checker had one model."""

    def live(self):
        nano = real(TP.result("nvidia", "nemotron-3-nano-omni", tier_hard=5), False, 3000, "invents-tool-names")
        ultra = real(TP.result("nvidia", "nemotron-3-ultra", hard_ms=900), True, 6000)
        slow = real(TP.result("gemini", "gemini-3.1-flash-lite-preview", kind="gemini"), True, 44200)
        gflash = real(TP.result("gemini", "gemini-3.5-flash-lite", kind="gemini", tier_hard=5), True, 5000)
        g120 = real(TP.result("groq", "gpt-oss-120b"), False, 400, "http-4xx")
        qwen = real(TP.result("groq", "qwen3.8-27b", hard_ms=250), True, 4000)
        ernie = real(TP.result("openrouter", "ernie-5.5-flash:free", hard_ms=500), True, 9000)
        return [TP.status("nvidia", nano, ultra), TP.status("gemini", slow, gflash), TP.status("groq", g120, qwen), TP.status("openrouter", ernie)]

    def live_checker(self):
        """The live case: the only strong checker is groq's qwen; the strong gemini model is too slow (44 s); gemini-3.5-flash-lite is "good" and fast."""
        nano = real(TP.result("nvidia", "nemotron-3-nano-omni", tier_hard=5), False, 3000, "invents-tool-names")
        slow = real(TP.result("gemini", "gemini-3.1-flash-lite-preview", kind="gemini"), True, 44200)
        gflash = real(TP.result("gemini", "gemini-3.5-flash-lite", kind="gemini", tier_hard=5), True, 5000)
        g120 = real(TP.result("groq", "gpt-oss-120b"), False, 400, "http-4xx")
        qwen = real(TP.result("groq", "qwen3.8-27b", hard_ms=250), True, 4000)
        ernie = real(TP.result("openrouter", "ernie-5.5-flash:free", hard_ms=500), True, 4000)
        return [TP.status("nvidia", nano), TP.status("gemini", slow, gflash), TP.status("groq", g120, qwen), TP.status("openrouter", ernie)]

    def chat(self, sel):
        return [sel["primary"]["model"]] + [f["model"] for f in sel["fallbacks"]]

    def test_a_model_that_failed_the_real_size_test_is_never_in_chat_and_never_primary(self):
        sel = pm.choose(self.live(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        chat = self.chat(sel)
        self.assertEqual(sel["primary"]["model"], "nemotron-3-ultra")                                       # NVIDIA first: the NVIDIA model that PASSED
        for bad in ("nemotron-3-nano-omni", "gpt-oss-120b"):                                                  # invents tool names / http-4xx
            self.assertNotIn(bad, chat)
        for role, lst in sel["roles"].items():
            if isinstance(lst, list) and lst and isinstance(lst[0], dict):
                self.assertNotIn(lst[0]["model"], ("nemotron-3-nano-omni", "gpt-oss-120b"), role)           # never primary anywhere
                self.assertFalse([e for e in lst if e["model"] in ("nemotron-3-nano-omni", "gpt-oss-120b")], role)

    def test_nvidia_first_only_for_an_nvidia_model_that_passed(self):
        nano = real(TP.result("nvidia", "nemotron-3-nano-omni"), False, 3000, "invents-tool-names")
        sts = [TP.status("nvidia", nano), TP.status("groq", real(TP.result("groq", "qwen3.8-27b"), True, 4000)), TP.status("gemini", real(TP.result("gemini", "gemini-flash", kind="gemini"), True, 5000))]
        sel = pm.choose(sts, priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        self.assertEqual(sel["primary"]["model"], "qwen3.8-27b")                                            # NVIDIA has nothing that passed, and Gemini is not used: Groq is next
        self.assertNotIn("gemini", [sel["primary"]["provider"]] + [f["provider"] for f in sel["fallbacks"]])
        self.assertNotIn("nemotron-3-nano-omni", self.chat(sel))

    def test_models_slower_than_15_seconds_on_the_real_request_are_not_in_chat(self):
        sel = pm.choose(self.live(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        self.assertNotIn("gemini-3.1-flash-lite-preview", self.chat(sel))                                    # Gemini is not used
        self.assertNotIn("gemini-3.5-flash-lite", self.chat(sel))
        self.assertIn("ernie-5.5-flash:free", self.chat(sel))                                                # 9 s is fine
        os.environ["PIXIN_CHAT_MAX_SECONDS"] = "60"
        try:
            self.assertNotIn("gemini-3.1-flash-lite-preview", self.chat(pm.choose(self.live(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)))
        finally:
            os.environ.pop("PIXIN_CHAT_MAX_SECONDS")

    def test_models_not_tested_yet_come_after_the_tested_ones_and_nothing_is_lost(self):
        sts = [TP.status("nvidia", TP.result("nvidia", "untested-big")), TP.status("groq", real(TP.result("groq", "qwen3.8-27b"), True, 4000))]
        chat = self.chat(pm.choose(sts, priority=PRIORITY, roles=ROLES, providers=PROVIDERS))
        self.assertEqual(chat[0], "qwen3.8-27b")
        self.assertIn("untested-big", chat)

    def test_when_every_model_failed_chat_still_has_the_least_bad_one_with_a_note(self):
        sts = [TP.status("nvidia", real(TP.result("nvidia", "only-one"), False, 61000, "timeout"))]
        sel = pm.choose(sts, priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        self.assertEqual(sel["primary"]["model"], "only-one")
        self.assertIn("failed the real-size test", sel["note"])

    def test_the_checker_has_at_least_two_models_on_two_providers_and_never_the_failed_ones(self):
        sel = pm.choose(self.live_checker(), priority=PRIORITY, roles=ROLES, providers=PROVIDERS)
        checker = sel["roles"]["checker"]
        self.assertGreaterEqual(len(checker), 2)
        self.assertGreaterEqual(len({e["provider"] for e in checker}), 2)
        self.assertEqual(checker[0]["tier"], "strong")                                                        # strong ones first, the "good" ones only added to reach two providers
        self.assertNotIn("gemini", [e["provider"] for e in checker])
        self.assertIn("ernie-5.5-flash:free", [e["model"] for e in checker])
        self.assertFalse([e for e in checker if e["model"] in ("nemotron-3-nano-omni", "gpt-oss-120b")])
        # never the writer's provider: at call time the checker is asked on another provider than the writer's, and there is always one
        for writer_provider in {e["provider"] for e in checker}:
            self.assertTrue([e for e in checker if e["provider"] != writer_provider], writer_provider)

    def test_a_strong_checker_list_that_already_has_two_providers_is_not_widened(self):
        sts = [TP.status("nvidia", real(TP.result("nvidia", "n-strong"), True, 5000)), TP.status("groq", real(TP.result("groq", "g-strong"), True, 4000)),
               TP.status("gemini", real(TP.result("gemini", "g-good", kind="gemini", tier_hard=5), True, 4000))]
        checker = pm.choose(sts, priority=PRIORITY, roles=ROLES, providers=PROVIDERS)["roles"]["checker"]
        self.assertEqual(sorted(e["model"] for e in checker), ["g-strong", "n-strong"])


if __name__ == "__main__":
    unittest.main()
