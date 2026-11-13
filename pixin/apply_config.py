#!/usr/bin/env python3
"""Apply Pixin's managed settings to Hermes' config.yaml and install SOUL.md.

Runs as root at every boot (and after every probe) on the agent's own Python (which has PyYAML).

MANAGED keys are rewritten every time, so a restart always puts Pixin back to his approved
permissions: the four toolsets, no MCP servers, no paid fallback, the probed model and fallbacks.
Everything else in config.yaml is left as it is. The first time (no marker file), the 1,400-line
example config that Hermes seeds is dropped and a clean file is started.

SOUL.md is copied in read-only (root-owned, mode 0444): Pixin cannot rewrite his own rules.
"""
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR", os.path.join(HERMES_HOME, "pixin"))
CONFIG_PATH = os.path.join(HERMES_HOME, "config.yaml")
SOUL_SRC = os.environ.get("PIXIN_SOUL_SRC", os.path.join(HERE, "SOUL.md"))
SOUL_DEST = os.path.join(HERMES_HOME, "SOUL.md")
MARKER = os.path.join(DATA_DIR, ".config-managed")

# The only tools Pixin has in P1. Names are Hermes Agent v0.22.5 toolset names.
PIXIN_TOOLSETS = ["memory", "todo", "session_search", "clarify"]
TERMINAL_BACKEND_OFF = "docker"  # any value except "local"/"" makes the WebUI terminal refuse to start
PLATFORMS = ["cli", "telegram", "discord", "whatsapp", "slack", "signal", "qqbot", "teams", "google_chat",
             "api_server"]


def load_yaml_module():
    import yaml  # PyYAML ships in the agent venv
    return yaml


def read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def providers_by_name():
    path = os.environ.get("PIXIN_PROVIDERS_FILE") or os.path.join(HERE, "providers.json")
    raw = read_json(path) or {}
    return {p["name"]: p for p in raw.get("providers", []) if isinstance(p, dict) and p.get("name")}


def build_config(existing, models, providers):
    """Return the new config dict. Pure function: no file access (unit-tested)."""
    cfg = dict(existing) if isinstance(existing, dict) else {}

    cfg["platform_toolsets"] = {plat: list(PIXIN_TOOLSETS) for plat in PLATFORMS}
    cfg["toolsets"] = list(PIXIN_TOOLSETS)
    cfg["mcp_servers"] = {}
    cfg["memory"] = dict(cfg.get("memory") or {}, memory_enabled=True, user_profile_enabled=True)
    cfg["curator"] = dict(cfg.get("curator") or {}, enabled=False)

    # Switch off the WebUI's embedded terminal. The pinned WebUI (01af020) refuses to start it, with HTTP 400 and
    # no shell spawned, whenever terminal.backend is anything other than "local"
    # (api/routes.py _handle_terminal_start -> api/workspace.py _is_remote_terminal_backend). Pixin's own
    # terminal toolset is off, so this backend is never used for anything else.
    cfg["terminal"] = dict(cfg.get("terminal") or {}, backend=TERMINAL_BACKEND_OFF)

    tools = dict(cfg.get("tools") or {})
    tool_search = dict(tools.get("tool_search") or {})
    tool_search["enabled"] = "off"  # no tool_search / tool_call bridge: only the four toolsets exist
    tools["tool_search"] = tool_search
    cfg["tools"] = tools

    aux = dict(cfg.get("auxiliary") or {})
    aux["free_only"] = True  # never use a paid OpenRouter lane for background work
    cfg["auxiliary"] = aux

    selection = (models or {}).get("selection") if isinstance(models, dict) else None
    custom = {}
    if selection:
        chosen = [selection["primary"]] + list(selection.get("fallbacks") or [])
        for entry in chosen:
            spec = (providers.get(entry["provider"]) or {}).get("agent") or {}
            if spec.get("custom"):
                p = providers[entry["provider"]]
                custom[spec["provider"]] = {"name": spec["provider"], "base_url": p["baseUrl"],
                                            "key_env": p["keyEnv"], "transport": "openai_chat"}

        def agent_name(entry):
            spec = (providers.get(entry["provider"]) or {}).get("agent") or {}
            return spec.get("provider", entry["provider"])

        cfg["model"] = {"provider": agent_name(selection["primary"]), "default": selection["primary"]["model"]}
        cfg["fallback_providers"] = [{"provider": agent_name(e), "model": e["model"]}
                                     for e in selection.get("fallbacks") or []]
    else:
        cfg.pop("model", None)
        cfg["fallback_providers"] = []

    prov = dict(cfg.get("providers") or {}) if isinstance(cfg.get("providers"), dict) else {}
    for name in list(prov):
        if isinstance(prov[name], dict) and prov[name].get("_pixin"):
            del prov[name]
    for name, entry in custom.items():
        prov[name] = dict(entry, _pixin=True)
    cfg["providers"] = prov
    return cfg


def atomic_write(path, text, mode, owner=None):
    tmp = path + ".pixin-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, mode)
    if owner:
        try:
            os.chown(tmp, owner[0], owner[1])
        except OSError:
            pass
    os.replace(tmp, path)


def hermes_owner():
    try:
        import pwd
        pw = pwd.getpwnam("hermes")
        return (pw.pw_uid, pw.pw_gid)
    except (ImportError, KeyError):
        return None


def install_soul(owner):
    with open(SOUL_SRC, "r", encoding="utf-8") as fh:
        text = fh.read()
    # root-owned and read-only: the hermes user (the agent) cannot edit it in place
    atomic_write(SOUL_DEST, text, 0o444, owner=(0, owner[1]) if owner else None)


def main():
    yaml = load_yaml_module()
    owner = hermes_owner()
    os.makedirs(DATA_DIR, exist_ok=True)
    if owner:
        os.chown(DATA_DIR, owner[0], owner[1])

    existing = {}
    if os.path.exists(MARKER) and os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            existing = yaml.safe_load(fh) or {}

    models = read_json(os.path.join(DATA_DIR, "models.json"))
    cfg = build_config(existing, models, providers_by_name())
    text = ("# Managed by Pixin (pixin/apply_config.py). The toolsets, model, fallbacks and providers blocks\n"
            "# are rewritten on every boot. Change them in the pixin repo, not here.\n"
            + yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False))
    atomic_write(CONFIG_PATH, text, 0o640, owner=owner)
    atomic_write(MARKER, "applied %d\n" % int(time.time()), 0o644, owner=owner)
    install_soul(owner)
    sel = (models or {}).get("selection") if isinstance(models, dict) else None
    print("[pixin-config] applied: toolsets=%s model=%s" % (
        ",".join(PIXIN_TOOLSETS),
        "%s/%s" % (sel["primary"]["provider"], sel["primary"]["model"]) if sel else "none yet"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
