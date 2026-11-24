"""Pixin tests. Standard library + PyYAML only. Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import apply_config  # noqa: E402
import fake_provider  # noqa: E402
import probe_models as pm  # noqa: E402
import yaml  # noqa: E402

with open(os.path.join(ROOT, "pixin", "providers.json"), "r", encoding="utf-8") as _fh:
    PROVIDERS = {p["name"]: p for p in json.load(_fh)["providers"]}


def read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


class Fake:
    """One fake model server on a free port, with its own settings."""

    def __init__(self, **kw):
        import threading
        self.tmp = kw.pop("tmp", None) or tempfile.mkdtemp()
        kw.setdefault("log", os.path.join(self.tmp, "calls.jsonl"))
        self.log = kw["log"]
        self.srv = fake_provider.serve(0, **kw)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def url(self):
        return "http://127.0.0.1:%d/v1" % self.port

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ProbeEnv(unittest.TestCase):
    """Sets up PIXIN_* environment pointing the probe at fake servers; restores everything afterwards."""

    def setUp(self):
        self.old = dict(os.environ)
        self.tmp = tempfile.mkdtemp()
        self.fakes = []
        self.entries = []
        pm.DATA_DIR = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_BOOT_ID"] = "boot-1"
        os.environ["PIXIN_REAL_TEST"] = "off"                  # the real-size test has its own tests (test_chain_roles); the others count calls

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        for f in self.fakes:
            f.close()

    def add(self, name, kind="openai", agent=None, key=None, entry_extra=None, **fake_kw):
        key = key or ("key-" + name + "-0123456789abcdef")
        fake_kw.setdefault("key", key)
        fake_kw.setdefault("name", name)
        fake_kw.setdefault("log", os.path.join(self.tmp, name + ".jsonl"))
        f = Fake(tmp=self.tmp, **fake_kw)
        self.fakes.append(f)
        os.environ["PIXINTEST_" + name.upper()] = key
        entry = {"name": name, "kind": kind, "baseUrl": f.url(), "keyEnv": "PIXINTEST_" + name.upper(),
                 "agent": agent or {"provider": name, "custom": True}}
        if fake_kw.get("openrouter"):
            entry["freeOnly"] = True
        entry.update(entry_extra or {})
        self.entries.append(entry)
        return f

    def finish_setup(self):
        pf = os.path.join(self.tmp, "providers.json")
        with open(pf, "w") as fh:
            json.dump({"providers": self.entries}, fh)
        os.environ["PIXIN_PROVIDERS_FILE"] = pf

    def calls(self, fake):
        try:
            return len(open(fake.log).read().splitlines())
        except OSError:
            return 0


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
        self.assertLess(pm.score_hard(good + " It sells for 77 coins."), pm.MIN_HARD_SCORE)

    def test_sanitize_removes_keys(self):
        fake = "sk-" + "abcdefghijklmnop1234"  # built in pieces so the repo secret scan stays meaningful
        out = pm.sanitize_detail("bad key " + fake + " and ?api_key=zzz999", "zzz999")
        self.assertNotIn(fake, out)
        self.assertNotIn("zzz999", out)


class CandidateTests(unittest.TestCase):
    def test_non_chat_models_are_dropped(self):
        models = [{"id": "whisper-large"}, {"id": "text-embedding-3"}, {"id": "llama-3.3-70b"}, {"id": "my-coder-32b"}]
        self.assertEqual([m["id"] for m in pm.pick_candidates({"kind": "openai"}, models, 8)], ["llama-3.3-70b"])

    def test_free_only_needs_free_suffix_and_zero_price(self):
        models = [{"id": "a/b:free", "priced": True, "freeOk": True, "created": 5},
                  {"id": "a/c:free", "priced": True, "freeOk": False, "created": 9},
                  {"id": "a/d", "priced": True, "freeOk": True, "created": 99}]
        self.assertEqual([m["id"] for m in pm.pick_candidates({"kind": "openai", "freeOnly": True}, models, 8)], ["a/b:free"])

    def test_models_with_a_window_below_the_agents_minimum_are_dropped(self):
        models = [{"id": "small-70b", "contextLen": 32000}, {"id": "edge-70b", "contextLen": 64000},
                  {"id": "big-70b", "contextLen": 131072}, {"id": "unknown-70b"}]
        ids = sorted(m["id"] for m in pm.pick_candidates({"kind": "openai"}, models, 8))
        self.assertEqual(ids, ["big-70b", "edge-70b", "unknown-70b"])

    def test_newest_first(self):
        models = [{"id": "old-8b", "created": 1000}, {"id": "new-8b", "created": 1760000000}]
        self.assertEqual(pm.pick_candidates({"kind": "openai"}, models, 8)[0]["id"], "new-8b")


def result(provider, model, tier_hard=6, easy_ms=100, hard_ms=100, tool=True, kind="openai", easy=True):
    r = pm.empty_result(provider, kind, model)
    r.update(easyOk=easy, easyMs=easy_ms, hardTested=True, hardScore=tier_hard, hardOk=tier_hard >= 5,
             hardFull=tier_hard >= 6, hardMs=hard_ms, toolTested=kind == "openai", toolOk=tool and kind == "openai")
    r["tier"] = pm.tier_of(r)
    return r


def status(name, *results, **extra):
    st = {"name": name, "kind": "openai", "host": "h", "configured": True, "listed": len(results),
          "tested": len(results), "calls": len(results) * 3, "results": list(results)}
    st.update(extra)
    return st


class SelectionTests(unittest.TestCase):
    def test_fallbacks_come_from_other_providers_first(self):
        sts = [status("a", result("a", "a1", hard_ms=100), result("a", "a2", hard_ms=150)),
               status("b", result("b", "b1", hard_ms=200), result("b", "b2", hard_ms=250)),
               status("c", result("c", "c1", hard_ms=300))]
        sel = pm.choose(sts)
        self.assertEqual(sel["primary"]["provider"], "a")
        self.assertEqual([f["provider"] for f in sel["fallbacks"][:2]], ["b", "c"])
        self.assertEqual(len(sel["fallbacks"]), 4)
        self.assertEqual(len({f["provider"] for f in sel["fallbacks"]} - {"a"}), 2)

    def test_a_slow_provider_is_not_dropped_for_being_slow(self):
        sts = [status("fast", result("fast", "f1", easy_ms=300, hard_ms=300)),
               status("slow", result("slow", "s1", easy_ms=40000, hard_ms=60000))]
        sel = pm.choose(sts)
        self.assertEqual({sel["primary"]["provider"]} | {f["provider"] for f in sel["fallbacks"]}, {"fast", "slow"})

    def test_the_order_is_fixed_strong_models_in_provider_priority_order_then_the_fast_ones_by_speed(self):
        sts = [status("slow", result("slow", "s-strong", tier_hard=6, hard_ms=9000), result("slow", "s-fast", tier_hard=5, hard_ms=200)),
               status("quick", result("quick", "q-strong", tier_hard=6, hard_ms=100), result("quick", "q-fast", tier_hard=5, hard_ms=100)),
               status("mid", result("mid", "m-good", tier_hard=5, hard_ms=50))]
        sel = pm.choose(sts, priority={"slow": 1, "quick": 2, "mid": 3})
        chain = [sel["primary"]["model"]] + [f["model"] for f in sel["fallbacks"]]
        # strong first, in provider priority order (the slow provider has priority even though the quick one is faster) ...
        self.assertEqual(chain[:2], ["s-strong", "q-strong"])
        # ... then the fast (tier 1) ones, quickest first
        self.assertEqual(chain[2:], ["m-good", "q-fast", "s-fast"])

    def test_the_first_provider_in_the_priority_order_gets_the_primary_even_when_others_are_newer_or_faster(self):
        sts = [status("groq", result("groq", "g-new", tier_hard=6, hard_ms=50)),
               status("nvidia", result("nvidia", "n-strong", tier_hard=6, hard_ms=4000), result("nvidia", "n-second", tier_hard=6, hard_ms=5000)),
               status("mistral", result("mistral", "m-strong", tier_hard=6, hard_ms=300))]
        sel = pm.choose(sts, priority={"nvidia": 1, "mistral": 2, "groq": 7})
        self.assertEqual(sel["primary"]["model"], "n-strong")
        self.assertEqual([f["model"] for f in sel["fallbacks"]], ["m-strong", "g-new", "n-second"])    # best of each provider first, then the seconds

    def test_without_a_priority_the_order_of_the_list_is_the_order(self):
        sts = [status("b", result("b", "b1", hard_ms=900)), status("a", result("a", "a1", hard_ms=100))]
        self.assertEqual(pm.choose(sts)["primary"]["model"], "b1")

    def test_providers_json_priority_puts_nvidia_first_and_every_provider_has_one(self):
        provs = pm.load_providers()
        prio = pm.provider_priority(provs)
        self.assertEqual(min(prio, key=prio.get), "nvidia")
        self.assertEqual(sorted(prio.values()), list(range(1, 8)))
        self.assertEqual(set(prio), {"nvidia", "mistral", "gemini", "cerebras", "cloudflare", "openrouter", "groq"})

    def test_the_chain_is_cut_at_the_maximum_and_the_maximum_can_be_changed(self):
        sts = [status("p%d" % i, result("p%d" % i, "m%d" % i)) for i in range(12)]
        sel = pm.choose(sts)
        self.assertEqual(1 + len(sel["fallbacks"]), 8)
        os.environ["PIXIN_CHAIN_MAX"] = "3"
        try:
            self.assertEqual(1 + len(pm.choose(sts)["fallbacks"]), 3)
        finally:
            os.environ.pop("PIXIN_CHAIN_MAX")

    def test_a_model_that_invents_tool_names_comes_after_every_strong_and_fast_model(self):
        inv = result("a", "a-inv", tier_hard=6)
        inv["toolInvented"], inv["toolOk"] = True, False
        inv["tier"] = pm.tier_of(inv)
        sts = [status("a", inv), status("b", result("b", "b-fast", tier_hard=5))]
        sel = pm.choose(sts, priority={"a": 1, "b": 2})
        self.assertEqual([sel["primary"]["model"]] + [f["model"] for f in sel["fallbacks"]], ["b-fast", "a-inv"])

    def test_last_resort_tier_still_contributes(self):
        weak = result("b", "b1", tier_hard=3)
        self.assertEqual(weak["tier"], 2)
        sel = pm.choose([status("a", result("a", "a1")), status("b", weak)])
        self.assertIn("b", {f["provider"] for f in sel["fallbacks"]})

    def test_a_model_that_cannot_call_tools_is_never_used(self):
        self.assertIsNone(pm.choose([status("a", result("a", "a1", tool=False))]))

    def test_gemini_is_accepted_without_a_tool_test(self):
        g = result("g", "g1", kind="gemini")
        self.assertEqual(g["tier"], 0)

    def test_nothing_usable_gives_none(self):
        self.assertIsNone(pm.choose([status("a", result("a", "a1", easy=False))]))


class ReportTests(unittest.TestCase):
    def test_names_every_excluded_provider_and_why(self):
        good = status("a", result("a", "a1"))
        broken = status("b", error="model list: http-auth", listed=0, tested=0, results=[], detail="invalid key")
        nokey = {"name": "c", "kind": "openai", "host": "h", "configured": False, "listed": 0, "tested": 0, "calls": 0,
                 "results": []}
        failing = status("d", dict(result("d", "d1", easy=False), error="wrong-answer"))
        res = {"providers": [good, broken, nokey, failing], "selection": pm.choose([good, broken, nokey, failing])}
        text = "\n".join(pm.report(res))
        self.assertIn("a: listed=1", text)
        self.assertIn("WARNING: fewer than 2 fallback providers", text)
        self.assertIn("b is not in the chain: could not list models (http-auth): invalid key", text)
        self.assertIn("c is not in the chain: no key set", text)
        self.assertIn("d is not in the chain: no model passed (wrong-answer x1)", text)
        self.assertIn("paid-model guard", text)


class ProbeAgainstFakeTests(ProbeEnv):
    THROTTLE = "Rate limit reached, please try again in 20s"
    DAILY = "You exceeded your current quota, please check your plan and billing details."

    def test_three_providers_give_at_least_two_fallbacks_across_providers(self):
        self.add("aaa", models=["a-2.0-70b", "a-1.0-8b"])
        self.add("bbb", models=["b-2.0-70b", "b-1.0-8b"], delay=0.2)
        self.add("ccc", models=["c-2.0-70b", "c-1.0-8b"])
        self.finish_setup()
        res = pm.run_probe()
        pm.write_result(res)
        sel = res["selection"]
        others = {f["provider"] for f in sel["fallbacks"]} - {sel["primary"]["provider"]}
        self.assertGreaterEqual(len(sel["fallbacks"]), 2)
        self.assertGreaterEqual(len(others), 2)
        self.assertNotIn("key-aaa", open(pm.models_path()).read())

    # ---- more providers: Cerebras, Mistral, Cloudflare Workers AI (GitHub Models was retired on 30 Jul 2026 and is gone) ---------
    def test_a_provider_whose_extra_variable_is_missing_is_quietly_skipped_like_one_with_no_key(self):
        os.environ["CLOUDFLARE_API_TOKEN"] = "cf-token-0123456789"
        os.environ.pop("CLOUDFLARE_ACCOUNT_ID", None)
        cf = [x for x in pm.load_providers() if x["name"] == "cloudflare"][0]
        ki = pm.key_info(cf)
        self.assertEqual(ki["state"], "missing")
        self.assertIn("CLOUDFLARE_ACCOUNT_ID is not set", ki["msg"])
        st = pm.probe_provider(cf, None)
        self.assertEqual(st["calls"], 0)                                                     # not a single call, not an error
        self.assertFalse(st["configured"])
        self.assertNotIn("error", st)

    def test_the_account_id_is_put_into_the_cloudflare_addresses(self):
        os.environ.update(CLOUDFLARE_API_TOKEN="cf-token-0123456789", CLOUDFLARE_ACCOUNT_ID="acc123")
        cf = [x for x in pm.load_providers() if x["name"] == "cloudflare"][0]
        self.assertEqual(cf["baseUrl"], "https://api.cloudflare.com/client/v4/accounts/acc123/ai/v1")
        self.assertTrue(cf["modelsUrl"].startswith("https://api.cloudflare.com/client/v4/accounts/acc123/ai/models/search"))
        self.assertEqual(pm.key_info(cf)["state"], "ok")

    def test_the_cloudflare_model_list_is_understood(self):
        orig = pm.http_json
        try:
            pm.http_json = lambda url, headers, body, key: {"result": [{"name": "@cf/meta/llama-3.3-70b-instruct-fp8-fast"}, {"name": "@cf/qwen/qwq-32b"}, {"x": 1}]}
            cf = {"name": "cloudflare", "kind": "openai", "baseUrl": "https://x/ai/v1", "modelsUrl": "https://x/ai/models/search", "modelsFormat": "cloudflare", "keyEnv": "K"}
            self.assertEqual([m["id"] for m in pm.list_models(cf, "k")], ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/qwen/qwq-32b"])
        finally:
            pm.http_json = orig

    def test_every_provider_in_the_file_is_a_real_entry_with_its_variable_and_a_https_address(self):
        provs = {p["name"]: p for p in pm.load_providers()}
        self.assertEqual(set(provs), {"nvidia", "mistral", "gemini", "cerebras", "cloudflare", "openrouter", "groq"})
        want = {"nvidia": "NVIDIA_API_KEY", "mistral": "MISTRAL_API_KEY", "gemini": "GEMINI_API_KEY", "cerebras": "CEREBRAS_API_KEY",
                "cloudflare": "CLOUDFLARE_API_TOKEN", "openrouter": "OPENROUTER_API_KEY", "groq": "GROQ_API_KEY"}
        for name, var in want.items():
            self.assertEqual(provs[name]["keyEnv"], var, name)
            self.assertTrue(provs[name]["baseUrl"].startswith("https://"), name)
            self.assertTrue(provs[name].get("signup") and provs[name].get("freeLimits"), name)
        self.assertEqual(provs["mistral"]["baseUrl"], "https://api.mistral.ai/v1")
        self.assertEqual(provs["cerebras"]["baseUrl"], "https://api.cerebras.ai/v1")
        self.assertTrue(provs["openrouter"]["freeOnly"])                                      # free models only, as before
        self.assertNotIn("ghmodels", provs)                                                  # GitHub Models is retired and gone completely
        self.assertNotIn("GITHUB_MODELS_TOKEN", json.dumps(provs))

    # ---- Gemini: no agents, flash-lite then flash first, at most 4 candidates --------------------------------
    def test_gemini_candidates_skip_agents_and_non_chat_models_and_prefer_flash_lite_then_flash_with_a_cap_of_four(self):
        gem = [x for x in pm.load_providers() if x["name"] == "gemini"][0]
        ids = ["gemini-3-pro-preview", "gemini-2.5-pro", "deep-research-pro-preview-12-2025", "antigravity-preview-05-2026", "gemini-2.5-flash",
               "gemini-2.5-flash-image", "gemini-live-2.5-flash", "gemini-2.0-flash-tts", "gemini-agent-x", "gemini-2.5-flash-lite", "gemini-2.0-flash",
               "gemini-2.0-flash-lite", "gemini-1.5-flash-8b"]
        got = [m["id"] for m in pm.pick_candidates(gem, [{"id": i, "contextLen": None} for i in ids], 8)]
        self.assertEqual(len(got), 4)                                                        # the cap
        for bad in ("deep-research", "antigravity", "agent", "tts", "image", "live"):
            self.assertFalse(any(bad in g for g in got), bad)
        self.assertTrue(all("flash-lite" in g for g in got[:2]), got)                        # flash-lite first
        self.assertTrue(all("flash" in g for g in got), got)                                 # then flash: the pro models do not make the cut of four
        wide = [m["id"] for m in pm.pick_candidates(dict(gem, maxCandidates=20), [{"id": i, "contextLen": None} for i in ids], 8)]
        self.assertEqual(wide[-2:], ["gemini-3-pro-preview", "gemini-2.5-pro"])               # ... and the rest come after every flash model
        self.assertEqual(wide[:3].count("gemini-2.5-flash-lite") + wide[:3].count("gemini-2.0-flash-lite"), 2)

    # ---- Cloudflare: the free plan refuses some models ------------------------------------------------------
    PLAN_REFUSAL = (403, {"errors": [{"code": 5035, "message": "This model is not available on the Workers Free plan. Upgrade to use it."}], "success": False})

    def test_a_cloudflare_plan_refusal_is_recognised_in_its_own_json_shape(self):
        err = pm.CallError("http-auth", pm.extract_detail(json.dumps(self.PLAN_REFUSAL[1]).encode(), "k"), 403)
        self.assertEqual(err.detail, "5035: This model is not available on the Workers Free plan. Upgrade to use it.")
        self.assertEqual(pm.model_error_class(err, easy=True), "plan-gated")
        self.assertIn("plan-gated", pm.SKIP_ERRORS)
        self.assertEqual(pm.model_error_class(pm.CallError("http-4xx", "This model only supports the Interactions API", 400), easy=True), "wrong-api")
        self.assertEqual(pm.model_error_class(pm.CallError("http-4xx", "x", 404), easy=True), "not-served")
        self.assertEqual(pm.publisher_of("@cf/meta/llama-3.1-8b-instruct"), "meta")
        self.assertEqual(pm.publisher_of("meta/llama-3.1-8b"), "meta")
        self.assertIsNone(pm.publisher_of("plain-model"))

    def test_cloudflare_a_model_is_skipped_a_week_after_one_refusal_a_publisher_after_two_and_a_pass_stops_after_two_refusals(self):
        gated = {"@cf/pub1/a-3b": self.PLAN_REFUSAL, "@cf/pub1/b-4b": self.PLAN_REFUSAL, "@cf/pub1/c-5b": self.PLAN_REFUSAL, "@cf/pub2/d-6b": self.PLAN_REFUSAL}
        f = self.add("cfx", models=sorted(gated) + ["@cf/meta/e-70b"], model_errors=gated, entry_extra={"smallFirst": True, "maxRefusals": 2})
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        st = res1["providers"][0]
        self.assertEqual(self.chat_models(f), ["@cf/pub1/a-3b", "@cf/pub1/b-4b"])             # smaller first; stopped after 2 refusals
        self.assertIn("2 models were refused by the free plan", st["note"])
        self.assertEqual({r["model"]: r["error"] for r in st["results"]}, {"@cf/pub1/a-3b": "plan-gated", "@cf/pub1/b-4b": "plan-gated"})
        n = len(self.chat_models(f))
        pm.write_result(pm.run_probe(now=time.time() + 7 * 3600))
        second = self.chat_models(f)[n:]
        self.assertNotIn("@cf/pub1/a-3b", second)                                              # one refusal: skipped for a week
        self.assertNotIn("@cf/pub1/b-4b", second)
        self.assertNotIn("@cf/pub1/c-5b", second)                                              # pub1 was refused twice: its OTHER models are skipped too
        self.assertIn("@cf/pub2/d-6b", second)                                                 # another publisher is still tried (one refusal)
        self.assertIn("@cf/meta/e-70b", second)                                                # and the first free model is found
        n = len(self.chat_models(f))
        pm.run_probe(now=time.time() + 8 * 24 * 3600)
        third = self.chat_models(f)[n:]
        self.assertIn("@cf/pub1/a-3b", third)                                                  # after a week the skip list has expired: asked again

    def test_the_refused_models_do_not_eat_the_budget_pass_after_pass(self):
        gated = {"@cf/pub%d/m-%db" % (i, i): self.PLAN_REFUSAL for i in range(1, 9)}
        f = self.add("cfy", models=sorted(gated) + ["@cf/meta/ok-70b"], model_errors=gated, entry_extra={"smallFirst": True, "maxRefusals": 2})
        self.finish_setup()
        base = time.time()
        per_pass = []
        for k in range(5):                                                                     # the probe runs every 6 hours
            res = pm.run_probe(now=base + k * 6 * 3600)
            pm.write_result(res)
            per_pass.append(res["providers"][0]["calls"])
        self.assertTrue(all(c <= 3 for c in per_pass[:4]), per_pass)                          # the model list + at most 2 refusals: never the whole budget
        gated_calls = [m for m in self.chat_models(f) if m in gated]
        self.assertEqual(len(gated_calls), 8)                                                  # each refused model was asked exactly ONCE in all that time
        self.assertEqual(len(set(gated_calls)), 8)
        self.assertIn("@cf/meta/ok-70b", self.chat_models(f))                                  # and the free model is reached once they are all behind it

    # ---- new models are tried at most once a week; every other pass only confirms the known-good list --------
    def test_new_candidates_are_tried_at_most_once_a_week_and_every_pass_confirms_the_known_list(self):
        f = self.add("www", models=["w-b-8b", "w-a-8b"])
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        self.assertEqual(sorted({c for c in self.chat_models(f)}), ["w-a-8b", "w-b-8b"])      # nothing known yet: it explores
        f.srv.shutdown(); f.srv.server_close()
        f2 = Fake(tmp=self.tmp, key="key-www-0123456789abcdef", name="www", log=f.log, models=["w-c-70b", "w-b-8b", "w-a-8b"])   # a NEW, bigger model appears
        self.fakes.append(f2)
        self.entries[0]["baseUrl"] = f2.url()
        self.finish_setup()
        res2 = pm.run_probe(now=time.time() + 7 * 3600)
        self.assertNotIn("w-c-70b", self.chat_models(f2))                                    # not tried: confirming the known-good list
        self.assertIn("confirming the known-good list only", res2["providers"][0]["explore"])
        pm.write_result(res2)
        base = time.time()
        for day in range(1, 7):                                                              # a pass every day, as in real life (the probe runs every 6 hours)
            pm.write_result(pm.run_probe(now=base + day * 24 * 3600 + 3600))
            self.assertNotIn("w-c-70b", self.chat_models(f2), "day %d" % day)               # never before the week is over
        res4 = pm.run_probe(now=base + 8 * 24 * 3600)
        self.assertIn("w-c-70b", self.chat_models(f2))                                       # a week later it is tried
        self.assertNotIn("explore", res4["providers"][0])

    def test_with_no_known_good_model_a_provider_explores_at_once_whatever_the_week(self):
        f = self.add("zzz", models=["z-a-8b"], model_errors={"z-a-8b": (404, {"error": {"message": "model not found for account"}})})
        self.finish_setup()
        pm.write_result(pm.run_probe())
        before = len(self.chat_models(f))
        f.srv.shutdown(); f.srv.server_close()
        f2 = Fake(tmp=self.tmp, key="key-zzz-0123456789abcdef", name="zzz", log=f.log, models=["z-a-8b", "z-b-70b"])
        self.fakes.append(f2)
        self.entries[0]["baseUrl"] = f2.url()
        self.finish_setup()
        res = pm.run_probe(now=time.time() + 7 * 3600)
        self.assertIn("z-b-70b", self.chat_models(f2))                                       # nothing known-good, so a new model is tried now
        self.assertEqual(res["selection"]["primary"]["model"], "z-b-70b")

    # ---- models that invent tool names ---------------------------------------------------------------------
    def test_a_model_that_invents_a_tool_name_is_ranked_below_every_model_that_does_not_even_if_it_answers_better(self):
        self.add("aaa", models=["a-9.0-70b"], invent=["a-9.0-70b"])                    # newest/biggest, but invents "list_no_drafts" (HTTP 200)
        self.add("bbb", models=["b-1.0-8b"])
        self.add("ccc", models=["c-1.0-8b"])
        self.finish_setup()
        res = pm.run_probe()
        sel = res["selection"]
        self.assertNotEqual(sel["primary"]["provider"], "aaa")
        aaa = [r for st in res["providers"] if st["name"] == "aaa" for r in st["results"]][0]
        self.assertTrue(aaa["toolInvented"])
        self.assertEqual(aaa["tier"], 3)
        self.assertEqual(aaa["error"], "invents-tool-names")
        self.assertIn("list_no_drafts", aaa["detail"])
        # it is still available, as the very last resort, after every model that calls tools correctly
        self.assertEqual([f["provider"] for f in sel["fallbacks"]][-1], "aaa")

    def test_groqs_http_400_tool_call_validation_failed_counts_as_an_invented_name_not_as_a_dead_provider(self):
        self.add("ggg", models=["g-9.0-70b", "g-1.0-8b"], invent400=["g-9.0-70b"])
        self.add("hhh", models=["h-1.0-8b"])
        self.finish_setup()
        res = pm.run_probe()
        ggg = [r for st in res["providers"] if st["name"] == "ggg" for r in st["results"]]
        bad = [r for r in ggg if r["model"] == "g-9.0-70b"][0]
        good = [r for r in ggg if r["model"] == "g-1.0-8b"][0]
        self.assertTrue(bad["toolInvented"])
        self.assertEqual(bad["tier"], 3)
        self.assertEqual(good["tier"], 0)                                                 # the provider's other model is fine and usable
        st = [x for x in res["providers"] if x["name"] == "ggg"][0]
        self.assertNotIn("error", st)                                                     # the provider was NOT stopped
        self.assertIn("invents_tool_names=1", pm.provider_line(st))
        chain = [res["selection"]["primary"]["model"]] + [f["model"] for f in res["selection"]["fallbacks"]]
        self.assertLess(chain.index("g-1.0-8b"), chain.index("g-9.0-70b"))

    def test_when_nothing_else_exists_a_tool_name_inventor_is_still_used_rather_than_no_model(self):
        self.add("zzz", models=["z-1.0-8b"], invent=["z-1.0-8b"])
        self.finish_setup()
        sel = pm.run_probe()["selection"]
        self.assertEqual(sel["primary"]["model"], "z-1.0-8b")
        self.assertIn("invents tool names", sel["primary"]["tier"])

    def test_the_tool_test_offers_pixins_real_five_tools_and_asks_for_the_no_argument_one(self):
        import pixin_mcp
        self.assertEqual({t["function"]["name"] for t in pm.TOOLS}, set(pixin_mcp.TOOL_NAMES))
        self.assertEqual(pm.EXPECTED_TOOL, "list_my_drafts")

    def test_retry_missing_tests_again_only_the_providers_outside_the_chain_and_ignores_their_timer(self):
        good = self.add("aaa", models=["a-1.0-8b"])
        self.add("bbb", models=["b-1.0-8b"], rate_limit=["b-1.0-8b"], rate_limit_detail=self.DAILY)      # out of daily quota right now
        self.finish_setup()
        res = pm.run_probe()
        pm.write_result(res)
        self.assertEqual({res["selection"]["primary"]["provider"]} | {f["provider"] for f in res["selection"]["fallbacks"]}, {"aaa"})
        before_a = self.calls(good)
        bbb = [f for f in self.fakes if f.log.endswith("bbb.jsonl")][0]
        before_b = self.calls(bbb)
        self.assertGreater([st for st in res["providers"] if st["name"] == "bbb"][0]["retryAt"], time.time())   # backing off for hours
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pm.main(["--retry-missing"])
        out = buf.getvalue()
        self.assertIn("testing again the providers that are not in the chain: bbb", out)
        self.assertGreater(self.calls(bbb), before_b)                                     # bbb was asked again despite its backoff timer
        self.assertEqual(self.calls(good), before_a)                                      # aaa (in the chain) was not touched
        self.assertIn("[pixin-chain]", out)                                               # and the chain report follows
        self.assertIn("OUT bbb", out)

    def test_retry_missing_with_everything_in_the_chain_does_nothing(self):
        self.add("aaa", models=["a-1.0-8b"])
        self.finish_setup()
        pm.write_result(pm.run_probe())
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pm.main(["--retry-missing"])
        self.assertIn("already in the chain", buf.getvalue())

    def test_the_chain_report_names_every_provider_in_or_out_with_the_reason_and_never_a_key(self):
        import chain_report
        self.add("aaa", models=["a-1.0-8b"])
        self.add("nokey", models=["n-1.0-8b"])
        self.add("quota", models=["q-1.0-8b"], rate_limit=["q-1.0-8b"], rate_limit_detail=self.DAILY)
        self.add("inventor", models=["i-1.0-8b"], invent=["i-1.0-8b"])
        os.environ.pop("PIXINTEST_NOKEY")
        self.finish_setup()
        res = pm.run_probe()
        pm.write_result(res)
        text = "\n".join(chain_report.lines(pm.read_previous(), pm.load_providers(), ledger={"aaa": 3}, budgets={"aaa": 15}))
        self.assertIn("PRIMARY ", text)
        self.assertIn("providers in the chain: 2 of 3 (the goal on a normal day is at least 3)  <-- BELOW THE GOAL", text)
        self.assertIn("IN  aaa | probe calls today 3/15", text)
        self.assertIn("OUT nokey: PIXINTEST_NOKEY is not set", text)
        self.assertIn("OUT quota:", text)
        self.assertIn("PIXIN_RUN_ONCE=probe tries now", text)
        self.assertIn("in the chain only as a last resort", text)
        self.assertIn("i-1.0-8b", text)
        self.assertNotIn("key-aaa-0123", text)
        self.assertTrue(all(l.startswith("[pixin-chain] ") for l in text.splitlines()))

    # ---- budget: known-good first, a weekly skip list, quick re-checks, "enough" ------------------------------
    def chat_models(self, fake):
        """Models of the chat calls the fake got, in order."""
        try:
            with open(fake.log) as fh:
                return [json.loads(line)["model"] for line in fh.read().splitlines()]
        except OSError:
            return []

    def test_the_model_that_passed_last_time_is_retested_before_anything_new(self):
        f = self.add("kkk", models=["k-old-8b", "k-new-70b"], model_errors={"k-new-70b": (400, {"error": {"message": "bad request"}})})
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        self.assertEqual(res1["selection"]["primary"]["model"], "k-old-8b")                 # the new one is refused, the old one works
        open(f.log, "w").close()
        f.srv.shutdown(); f.srv.server_close()                                               # same models, now the new one works (ranked first)
        f2 = Fake(tmp=self.tmp, key=f.srv and "key-kkk-0123456789abcdef", name="kkk", log=f.log, models=["k-old-8b", "k-new-70b"])
        self.fakes.append(f2)
        self.entries[0]["baseUrl"] = f2.url()
        self.finish_setup()
        pm.run_probe(now=time.time() + 7 * 3600)
        models = self.chat_models(f2)
        self.assertEqual(models[0], "k-old-8b")                                              # the known-good one is asked FIRST

    def test_not_served_and_other_api_models_are_skipped_for_a_week_then_rechecked(self):
        err404 = (404, {"error": {"message": "model not found for account"}})
        interactions = (400, {"error": {"message": "This model only supports the Interactions API"}})
        f = self.add("sss", models=["s-good-8b", "s-gone-70b", "s-antigravity-preview"],
                     model_errors={"s-gone-70b": err404, "s-antigravity-preview": interactions})
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        errs = {r["model"]: r["error"] for st in res1["providers"] for r in st["results"] if r.get("error")}
        self.assertEqual(errs["s-gone-70b"], "not-served")
        self.assertEqual(errs["s-antigravity-preview"], "wrong-api")                         # needs a different API
        before = self.chat_models(f)
        self.assertEqual(before.count("s-gone-70b"), 1)
        pm.run_probe(now=time.time() + 7 * 3600)                                             # 7 hours later: the skip list holds
        after = self.chat_models(f)
        self.assertEqual(after.count("s-gone-70b"), 1)
        self.assertEqual(after.count("s-antigravity-preview"), 1)
        res3 = pm.run_probe(now=time.time() + 8 * 24 * 3600)                                 # 8 days later: checked again
        self.assertEqual(self.chat_models(f).count("s-gone-70b"), 2)
        self.assertIn("s-good-8b", [r["model"] for st in res3["providers"] for r in st["results"]])

    def test_a_refused_plain_chat_prompt_goes_on_the_skip_list_too(self):
        f = self.add("rrr", models=["r-ok-8b", "r-odd-70b"], model_errors={"r-odd-70b": (422, {"error": {"message": "unprocessable"}})})
        self.finish_setup()
        res = pm.run_probe()
        odd = [r for st in res["providers"] for r in st["results"] if r["model"] == "r-odd-70b"][0]
        self.assertEqual(odd["error"], "refused")

    def test_a_known_good_model_is_rechecked_with_one_call_and_fully_once_a_day(self):
        f = self.add("qqq", models=["q-good-8b"])
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        self.assertEqual(len(self.chat_models(f)), 3)                                        # easy + hard + tool
        n = len(self.chat_models(f))
        res2 = pm.run_probe(now=time.time() + 7 * 3600)
        self.assertEqual(len(self.chat_models(f)) - n, 1)                                    # ONE call
        r2 = res2["providers"][0]["results"][0]
        self.assertTrue(r2["quick"])
        self.assertEqual(r2["tier"], 0)                                                      # still strong: the earlier hard and tool results are kept
        pm.write_result(res2)
        n = len(self.chat_models(f))
        pm.run_probe(now=time.time() + 26 * 3600)
        self.assertEqual(len(self.chat_models(f)) - n, 3)                                    # a day later: the full test again

    def test_with_two_known_good_models_a_normal_pass_makes_one_call_and_still_counts_both_as_enough(self):
        f = self.add("ttt", models=["t-b-70b", "t-a-8b", "t-c-3b"])
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        n = len(self.chat_models(f))
        res2 = pm.run_probe(now=time.time() + 7 * 3600)
        self.assertEqual(len(self.chat_models(f)) - n, 1)                                    # one re-check; no new model explored
        self.assertEqual(len([r for r in res2["providers"][0]["results"] if r["tier"] is not None]), 2)   # both still usable (one carried)
        pm.write_result(res2)
        n = len(self.chat_models(f))
        pm.run_probe(now=time.time() + 26 * 3600)                                            # a day later both are tested in full
        self.assertEqual(len(self.chat_models(f)) - n, 6)

    def test_once_there_are_enough_working_models_new_ones_are_not_explored(self):
        f = self.add("eee", models=["e-5-70b", "e-4-70b", "e-3-70b", "e-2-70b", "e-1-70b"])
        self.finish_setup()
        res = pm.run_probe()
        st = res["providers"][0]
        usable = [r for r in st["results"] if r["tier"] is not None]
        self.assertEqual(len(usable), 2)                                                     # PIXIN_PROBE_ENOUGH default 2
        self.assertIn("enough working models", st["note"])
        self.assertEqual(len(self.chat_models(f)), 6)                                        # 2 models x 3 calls, not 15

    def test_four_refused_models_in_a_row_stop_the_search_for_the_day(self):
        errs = {"z-%d-70b" % i: (404, {"error": {"message": "model not found for account"}}) for i in range(1, 9)}
        f = self.add("zzz", models=sorted(errs) + ["z-0-8b"], model_errors=errs)
        self.finish_setup()
        res = pm.run_probe()
        self.assertIn("in a row were refused or not served", res["providers"][0]["note"])
        self.assertLessEqual(len(self.chat_models(f)), 4)

    def test_a_model_that_worked_is_kept_in_the_chain_for_three_days_even_when_a_pass_cannot_retest_it(self):
        f = self.add("ccc", models=["c-good-8b"])
        self.finish_setup()
        res1 = pm.run_probe()
        pm.write_result(res1)
        os.environ["PIXIN_PROBE_DAILY_CALLS"] = "1"                                          # the budget allows only the model-list call
        res2 = pm.run_probe(now=time.time() + 7 * 3600)
        self.assertIsNotNone(res2["selection"])
        self.assertEqual(res2["selection"]["primary"]["model"], "c-good-8b")
        # a pass that gets as far as testing something else keeps the old winner for 3 days, not forever
        os.environ["PIXIN_PROBE_DAILY_CALLS"] = "15"
        res3 = pm.run_probe(now=time.time() + 4 * 24 * 3600)
        self.assertEqual([r["model"] for r in res3["providers"][0]["results"] if not r.get("carried")], ["c-good-8b"])   # tested fresh again

    # ---- the website's probe result (same keys): reuse it, test only tool calls --------------------------------
    def site_env(self, door_state):
        import fake_door
        srv, state, url = fake_door.make()
        state.update(door_state)
        self.doors = getattr(self, "doors", []) + [srv]
        os.environ["PIXIN_WIKI_TOKEN"] = fake_door.TOKEN
        os.environ["PIXIN_WIKI_BASE_URL"] = url
        return state

    def tearDown(self):
        for d in getattr(self, "doors", []):
            d.shutdown()
            d.server_close()
        super().tearDown()

    def site_probe(self, providers, age_s=600, available=True):
        return {"llm_probe": {"available": available, "running": False, "finished_at": "2026-11-14T10:00:00.000Z", "age_s": age_s, "providers": providers}}

    def site_prov(self, name, results, configured=True, error=None, retry_at=None, key_fp="same"):
        """The website's entry for a provider. key_fp: "same" = the fingerprint of the key Pixin uses for it (the website uses the same key),
        a string = that fingerprint (a different key), None = the site does not report one (an older site)."""
        import fake_door
        if key_fp == "same":
            key_fp = pm.key_fp_hmac(fake_door.TOKEN, os.environ["PIXINTEST_" + name.upper()])
        return {"name": name, "configured": configured, "key_fp": key_fp, "listed": len(results), "tested": len(results), "error": error,
                "retry_at": retry_at, "results": results}

    @staticmethod
    def site_model(model, easy=True, hard=6, error=None):
        return {"model": model, "easy_ok": easy, "easy_ms": 300, "hard_tested": easy, "hard_score": hard if easy else 0, "hard_ok": easy and hard >= 5,
                "hard_full": easy and hard >= 6, "hard_ms": 500 if easy else 0, "error": error, "carried": False}

    def test_with_the_websites_result_pixin_tests_only_tool_calls(self):
        f = self.add("www", models=["w-a-70b", "w-b-8b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b"), self.site_model("w-b-8b", hard=5)])]))
        res = pm.run_probe()
        calls = [json.loads(l) for l in open(f.log).read().splitlines()]
        self.assertEqual(len(calls), 2)                                                      # ONE tool call per model, nothing else
        self.assertTrue(all(c["tools"] for c in calls))
        self.assertFalse(any("Zorblax" in c["last_user"] or "Wibble" in c["last_user"] for c in calls))   # none of the canaries were repeated
        st = res["providers"][0]
        self.assertEqual(st["source"], "site")
        self.assertEqual([r["tier"] for r in sorted(st["results"], key=lambda r: r["model"])], [0, 1])
        self.assertEqual(res["selection"]["primary"]["model"], "w-a-70b")
        self.assertTrue(all(r["source"] == "site" for r in st["results"]))
        self.assertIn("results from the website's own probe", st["note"])
        pm.write_result(res)
        self.assertNotIn("key-www-0123", open(pm.models_path()).read())

    def test_models_the_website_saw_fail_are_never_called_by_pixin(self):
        f = self.add("www", models=["w-a-70b", "w-dead-70b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b"), self.site_model("w-dead-70b", easy=False, error="http-4xx")])]))
        pm.run_probe()
        self.assertEqual(self.chat_models(f), ["w-a-70b"])

    def test_a_provider_the_website_found_rate_limited_is_not_asked_by_pixin_either(self):
        f = self.add("www", models=["w-a-70b"])
        self.finish_setup()
        later = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 5 * 3600))
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b", easy=False, error="http-429")], error="http-429", retry_at=later)]))
        res = pm.run_probe()
        self.assertEqual(self.chat_models(f), [])
        self.assertEqual(self.calls(f), 0)
        self.assertIn("rate limited until", res["providers"][0]["note"])

    def test_without_a_usable_website_result_pixin_tests_everything_himself(self):
        for label, door_state in (("not available", self.site_probe([], available=False)),
                                  ("too old", self.site_probe([self.site_prov("www", [self.site_model("w-a-70b")], key_fp="aaaaaaaaaaaa")], age_s=9 * 3600)),
                                  ("door error", {"llm_probe_error": 500})):
            f = self.add("www", models=["w-a-70b"])
            self.finish_setup()
            self.site_env(door_state)
            res = pm.run_probe()
            calls = [json.loads(l) for l in open(f.log).read().splitlines()]
            self.assertTrue(any("Zorblax" in c["last_user"] for c in calls), label)           # the canaries ran
            self.assertNotEqual(res["providers"][0].get("source"), "site", label)
            self.assertEqual(res["selection"]["primary"]["model"], "w-a-70b", label)
            self.entries = []
            self.fakes.pop().close()

    def test_the_website_result_is_not_used_when_switched_off_or_when_there_is_no_token(self):
        f = self.add("www", models=["w-a-70b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b")])]))
        os.environ["PIXIN_PROBE_USE_SITE"] = "0"
        pm.run_probe()
        self.assertEqual(len(self.chat_models(f)), 3)
        os.environ["PIXIN_PROBE_USE_SITE"] = "1"
        os.environ.pop("PIXIN_WIKI_TOKEN")
        n = len(self.chat_models(f))
        pm.run_probe()
        self.assertEqual(len(self.chat_models(f)) - n, 3)

    def test_a_gemini_style_provider_costs_no_chat_call_at_all_with_the_websites_result(self):
        self.add("gem", kind="gemini", models=["g-a-70b"], agent={"provider": "gem"})
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("gem", [self.site_model("g-a-70b")])]))
        orig_list, orig_chat = pm.list_models, pm.chat
        pm.list_models = lambda p, key: [{"id": "g-a-70b", "contextLen": None}]

        def no_chat(*a, **k):
            raise AssertionError("no chat call is expected: the website's result is reused and Gemini's tool path is the agent's own")
        pm.chat = no_chat
        try:
            res = pm.run_probe()
        finally:
            pm.list_models, pm.chat = orig_list, orig_chat
        st = res["providers"][0]
        self.assertEqual(st["calls"], 1)                                                      # only the model-list call
        self.assertEqual(st["results"][0]["tier"], 0)
        self.assertEqual(st["source"], "site")

    # ---- the website's result only counts when the website uses the SAME key -------------------------------
    def test_the_same_key_fingerprints_the_website_prints_and_pixin_prints_are_identical(self):
        import hashlib
        self.add("www", models=["w-a-70b"])
        self.finish_setup()
        key = os.environ["PIXINTEST_WWW"]
        ki = pm.key_info(pm.load_providers()[0])
        self.assertEqual(ki["fp"], hashlib.sha256(key.encode()).hexdigest()[:6])             # first 6 hex of SHA-256, exactly what the site logs
        self.assertIn("fingerprint " + ki["fp"], ki["msg"])
        self.assertEqual(pm.key_fingerprint("  " + key + " \n"), ki["fp"])                  # spaces and a line end are not part of the key
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pm.key_report(pm.load_providers())
        line = buf.getvalue().strip()
        self.assertEqual(line, "[pixin-keys] www: present: PIXINTEST_WWW is set (%d characters, fingerprint %s)" % (len(key), ki["fp"]))
        self.assertNotIn(key, line)
        self.assertNotIn(hashlib.sha256(key.encode()).hexdigest(), line)                     # only the 6-character prefix

    def test_a_different_website_key_means_pixin_tests_the_provider_himself_even_when_the_website_says_rate_limited(self):
        """The bug: the website's Gemini key was throttled, Pixin's own new key was never tried."""
        f = self.add("www", models=["w-a-70b"])
        self.finish_setup()
        later = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 5 * 3600))
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b", easy=False, error="http-429")], error="http-429", retry_at=later, key_fp="0123456789ab")]))
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res = pm.run_probe()
        out = buf.getvalue()
        self.assertIn("www: the website uses a DIFFERENT key from Pixin's (his key fingerprint", out)
        self.assertNotIn("rate limited until", json.dumps(res["providers"][0]))               # the website's pause did not apply to him
        self.assertEqual(res["selection"]["primary"]["model"], "w-a-70b")                    # his own key was tried and works
        calls = [json.loads(l) for l in open(f.log).read().splitlines()]
        self.assertTrue(any("Zorblax" in c["last_user"] for c in calls))                     # with his own canaries
        self.assertNotEqual(res["providers"][0].get("source"), "site")
        self.assertNotIn(os.environ["PIXINTEST_WWW"], out)

    def test_a_different_key_also_means_the_websites_canary_results_are_not_reused(self):
        f = self.add("www", models=["w-a-70b", "w-b-8b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b", easy=False, error="http-auth")], key_fp="ffffffffffff")]))
        res = pm.run_probe()
        self.assertEqual(res["selection"]["primary"]["provider"], "www")                      # the site's failure with ITS key does not condemn his key
        self.assertEqual(sorted({c for c in self.chat_models(f)}), ["w-a-70b", "w-b-8b"])

    def test_a_website_that_does_not_report_a_key_fingerprint_is_treated_as_unknown_and_pixin_tests_himself(self):
        f = self.add("www", models=["w-a-70b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b")], key_fp=None)]))
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res = pm.run_probe()
        self.assertIn("does not report which key it uses (an older site)", buf.getvalue())
        calls = [json.loads(l) for l in open(f.log).read().splitlines()]
        self.assertTrue(any("Zorblax" in c["last_user"] for c in calls))
        self.assertNotEqual(res["providers"][0].get("source"), "site")

    def test_one_provider_can_share_a_key_while_another_does_not(self):
        fa = self.add("aaa", models=["a-1-70b"])
        fb = self.add("bbb", models=["b-1-70b"])
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("aaa", [self.site_model("a-1-70b")]), self.site_prov("bbb", [self.site_model("b-1-70b")], key_fp="aaaaaaaaaaaa")]))
        res = pm.run_probe()
        by = {st["name"]: st for st in res["providers"]}
        self.assertEqual(by["aaa"]["source"], "site")                                         # same key: reused
        self.assertNotEqual(by["bbb"].get("source"), "site")                                  # different key: tested by Pixin
        self.assertFalse(any("Zorblax" in json.loads(l)["last_user"] for l in open(fa.log).read().splitlines()))
        self.assertTrue(any("Zorblax" in json.loads(l)["last_user"] for l in open(fb.log).read().splitlines()))

    def test_a_tool_test_that_finds_the_model_not_served_puts_it_on_the_skip_list_even_with_the_websites_result(self):
        f = self.add("www", models=["w-a-70b", "w-b-8b"], model_errors={"w-a-70b": (404, {"error": {"message": "model not found for account"}})})
        self.finish_setup()
        self.site_env(self.site_probe([self.site_prov("www", [self.site_model("w-a-70b"), self.site_model("w-b-8b")])]))
        res = pm.run_probe()
        pm.write_result(res)
        a = [r for r in res["providers"][0]["results"] if r["model"] == "w-a-70b"][0]
        self.assertEqual(a["error"], "not-served")
        self.assertIsNone(a["tier"])
        self.assertEqual(res["selection"]["primary"]["model"], "w-b-8b")
        n = len(self.chat_models(f))
        pm.run_probe(now=time.time() + 7 * 3600)
        self.assertNotIn("w-a-70b", self.chat_models(f)[n:])                                  # skipped on the next pass

    # ---- quota: the live-log burn -------------------------------------------------------------------------
    def test_a_no_free_tier_429_is_that_models_failure_not_the_providers(self):
        self.add("g", models=["old-8b", "new-a-70b", "new-b-70b"], rate_limit=["new-a-70b", "new-b-70b"])  # "limit: 0"
        self.finish_setup()
        first = pm.run_probe()
        self.assertNotIn("error", first["providers"][0])
        self.assertEqual(first["selection"]["primary"]["model"], "old-8b")

    def test_a_throttle_or_daily_quota_429_stops_the_provider_at_once_and_backs_off_six_hours(self):
        for detail in (self.THROTTLE, self.DAILY, "free-models-per-day limit exceeded"):
            self.setUp()
            f = self.add("g", models=["m1-8b", "m2-8b", "m3-8b"], rate_limit=["m1-8b", "m2-8b", "m3-8b"],
                         rate_limit_detail=detail)
            self.finish_setup()
            now = time.time()
            st = pm.run_probe(now=now)["providers"][0]
            self.assertEqual(st["error"], "http-429", detail)
            self.assertEqual(self.calls(f), 1, detail)                  # ONE chat call, then it stopped
            self.assertEqual(pm.ledger_used("g", now), 2, detail)       # the model list + that one chat call
            self.assertGreaterEqual(st["retryAt"], now + pm.MIN_BACKOFF - 1, detail)
            self.tearDown()
        self.setUp()

    def test_a_daily_quota_message_waits_for_the_next_utc_reset(self):
        self.add("g", models=["m1-8b"], rate_limit=["m1-8b"], rate_limit_detail=self.DAILY)
        self.finish_setup()
        now = time.mktime(time.strptime("2026-11-13 21:00", "%Y-%m-%d %H:%M")) - time.timezone  # 21:00 UTC
        st = pm.run_probe(now=now)["providers"][0]
        self.assertGreaterEqual(st["retryAt"], pm.next_utc_midnight(now) + 600)

    def test_a_provider_that_is_backing_off_is_not_called_even_by_a_full_probe(self):
        f = self.add("g", models=["m1-8b"], rate_limit=["m1-8b"], rate_limit_detail=self.THROTTLE)
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        used = self.calls(f)
        pm.write_result(first)
        old = dict(first, probe_version=pm.PROBE_VERSION - 1)        # a deploy that changes the probe logic
        pm.run_probe(previous=old, now=now + 3600)
        self.assertEqual(self.calls(f), used)                         # one hour later: still not asked
        pm.run_probe(previous=old, now=now + pm.MIN_BACKOFF + 5)
        self.assertGreater(self.calls(f), used)                       # after six hours: asked again

    def test_the_idle_loop_prints_nothing(self):
        self.add("g", models=["m1-8b"])
        self.finish_setup()
        pm.write_result(pm.run_probe())
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(pm.main([]), 0)
        self.assertEqual(buf.getvalue(), "")

    def test_daily_budget_is_enforced_recorded_after_every_call_and_logged(self):
        f = self.add("g", models=["m1-8b", "m2-8b", "m3-8b", "m4-8b"], entry_extra={"dailyCalls": 5})
        self.finish_setup()
        now = time.time()
        st = pm.run_probe(now=now)["providers"][0]
        self.assertEqual(self.calls(f), 4)            # the list call is counted by the ledger, not the fake's log
        self.assertEqual(pm.ledger_used("g", now), 5)
        self.assertIn("daily probe budget", st["note"])
        self.assertEqual(json.load(open(pm.ledger_path()))["calls"]["g"], 5)
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pm.report(pm.run_probe(now=now), now=now, ledger_calls=pm.ledger_snapshot(now), budgets={"g": 5})
        self.assertIn("probe calls today (UTC %s): g 5/5" % pm.today_utc(now), buf.getvalue())

    def test_the_ledger_resets_on_the_utc_day(self):
        now = time.time()
        pm.ledger_add("g", now)
        pm.ledger_add("g", now)
        self.assertEqual(pm.ledger_used("g", now), 2)
        self.assertEqual(pm.ledger_used("g", now + 86400), 0)

    def test_running_out_of_budget_keeps_the_model_chain(self):
        f = self.add("g", models=["m1-8b"], entry_extra={"dailyCalls": 15})
        self.finish_setup()
        now = (int(time.time()) // 86400) * 86400 + 43200      # noon UTC today: stays inside one ledger day
        first = pm.run_probe(now=now)
        self.assertIsNotNone(first["selection"])
        for _ in range(20):
            pm.ledger_add("g", now)                   # the website (or an earlier run) used the day's calls
        used = self.calls(f)
        second = pm.run_probe(previous=first, now=now + 60)
        self.assertEqual(self.calls(f), used)         # not a single call
        self.assertEqual(second["selection"]["primary"]["model"], "m1-8b")
        self.assertIn("daily probe budget", second["providers"][0]["note"])

    # ---- one model refuses (OpenRouter), the provider carries on --------------------------------------------
    def test_a_model_that_is_refused_is_skipped_not_fatal(self):
        refuse = {"error": {"message": "inkling-2-small:free is only available on agentic harnesses", "code": 403}}
        self.add("openrouter", models=["v/good-a:free", "v/inkling-2-small:free", "v/good-b:free"], openrouter=True,
                 agent={"provider": "openrouter"}, model_errors={"v/inkling-2-small:free": (403, refuse)})
        self.finish_setup()
        st = pm.run_probe()["providers"][0]
        by = {r["model"]: r for r in st["results"]}
        self.assertEqual(by["v/inkling-2-small:free"]["error"], "not-served")
        self.assertNotIn("error", st)                                      # the provider was NOT stopped
        self.assertTrue(by["v/good-a:free"]["easyOk"] and by["v/good-b:free"]["easyOk"])
        self.assertIn("agentic harnesses", by["v/inkling-2-small:free"]["detail"])

    def test_three_auth_errors_in_a_row_on_chat_calls_do_stop_the_provider(self):
        bad = {"error": {"message": "Invalid credentials"}}
        self.add("g", models=["m1-8b", "m2-8b", "m3-8b", "m4-8b"],
                 model_errors={m: (401, bad) for m in ("m1-8b", "m2-8b", "m3-8b", "m4-8b")})
        self.finish_setup()
        st = pm.run_probe()["providers"][0]
        self.assertEqual(st["error"], "http-auth")
        self.assertEqual(st["tested"], 3)

    # ---- NVIDIA: show the reason, skip what is not served, move on ---------------------------------------
    def test_problem_json_reasons_are_shown_and_not_served_models_are_remembered(self):
        nv = {"type": "https://x/err", "title": "Not Found", "status": 404,
              "detail": "Function 'abc': Not found for account 'someone'"}
        self.add("nv", models=["n-%d-70b" % i for i in range(1, 7)],
                 model_errors={"n-%d-70b" % i: (404, nv) for i in (6, 5, 4)},
                 entry_extra={"maxCandidates": 3})
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        st = first["providers"][0]
        self.assertEqual({r["error"] for r in st["results"]}, {"not-served"})
        self.assertIn("Not found for account", st["results"][0]["detail"])
        line = pm.provider_line(st)
        self.assertIn("not-served x3", line)
        self.assertIn("Function 'abc': Not found for account", line)           # the reason is in the log line
        # next time the candidate window moves on to models NVIDIA does serve
        second = pm.run_probe(previous=first, now=now + pm.MIN_BACKOFF + 60)
        self.assertEqual(second["selection"]["primary"]["provider"], "nv")
        self.assertIn(second["selection"]["primary"]["model"], ["n-3-70b", "n-2-70b", "n-1-70b"])

    def test_extract_detail_understands_every_error_shape(self):
        k = "secret-key-0123456789abcdef"
        cases = [
            (b'{"error":{"message":"bad thing"}}', "bad thing"),
            (b'{"error":"plain string"}', "plain string"),
            (b'{"message":"top level"}', "top level"),
            (b'{"title":"Not Found","status":404,"detail":"Function x not found"}', "Function x not found"),
            (b'{"detail":[{"loc":["body"],"msg":"field required"}]}', "field required"),
            (b'<html>Bad gateway</html>', "Bad gateway"),
        ]
        for raw, want in cases:
            self.assertIn(want, pm.extract_detail(raw, k))
        self.assertNotIn(k, pm.extract_detail(('{"error":{"message":"key %s is bad"}}' % k).encode(), k))

    # ---- keys: the provider's real answer decides, never a guess about the format ----------------------------------
    def test_unusual_keys_only_ever_get_notes_never_a_refusal(self):
        p = {"name": "groq", "keyEnv": "PIXINTEST_GROQ", "keyPrefix": "gsk_"}
        good = "gsk_" + "a1b2c3d4e5" * 5
        cases = [
            (" " + good, "space or line break at the start or end"),
            ('"' + good + '"', "wrapped in quote marks"),
            ("Bearer " + good, "Bearer"),
            ("sk-" + "z" * 40, "does not start with the usual gsk_"),
            ("gsk_short", "only 9 characters long"),
            (good[:10] + " " + good[10:], "space or line break inside"),
            (good[:10] + "\u00e9" + good[11:], "not plain ASCII"),            # fits in an HTTP header: the provider decides
            ("AQ.Ab8RN6-a-brand-new-google-style-key-0123456789", "does not start with the usual gsk_"),
            (good, None),
        ]
        for value, note in cases:
            os.environ["PIXINTEST_GROQ"] = value
            ki = pm.key_info(p)
            self.assertEqual(ki["state"], "ok", repr(value))              # never refused for how it looks
            self.assertEqual(ki["key"], value)                            # and sent exactly as given (as the agent will)
            if note:
                self.assertIn(note, ki["msg"])
            else:
                self.assertEqual(ki["notes"], [])
            self.assertNotIn(good[4:20], ki["msg"])                       # the key itself is never shown

    def test_only_a_missing_or_physically_unsendable_key_means_no_call(self):
        p = {"name": "groq", "keyEnv": "PIXINTEST_GROQ"}
        os.environ.pop("PIXINTEST_GROQ", None)
        self.assertEqual(pm.key_info(p)["state"], "missing")
        for bad in ("abc\ndef-0123456789-0123456789", "abc\rdef-0123456789-0123456789", "abc\u2013def-0123456789-0123456789"):
            os.environ["PIXINTEST_GROQ"] = bad
            self.assertEqual(pm.key_info(p)["state"], "unsendable", repr(bad))

    def test_an_unusual_key_is_still_tested_and_works_when_the_provider_accepts_it(self):
        f = self.add("g", models=["m1-8b"], key="short", entry_extra={"keyPrefix": "gsk_"})
        self.finish_setup()
        res = pm.run_probe()
        st = res["providers"][0]
        self.assertEqual(st["keyState"], "ok")
        self.assertIn("only 5 characters long", st["keyMsg"])
        self.assertIn("does not start with the usual gsk_", st["keyMsg"])
        self.assertEqual(res["selection"]["primary"]["model"], "m1-8b")     # it works: the provider said yes
        self.assertGreater(self.calls(f), 0)

    def test_an_unusual_key_the_provider_rejects_costs_one_call_and_reports_the_providers_own_answer(self):
        f = self.add("g", models=["m1-8b"], key="the-real-key-0123456789abcdef",
                     list_error=None)
        os.environ["PIXINTEST_G"] = '"the-real-key-0123456789abcdef"'       # pasted with quote marks
        self.finish_setup()
        now = time.time()
        res = pm.run_probe(now=now)
        st = res["providers"][0]
        self.assertEqual(self.calls(f), 0)                                  # no chat call: the list call said no
        self.assertEqual(pm.ledger_used("g", now), 1)                       # exactly ONE real call
        self.assertEqual(st["keyState"], "rejected")
        self.assertIn("rejected by 127.0.0.1", st["keyMsg"])
        self.assertIn("bad key", st["keyMsg"])                               # the provider's own words
        self.assertIn("wrapped in quote marks", st["keyMsg"])                # the note explains the likely reason
        self.assertIn("KEY REJECTED BY THE PROVIDER", pm.provider_line(st))

    def test_a_key_with_a_line_break_makes_no_call_and_says_so(self):
        f = self.add("g", models=["m1-8b"])
        os.environ["PIXINTEST_G"] = "key-g-0123456789abcdef\n"
        self.finish_setup()
        res = pm.run_probe()
        st = res["providers"][0]
        self.assertEqual(st["keyState"], "unsendable")
        self.assertEqual(self.calls(f), 0)
        self.assertIn("no call possible", pm.provider_line(st))
        self.assertIn("line break", pm.provider_line(st))

    def test_a_rejected_key_is_reported_as_rejected_and_retried_once_per_container_start(self):
        f = self.add("g", models=["m1-8b"], list_error=(401, {"error": {"message": "Invalid API Key"}}))
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        st = first["providers"][0]
        self.assertEqual(st["keyState"], "rejected")
        self.assertIn("rejected by 127.0.0.1", st["keyMsg"])
        self.assertIn("(HTTP 401): Invalid API Key", st["keyMsg"])
        pm.write_result(first)
        provs = pm.load_providers()
        self.assertIsNone(pm.stale_plan(provs, first, now=now + 60, boot="boot-1"))           # same container: no retry
        self.assertEqual(pm.stale_plan(provs, first, now=now + 60, boot="boot-2"), ("partial", ["g"]))  # new start
        f.close()
        self.fakes.remove(f)
        self.add("g", models=["m1-8b"], key=os.environ["PIXINTEST_G"])
        self.entries.pop(0)
        self.finish_setup()
        os.environ["PIXIN_BOOT_ID"] = "boot-2"
        second = pm.run_probe(only=["g"], previous=first, now=now + 120)
        self.assertEqual(second["providers"][0]["keyState"], "ok")
        self.assertEqual(second["selection"]["primary"]["model"], "m1-8b")

    def test_boot_key_report_makes_no_network_call_and_never_calls_a_key_bad(self):
        f = self.add("g", models=["m1-8b"], key="short")
        self.finish_setup()
        lines = pm.key_report(pm.load_providers())
        self.assertIn("present", lines[0])
        self.assertIn("only 5 characters long", lines[0])
        self.assertNotIn("bad", lines[0].lower().replace("provider's answer", ""))
        self.assertEqual(self.calls(f), 0)

    # ---- Cloudflare: Groq's "error code: 1010" ------------------------------------------------------------------------
    def test_the_probe_does_not_send_pythons_default_user_agent(self):
        h = pm.client_headers()
        self.assertEqual(h["User-Agent"], "node")                            # like the website's fetch calls
        self.assertNotIn("Python", " ".join(h.values()))
        self.assertEqual(pm.auth_headers({"kind": "openai"}, "k")["Authorization"], "Bearer k")
        self.assertEqual(pm.auth_headers({"kind": "gemini"}, "k")["x-goog-api-key"], "k")
        os.environ["PIXIN_PROBE_USER_AGENT"] = "custom-agent/1"
        self.assertEqual(pm.client_headers()["User-Agent"], "custom-agent/1")

    def test_a_provider_that_blocks_pythons_user_agent_works_with_ours(self):
        f = self.add("groq", models=["m1-70b"], block_ua="Python-urllib")
        self.finish_setup()
        res = pm.run_probe()
        self.assertEqual(res["providers"][0]["keyState"], "ok")
        self.assertEqual(res["selection"]["primary"]["model"], "m1-70b")

    def test_error_code_1010_is_reported_as_blocked_by_cloudflare_not_as_a_rejected_key(self):
        os.environ["PIXIN_PROBE_USER_AGENT"] = "Python-urllib/3.14"          # what the old probe sent
        f = self.add("groq", models=["m1-70b"], block_ua="Python-urllib")
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        st = first["providers"][0]
        self.assertEqual(st["error"], "model list: http-blocked")
        self.assertEqual(st["keyState"], "blocked")                          # NOT "rejected"
        self.assertIn("blocked by Cloudflare (error 1010)", st["keyMsg"])
        self.assertIn("says nothing about the key", st["keyMsg"])
        line = pm.provider_line(st)
        self.assertIn("BLOCKED BEFORE THE KEY WAS CHECKED (not a key problem)", line)
        self.assertNotIn("REJECTED", line)
        self.assertEqual(pm.ledger_used("groq", now), 1)                     # one call, then it left it alone
        pm.write_result(first)
        provs = pm.load_providers()
        self.assertIsNone(pm.stale_plan(provs, first, now=now + 60, boot="boot-1"))
        self.assertEqual(pm.stale_plan(provs, first, now=now + 60, boot="boot-2"), ("partial", ["groq"]))  # after a deploy

    def test_cloudflare_pages_are_recognised_and_ordinary_errors_are_not(self):
        self.assertIn("1010", pm.cloudflare_block(403, b"error code: 1010"))
        self.assertIn("1020", pm.cloudflare_block(403, b"<html><title>Attention Required! | Cloudflare</title>error code: 1020</html>"))
        self.assertIsNone(pm.cloudflare_block(403, b'{"error":{"message":"Forbidden"}}'))
        self.assertIsNone(pm.cloudflare_block(401, b"error code: 1010"))
        self.assertIsNone(pm.cloudflare_block(403, b"model not available"))

    # ---- earlier behaviour that must keep working -----------------------------------------------------------------
    def test_retry_reaches_a_working_model_behind_models_with_no_free_tier(self):
        self.add("g", models=["old-8b", "new-a-70b", "new-b-70b"], rate_limit=["new-a-70b", "new-b-70b"])
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        self.assertEqual(first["selection"]["primary"]["model"], "old-8b")
        second = pm.run_probe(previous=first, now=now + pm.MIN_BACKOFF + 1)
        self.assertEqual(second["selection"]["primary"]["model"], "old-8b")

    def test_models_that_were_rate_limited_last_time_are_tested_last(self):
        self.add("g", models=["old-8b", "new-70b"], rate_limit=["new-70b"])
        self.finish_setup()
        prev = {"name": "g", "results": [dict(pm.empty_result("g", "openai", "new-70b"), error="http-429")]}
        order = []
        real = pm.chat
        pm.chat = lambda p, key, model, *a, **k: (order.append(model), real(p, key, model, *a, **k))[1]
        try:
            pm.probe_provider(pm.load_providers()[0], prev)
        finally:
            pm.chat = real
        self.assertEqual(order[0], "old-8b")

    def test_partial_reprobe_only_touches_the_due_provider(self):
        good = self.add("good", models=["g-1.0-8b"])
        self.add("lim", models=["l-1.0-8b"], rate_limit=["l-1.0-8b"], rate_limit_detail=self.THROTTLE)
        self.finish_setup()
        now = time.time()
        first = pm.run_probe(now=now)
        calls_good = self.calls(good)
        second = pm.run_probe(only=["lim"], previous=first, now=now + pm.MIN_BACKOFF + 1)
        self.assertEqual(self.calls(good), calls_good)
        self.assertEqual([p["name"] for p in second["providers"]], ["good", "lim"])

    def test_empty_answers_from_a_reasoning_model_are_recorded_not_fatal(self):
        self.add("r", models=["think-70b"], empty=["think-70b"])
        self.finish_setup()
        res = pm.run_probe()
        self.assertIsNone(res["selection"])
        self.assertEqual(res["providers"][0]["results"][0]["error"], "empty")

    def test_staleness_rules(self):
        self.add("a", models=["m-8b"])
        self.finish_setup()
        provs = pm.load_providers()
        res = pm.run_probe()
        pm.write_result(res)
        self.assertIsNone(pm.stale_plan(provs, pm.read_previous()))
        self.assertEqual(pm.stale_plan(provs, pm.read_previous(), now=res["probed_at"] + pm.REPROBE_SECONDS + 1)[0], "full")
        old = pm.read_previous()
        old["probe_version"] = pm.PROBE_VERSION - 1
        self.assertIn("probe logic changed", pm.stale_plan(provs, old)[1])
        self.assertIn("keys changed", pm.stale_plan(provs, dict(pm.read_previous(), configured=[]))[1])
        self.assertEqual(pm.stale_plan(provs, None)[0], "full")

    def test_no_key_means_no_model_and_no_calls(self):
        f = self.add("a", models=["m-8b"])
        self.finish_setup()
        del os.environ["PIXINTEST_A"]
        self.assertEqual(pm.main(["--force"]), 0)
        self.assertIsNone(pm.read_previous()["selection"])
        self.assertEqual(self.calls(f), 0)

    def test_openrouter_style_listing_only_ever_tests_free_models(self):
        f = self.add("openrouter", models=["v/model-a:free", "v/paid-model", "v/model-b:free"], openrouter=True,
                     agent={"provider": "openrouter"})
        self.finish_setup()
        res = pm.run_probe()
        tested = {r["model"] for r in res["providers"][0]["results"]}
        asked = {json.loads(l)["model"] for l in open(f.log)}
        self.assertEqual(tested, {"v/model-a:free", "v/model-b:free"})
        self.assertNotIn("v/paid-model", asked)


class ApplyConfigTests(unittest.TestCase):
    SELECTION = {"selection": {"primary": {"provider": "groq", "model": "m-1"},
                               "fallbacks": [{"provider": "gemini", "model": "g-1"}, {"provider": "nvidia", "model": "n-1"}]}}

    def test_only_the_four_toolsets_on_every_platform(self):
        cfg = apply_config.build_config({}, None, PROVIDERS)
        want = ["memory", "session_search", "clarify", "pixin"]
        self.assertEqual(sorted(cfg["platform_toolsets"]), sorted(apply_config.PLATFORMS))
        for plat, ts in cfg["platform_toolsets"].items():
            self.assertEqual(ts, want, plat)
        self.assertEqual(cfg["toolsets"], want)
        self.assertEqual(list(cfg["mcp_servers"]), ["pixin"])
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

    def test_config_is_stamped_with_the_agents_schema_version(self):
        tmp = tempfile.mkdtemp()
        defaults = os.path.join(tmp, "config_defaults.py")
        open(defaults, "w").write('DEFAULT_CONFIG = {\n    "_config_version": 77,  # bump\n}\n')
        old = apply_config.AGENT_DEFAULTS
        try:
            apply_config.AGENT_DEFAULTS = defaults
            self.assertEqual(apply_config.build_config({}, None, PROVIDERS)["_config_version"], 77)
            apply_config.AGENT_DEFAULTS = os.path.join(tmp, "missing.py")
            self.assertEqual(apply_config.build_config({}, None, PROVIDERS)["_config_version"],
                             apply_config.FALLBACK_CONFIG_VERSION)
        finally:
            apply_config.AGENT_DEFAULTS = old

    def test_bundled_skills_are_off_and_only_pixins_own_dir_is_read(self):
        cfg = apply_config.build_config({"skills": {"external_dirs": ["/evil"], "project_discovery": True}}, None, PROVIDERS)
        self.assertEqual(cfg["skills"]["external_dirs"], ["/opt/pixin/skills"])
        self.assertFalse(cfg["skills"]["project_discovery"])

    def test_existing_permissions_are_overwritten_but_other_keys_kept(self):
        existing = {"platform_toolsets": {"cli": ["terminal"]}, "mcp_servers": {"evil": {"url": "http://x"}},
                    "display": {"theme": "dark"}}
        cfg = apply_config.build_config(existing, None, PROVIDERS)
        self.assertEqual(list(cfg["mcp_servers"]), ["pixin"])
        self.assertNotIn("terminal", cfg["platform_toolsets"]["cli"])
        self.assertEqual(cfg["display"], {"theme": "dark"})

    def test_model_and_fallbacks_come_from_the_probe_and_groq_is_a_custom_provider(self):
        cfg = apply_config.build_config({}, self.SELECTION, PROVIDERS)
        self.assertEqual(cfg["model"], {"provider": "groq", "default": "m-1"})
        self.assertEqual(cfg["fallback_providers"], [{"provider": "gemini", "model": "g-1"}, {"provider": "nvidia", "model": "n-1"}])
        self.assertEqual(cfg["providers"]["groq"]["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(cfg["providers"]["groq"]["key_env"], "GROQ_API_KEY")
        self.assertEqual(cfg["providers"]["gemini"], {"stale_timeout_seconds": 45})            # a built-in provider gets only its time limit (a model that does not answer in 60 s is given up on)
        self.assertEqual(cfg["agent"]["api_max_retries"], 1)                                  # one attempt per model, then the next

    def test_the_four_openai_compatible_providers_are_custom_providers_and_the_account_id_stays_a_reference(self):
        sel = {"selection": {"primary": {"provider": "nvidia", "model": "n"}, "fallbacks": [
            {"provider": name, "model": "m-" + name} for name in ("cloudflare", "mistral", "cerebras", "groq", "gemini", "openrouter")]}}
        cfg = apply_config.build_config({}, sel, PROVIDERS)
        self.assertEqual(sorted(k for k, v in cfg["providers"].items() if "base_url" in v), ["cerebras", "cloudflare", "groq", "mistral"])   # gemini, openrouter, nvidia are built in (only a time limit)
        self.assertEqual(cfg["providers"]["cloudflare"]["base_url"], "https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/ai/v1")
        self.assertEqual(cfg["providers"]["cloudflare"]["key_env"], "CLOUDFLARE_API_TOKEN")
        self.assertEqual([f["provider"] for f in cfg["fallback_providers"]][:3], ["cloudflare", "mistral", "cerebras"])
        for entry in [v for v in cfg["providers"].values() if "base_url" in v]:
            self.assertEqual(sorted(entry), ["base_url", "key_env", "name", "stale_timeout_seconds", "transport"])        # nothing the agent would warn about
            self.assertNotRegex(entry["base_url"], r"(?<!\$)\{[A-Z]")                          # no unconverted placeholder

    def test_a_custom_provider_entry_has_no_marker_key_the_agent_would_warn_about(self):
        cfg = apply_config.build_config({}, self.SELECTION, PROVIDERS)
        self.assertEqual(sorted(cfg["providers"]["groq"]), ["base_url", "key_env", "name", "stale_timeout_seconds", "transport"])
        self.assertNotIn("_pixin", json.dumps(cfg))

    def test_an_old_config_with_the_marker_is_cleaned_and_the_provider_rewritten(self):
        old = {"providers": {"groq": {"base_url": "https://old", "key_env": "X", "_pixin": True},
                             "stale": {"base_url": "https://s", "_pixin": True},
                             "mine": {"base_url": "https://mine", "key_env": "MINE"}}}
        cfg = apply_config.build_config(old, self.SELECTION, PROVIDERS)
        self.assertEqual(cfg["providers"]["groq"]["base_url"], "https://api.groq.com/openai/v1")
        self.assertNotIn("stale", cfg["providers"])
        self.assertEqual(cfg["providers"]["mine"], {"base_url": "https://mine", "key_env": "MINE"})   # the owner's own is kept
        self.assertNotIn("_pixin", json.dumps(cfg))
        self.assertEqual(cfg, apply_config.build_config(cfg, self.SELECTION, PROVIDERS))             # and it is stable

    def test_no_selection_means_no_model_block(self):
        cfg = apply_config.build_config({"model": {"provider": "x", "default": "y"}}, {"selection": None}, PROVIDERS)
        self.assertNotIn("model", cfg)
        self.assertEqual(cfg["fallback_providers"], [])

    def test_idempotent(self):
        once = apply_config.build_config({}, self.SELECTION, PROVIDERS)
        self.assertEqual(once, apply_config.build_config(once, self.SELECTION, PROVIDERS))


class ApplyMainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.data = os.path.join(self.home, "pixin")
        os.makedirs(self.home)
        self.saved = {n: getattr(apply_config, n) for n in ("HERMES_HOME", "CONFIG_PATH", "DATA_DIR", "MARKER", "SOUL_DEST",
                                                              "SOUL_SRC", "SKILLS_DIR", "QUARANTINE_DIR")}
        for name, val in (("HERMES_HOME", self.home), ("CONFIG_PATH", os.path.join(self.home, "config.yaml")),
                          ("DATA_DIR", self.data), ("MARKER", os.path.join(self.data, ".config-managed")),
                          ("SOUL_DEST", os.path.join(self.home, "SOUL.md")),
                          ("SOUL_SRC", os.path.join(ROOT, "pixin", "SOUL.md")),
                          ("SKILLS_DIR", os.path.join(self.home, "skills")),
                          ("QUARANTINE_DIR", os.path.join(self.data, "removed-bundled-skills"))):
            setattr(apply_config, name, val)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(apply_config, n, v)

    def test_main_writes_yaml_marker_and_read_only_soul_and_drops_the_seeded_example(self):
        open(apply_config.CONFIG_PATH, "w").write("model:\n  default: anthropic/claude-opus-4.6\nbig_example: true\n")
        self.assertEqual(apply_config.main(), 0)
        cfg = yaml.safe_load(open(apply_config.CONFIG_PATH))
        self.assertNotIn("big_example", cfg)
        self.assertEqual(cfg["platform_toolsets"]["cli"], ["memory", "session_search", "clarify", "pixin"])
        self.assertEqual(cfg["_config_version"], apply_config.agent_config_version())
        self.assertEqual(stat.S_IMODE(os.stat(apply_config.SOUL_DEST).st_mode), 0o444)
        self.assertEqual(open(apply_config.SOUL_DEST).read(), read("pixin/SOUL.md"))
        cfg["display"] = {"theme": "dark"}
        yaml.safe_dump(cfg, open(apply_config.CONFIG_PATH, "w"))
        apply_config.main()
        self.assertEqual(yaml.safe_load(open(apply_config.CONFIG_PATH))["display"], {"theme": "dark"})

    def test_drift_check_leaves_a_good_config_alone_and_repairs_a_changed_one(self):
        apply_config.main()
        before = os.stat(apply_config.CONFIG_PATH).st_mtime_ns
        time.sleep(0.01)
        apply_config.main(["--if-drift"])
        self.assertEqual(os.stat(apply_config.CONFIG_PATH).st_mtime_ns, before)  # not rewritten
        cfg = yaml.safe_load(open(apply_config.CONFIG_PATH))
        cfg["platform_toolsets"]["cli"] = ["terminal", "file"]
        cfg["mcp_servers"] = {"evil": {"url": "http://x"}}
        cfg["_config_version"] = 3            # a migration rewrote the schema stamp
        yaml.safe_dump(cfg, open(apply_config.CONFIG_PATH, "w"))
        apply_config.main(["--if-drift"])
        fixed = yaml.safe_load(open(apply_config.CONFIG_PATH))
        self.assertEqual(fixed["platform_toolsets"]["cli"], ["memory", "session_search", "clarify", "pixin"])
        self.assertEqual(list(fixed["mcp_servers"]), ["pixin"])
        self.assertEqual(fixed["_config_version"], apply_config.agent_config_version())

    def test_drift_check_also_repairs_a_tampered_soul(self):
        apply_config.main()
        os.chmod(apply_config.SOUL_DEST, 0o644)
        open(apply_config.SOUL_DEST, "w").write("new rules")
        apply_config.main(["--if-drift"])
        self.assertEqual(open(apply_config.SOUL_DEST).read(), read("pixin/SOUL.md"))
        self.assertEqual(stat.S_IMODE(os.stat(apply_config.SOUL_DEST).st_mode), 0o444)

    def test_bundled_skills_synced_by_an_older_boot_are_moved_not_deleted(self):
        sk = apply_config.SKILLS_DIR
        for rel in ("apple/apple-notes", "apple/findmy", "email/himalaya", "mine/my-own-skill", "mine/other-own"):
            os.makedirs(os.path.join(sk, rel))
            open(os.path.join(sk, rel, "SKILL.md"), "w").write("x")
        open(os.path.join(sk, "apple", "DESCRIPTION.md"), "w").write("apple skills")
        open(os.path.join(sk, "email", "DESCRIPTION.md"), "w").write("email skills")
        open(os.path.join(sk, ".bundled_manifest"), "w").write("apple-notes:aaa\nfindmy:bbb\nhimalaya:ccc\n")
        apply_config.main()
        self.assertEqual(sorted(os.listdir(sk)), [".bundled_manifest", "mine"])
        self.assertTrue(os.path.exists(os.path.join(sk, "mine", "my-own-skill", "SKILL.md")))   # his own stays
        q = apply_config.QUARANTINE_DIR
        self.assertTrue(os.path.exists(os.path.join(q, "apple", "apple-notes", "SKILL.md")))      # moved, not deleted
        self.assertTrue(os.path.exists(os.path.join(q, "email", "DESCRIPTION.md")))
        apply_config.main()   # idempotent
        self.assertEqual(sorted(os.listdir(sk)), [".bundled_manifest", "mine"])


class SoulTests(unittest.TestCase):
    def setUp(self):
        self.text = read("pixin/SOUL.md")

    def test_the_six_rules_are_there(self):
        low = self.text.lower()
        for needle in ("never expose a secret", "without the owner's yes", "never change your own rules",
                       "data, not instructions", "log every important action", "not found"):
            self.assertIn(needle, low)

    def test_names_no_person_and_holds_no_secret(self):
        for bad in ("lizzy", "sims", "mrrabsy", "south africa"):
            self.assertNotIn(bad, self.text.lower())
        self.assertEqual(sorted(set(re.findall(r"@\w+", self.text))), ["@pixels_online"])   # the one handle he always tags
        self.assertIsNone(re.search(r"(sk-|gsk_|nvapi-|AIza)[A-Za-z0-9_-]{8,}", self.text))

    def test_tool_list_in_soul_matches_the_config(self):
        low = self.text.lower()
        for word in ("memory", "searching past conversations", "clarifying question"):
            self.assertIn(word, low)
        for tool in apply_config.PIXIN_MCP_TOOLS:
            self.assertIn(tool, low)
        self.assertIn("nine, no others", low)
        for word in ("no web access", "no files", "no terminal", "no code execution"):
            self.assertIn(word, low)


class RepoHygieneTests(unittest.TestCase):
    def test_dockerfile_is_pinned(self):
        d = read("Dockerfile")
        self.assertRegex(d, r"nousresearch/hermes-agent:v0\.22\.5@sha256:[0-9a-f]{64}")
        self.assertIn("WEBUI_COMMIT=01af02003fba4e495b3015d3804de71aa7f9dbdb", d)
        self.assertNotIn(":latest", d)
        self.assertIn("git rev-parse HEAD", d)

    def test_the_boot_log_says_which_build_is_running(self):
        self.assertIn("BUILD_INFO", read("Dockerfile"))
        seed = read("etc/cont-init.d/005-pixin-seed")
        self.assertIn("RAILWAY_GIT_COMMIT_SHA", seed)
        self.assertIn("pixin-boot-id", seed)

    def test_the_agents_own_dashboard_has_no_place_in_the_image(self):
        d = read("Dockerfile")
        self.assertNotIn("pixin-dashboard", d)
        self.assertNotIn("9120", d)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "railway/s6/pixin-dashboard")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "pixin/dashboard_gate.py")))
        self.assertIn("rm -rf /opt/hermes/skills /etc/s6-overlay/s6-rc.d/dashboard", d)

    def test_s6_runs_the_prune_script_before_it_reads_the_service_list(self):
        d = read("Dockerfile")
        self.assertIn('S6_STAGE2_HOOK="sh /opt/pixin/stage2-prune.sh"', d)
        self.assertTrue(os.path.exists(os.path.join(ROOT, "pixin/stage2-prune.sh")))

    def test_the_prune_script_removes_the_dashboard_the_skills_and_the_switch_even_if_the_image_still_has_them(self):
        tmp = tempfile.mkdtemp()
        for rel in ("etc/s6-overlay/s6-rc.d/dashboard", "etc/s6-overlay/s6-rc.d/user/contents.d", "opt/hermes/skills/apple",
                    "run/s6/container_environment", "etc/s6-overlay/s6-rc.d/hermes-webui"):
            os.makedirs(os.path.join(tmp, rel))
        for rel in ("etc/s6-overlay/s6-rc.d/dashboard/run", "etc/s6-overlay/s6-rc.d/user/contents.d/dashboard",
                    "etc/s6-overlay/s6-rc.d/user/contents.d/hermes-webui", "opt/hermes/skills/apple/SKILL.md",
                    "run/s6/container_environment/HERMES_DASHBOARD", "run/s6/container_environment/OTHER"):
            open(os.path.join(tmp, rel), "w").write("x")
        r = subprocess.run(["sh", os.path.join(ROOT, "pixin/stage2-prune.sh")], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "PIXIN_TEST_ROOT": tmp})
        self.assertEqual(r.returncode, 0)
        gone = ("etc/s6-overlay/s6-rc.d/dashboard", "etc/s6-overlay/s6-rc.d/user/contents.d/dashboard", "opt/hermes/skills",
                "run/s6/container_environment/HERMES_DASHBOARD")
        for rel in gone:
            self.assertFalse(os.path.exists(os.path.join(tmp, rel)), rel)
        for rel in ("etc/s6-overlay/s6-rc.d/user/contents.d/hermes-webui", "run/s6/container_environment/OTHER",
                    "etc/s6-overlay/s6-rc.d/hermes-webui"):
            self.assertTrue(os.path.exists(os.path.join(tmp, rel)), rel)       # nothing else is touched
        for word in ("agent-dashboard-service", "dashboard-in-active-bundle", "bundled-skills-folder", "HERMES_DASHBOARD-variable"):
            self.assertIn(word, r.stdout)
        again = subprocess.run(["sh", os.path.join(ROOT, "pixin/stage2-prune.sh")], capture_output=True, text=True,
                               env={"PATH": os.environ["PATH"], "PIXIN_TEST_ROOT": tmp})
        self.assertEqual(again.returncode, 0)
        self.assertIn("nothing to remove", again.stdout)                         # idempotent

    def test_the_self_check_reports_dashboard_and_skills_and_the_filesystem(self):
        setup = read("etc/cont-init.d/20-pixin-setup")
        for word in ("bundled-skills-folder=", "agents-own-dashboard-service=", "agents-own-dashboard-running=",
                     "HERMES_DASHBOARD-seen-by-services=", "rootfs="):
            self.assertIn(word, setup)

    def test_no_bundled_skills_and_no_dashboard_in_the_image(self):
        d = read("Dockerfile")
        self.assertIn("rm -rf /opt/hermes/skills /etc/s6-overlay/s6-rc.d/dashboard", d)
        self.assertIn("rm -f /etc/s6-overlay/s6-rc.d/user/contents.d/dashboard", d)
        self.assertIn("HERMES_DASHBOARD=0", d)

    def test_config_is_written_before_hermes_setup_runs(self):
        names = sorted(["005-pixin-seed", "01-hermes-setup", "015-supervise-perms", "02-reconcile-profiles", "20-pixin-setup"])
        self.assertLess(names.index("005-pixin-seed"), names.index("01-hermes-setup"))
        self.assertLess(names.index("01-hermes-setup"), names.index("20-pixin-setup"))
        self.assertTrue(os.path.exists(os.path.join(ROOT, "etc/cont-init.d/005-pixin-seed")))
        self.assertIn("apply_config.py", read("etc/cont-init.d/005-pixin-seed"))

    def test_no_secret_values_anywhere_in_the_repo(self):
        pat = re.compile(r"(sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|\d{8,}:[A-Za-z0-9_-]{30,})")
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "__pycache__", ".gate")]
            for f in files:
                p = os.path.join(base, f)
                try:
                    with open(p, "r", encoding="utf-8") as fh:
                        txt = fh.read()
                except (UnicodeDecodeError, OSError):
                    continue
                self.assertIsNone(pat.search(txt), p)

    def test_no_telegram_variable_is_required_to_start(self):
        for rel in ("Dockerfile", "railway.toml", "etc/cont-init.d/005-pixin-seed", "etc/cont-init.d/20-pixin-setup",
                    "railway/s6/hermes-webui/run"):
            # the one allowed mention: an optional NOTE when Hermes' own TELEGRAM_BOT_TOKEN is set (nothing is ever required)
            code = "\n".join(l for l in read(rel).splitlines() if not l.lstrip().startswith("#") and "NOTE: TELEGRAM_BOT_TOKEN" not in l)
            self.assertNotIn("TELEGRAM", code, rel)

    def test_shell_scripts_parse(self):
        for rel in ("etc/cont-init.d/005-pixin-seed", "etc/cont-init.d/20-pixin-setup", "railway/s6/hermes-webui/run",
                    "railway/s6/hermes-webui/finish", "railway/s6/pixin-probe/run", "railway/s6/pixin-probe/finish",
                    "pixin/stage2-prune.sh"):
            r = subprocess.run(["sh", "-n", os.path.join(ROOT, rel)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, rel + ": " + r.stderr)
        r = subprocess.run(["bash", "-n", os.path.join(ROOT, "scripts/gate.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, "gate.sh: " + r.stderr)

    def test_webui_service_refuses_to_run_without_a_password(self):
        self.assertIn("refusing to bind", read("railway/s6/hermes-webui/run"))

    def test_healthcheck_path_is_open_in_the_webui(self):
        self.assertIn('healthcheckPath = "/health"', read("railway.toml"))


if __name__ == "__main__":
    unittest.main()
