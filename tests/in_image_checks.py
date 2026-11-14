"""Checks that run INSIDE the Pixin image, against the pinned Hermes Agent itself (not a copy of its logic).

  managed  : HERMES_HOME holds the config written by pixin/apply_config.py
  control  : HERMES_HOME holds a config with auxiliary.free_only OFF; proves the paid-lane check can fail

Run by scripts/gate.sh. Prints PASS/FAIL lines and exits non-zero on any FAIL.
"""
import json
import os
import sys

sys.path.insert(0, "/opt/hermes")
mode = sys.argv[1]
fails = []


def check(name, ok, extra=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + extra)
    if not ok:
        fails.append(name)


os.environ["OPENROUTER_API_KEY"] = "test-key-123456"

from agent import auxiliary_client as ac  # noqa: E402

if mode == "managed":
    from hermes_cli.config import load_config_readonly  # noqa: E402
    from hermes_cli.config_version_stamp import check_config_version  # noqa: E402
    from hermes_cli.runtime_provider import resolve_runtime_provider  # noqa: E402
    from hermes_cli.tools_config import _get_platform_tools  # noqa: E402

    cur, latest = check_config_version()
    check("config schema stamp equals the agent's own version (no migration needed)", cur == latest, " (%s vs %s)" % (cur, latest))

    cfg = load_config_readonly()
    want = {"memory", "session_search", "clarify", "pixin"}
    for plat in ("cli", "telegram", "api_server"):
        got = set(_get_platform_tools(cfg, plat))
        check("agent resolves exactly memory,session_search,clarify,pixin for %s" % plat, got == want, " (got %s)" % sorted(got))

    free_only, default_model = ac._aux_openrouter_settings()
    check("auxiliary.free_only is ON and the default OpenRouter fallback is a :free model",
          free_only is True and default_model.endswith(":free"), " (%s)" % default_model)
    client, model = ac._try_openrouter(model="google/gemini-3.6-flash")
    check("a PAID OpenRouter fallback model is refused (no client is built)", client is None and model is None)
    client, model = ac._try_openrouter(model="vendor/some-model:free")
    check("a :free OpenRouter model is allowed", client is not None and model == "vendor/some-model:free")

    providers = {p["name"]: p for p in json.load(open("/opt/pixin/providers.json"))["providers"]}
    os.environ["CLOUDFLARE_ACCOUNT_ID"] = "acc123"
    for name in ("nvidia", "mistral", "gemini", "cerebras", "cloudflare", "openrouter", "groq", "ghmodels"):
        p = providers[name]
        os.environ[p["keyEnv"]] = "test-key-123456"
        agent_name = p["agent"]["provider"]
        r = resolve_runtime_provider(requested=agent_name)
        want = p["baseUrl"].replace("{CLOUDFLARE_ACCOUNT_ID}", "acc123")       # the account id is filled in by the agent from the environment
        check("%s resolves in the agent to %s with a key from %s" % (name, want, p["keyEnv"]),
              r.get("base_url", "").rstrip("/") == want.rstrip("/") and bool(r.get("api_key")),
              " (got %s)" % r.get("base_url"))
    os.environ.pop("GEMINI_API_KEY", None)
    os.environ["GOOGLE_API_KEY"] = "test-key-123456"
    r = resolve_runtime_provider(requested="gemini")
    check("Gemini also accepts GOOGLE_API_KEY", bool(r.get("api_key")))

elif mode == "control":
    free_only, _ = ac._aux_openrouter_settings()
    check("control: free_only is OFF in this config", free_only is False)
    client, model = ac._try_openrouter(model="google/gemini-3.6-flash")
    check("control: with free_only off the same PAID model is allowed, so the check above can fail",
          client is not None and model == "google/gemini-3.6-flash")

sys.exit(1 if fails else 0)
