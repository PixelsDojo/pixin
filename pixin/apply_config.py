#!/usr/bin/env python3
"""Apply Pixin's managed settings to Hermes' config.yaml and install SOUL.md.

Runs as root at every boot (and after every probe) on the agent's own Python (which has PyYAML).

MANAGED keys are rewritten every time, so a restart always puts Pixin back to his approved
permissions: the four toolsets plus Pixin's own wiki tools (one MCP server, seven tools, nothing else), no paid
fallback, the probed model and fallbacks.
Everything else in config.yaml is left as it is. The first time (no marker file), the 1,400-line
example config that Hermes seeds is dropped and a clean file is started.

SOUL.md is copied in read-only (root-owned, mode 0444): Pixin cannot rewrite his own rules.
"""
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chain_roles  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR", os.path.join(HERMES_HOME, "pixin"))
CONFIG_PATH = os.path.join(HERMES_HOME, "config.yaml")
SOUL_SRC = os.environ.get("PIXIN_SOUL_SRC", os.path.join(HERE, "SOUL.md"))
SOUL_DEST = os.path.join(HERMES_HOME, "SOUL.md")
MARKER = os.path.join(DATA_DIR, ".config-managed")
SKILLS_DIR = os.path.join(HERMES_HOME, "skills")
QUARANTINE_DIR = os.path.join(DATA_DIR, "removed-bundled-skills")
AGENT_DEFAULTS = os.environ.get("PIXIN_AGENT_DEFAULTS", "/opt/hermes/hermes_cli/config_defaults.py")
FALLBACK_CONFIG_VERSION = 51  # Hermes Agent v0.22.5; the real value is read from the agent's own source
PIXIN_SKILLS_DIR = "/opt/pixin/skills"  # Pixin's own skills (read-only, in the image); none yet

# The only tools Pixin has. Names are Hermes Agent v0.22.5 toolset names. The four built-in ones, plus "pixin":
# his own wiki tools (one MCP server, below). The model sees exactly twelve tools: clarify, memory, session_search
# (the three built-in ones; "todo" was dropped to save about 340 tokens on every call), the five wiki tools, draft_x_post,
# the read-only pixin_status, and behaviour_read / behaviour_write (only the behaviour folder).
# Today's date is not a tool: the pixin-clock plugin adds it to every turn (pre_llm_call hook).
BASE_TOOLSETS = ["memory", "session_search", "clarify"]
PIXIN_TOOLSETS = BASE_TOOLSETS + ["pixin"]
PIXIN_MCP_SERVER = "pixin"
PIXIN_MCP_COMMAND = "/opt/hermes/.venv/bin/python"
PIXIN_MCP_SCRIPT = "/opt/pixin/pixin_mcp.py"
PIXIN_MCP_TOOLS = ["wiki_search", "wiki_read", "game_lookup", "wiki_create_draft", "list_my_drafts", "draft_x_post", "pixin_status", "behaviour_read", "behaviour_write"]
PLUGINS_SRC = os.path.join(HERE, "plugins")                     # Pixin's own plugins (the date line on every turn), copied into HERMES_HOME/plugins
PLUGINS_DEST = os.path.join(HERMES_HOME, "plugins")
PIXIN_PLUGINS = ["pixin-clock", "pixin-chain"]


def pixin_mcp_servers():
    """The ONE MCP server Pixin has. Only the two variables it needs are passed on, as ${VAR} references: the secret
    VALUE is never written into config.yaml. tools.include is a whitelist of the six tools; no resources, no prompts."""
    return {PIXIN_MCP_SERVER: {
        "command": PIXIN_MCP_COMMAND,
        "args": [PIXIN_MCP_SCRIPT],
        "env": {"PIXIN_WIKI_TOKEN": "${PIXIN_WIKI_TOKEN}", "PIXIN_WIKI_BASE_URL": "${PIXIN_WIKI_BASE_URL}"},
        "tools": {"include": list(PIXIN_MCP_TOOLS), "resources": False, "prompts": False},
        "timeout": 40,
        "connect_timeout": 40,
    }}

TERMINAL_BACKEND_OFF = "docker"  # any value except "local"/"" makes the WebUI terminal refuse to start
PLATFORMS = ["cli", "telegram", "discord", "whatsapp", "slack", "signal", "qqbot", "teams", "google_chat",
             "api_server"]


def agent_config_version():
    """The config schema version of the Hermes Agent in this image, read from its source text (no import: an
    import at this early boot step could create root-owned files in the volume)."""
    try:
        with open(AGENT_DEFAULTS, "r", encoding="utf-8") as fh:
            m = re.search(r'"_config_version":\s*(\d+)', fh.read())
        if m:
            return int(m.group(1))
    except OSError:
        pass
    return FALLBACK_CONFIG_VERSION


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


def build_config(existing, models, providers, marks=None):
    """Return the new config dict. Pure function: no file access (unit-tested). marks: {"provider|model": until} the chat marked as not answering (chain_roles): those models go to the END of the chain."""
    cfg = dict(existing) if isinstance(existing, dict) else {}
    marks = marks or {}

    # Stamp the current schema version: an unstamped config makes Hermes "migrate" it from 0 on every boot.
    cfg["_config_version"] = agent_config_version()
    cfg["platform_toolsets"] = {plat: list(PIXIN_TOOLSETS) for plat in PLATFORMS}
    cfg["toolsets"] = list(PIXIN_TOOLSETS)
    cfg["mcp_servers"] = pixin_mcp_servers()
    cfg["memory"] = dict(cfg.get("memory") or {}, memory_enabled=True, user_profile_enabled=True, write_approval=False)       # memory ON; write_approval OFF (a staged write could only be reviewed in the CLI or dashboard, which Pixin does not have)
    cfg["plugins"] = dict(cfg.get("plugins") or {}, enabled=list(PIXIN_PLUGINS))                                         # only Pixin's own plugin runs
    cfg["curator"] = dict(cfg.get("curator") or {}, enabled=False)

    # Switch off the WebUI's embedded terminal. The pinned WebUI (01af020) refuses to start it, with HTTP 400 and
    # no shell spawned, whenever terminal.backend is anything other than "local"
    # (api/routes.py _handle_terminal_start -> api/workspace.py _is_remote_terminal_backend). Pixin's own
    # terminal toolset is off, so this backend is never used for anything else.
    cfg["terminal"] = dict(cfg.get("terminal") or {}, backend=TERMINAL_BACKEND_OFF)

    # No bundled skills (they are not even in this image). Only Pixin's own skills directory is read, and the
    # skills toolset is off in P1 anyway.
    skills = dict(cfg.get("skills") or {})
    skills["external_dirs"] = [PIXIN_SKILLS_DIR]
    skills["project_discovery"] = False
    skills["write_approval"] = False
    cfg["skills"] = skills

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
        chosen = [e for e in ([selection.get("primary")] + list(selection.get("fallbacks") or [])) if e and e.get("provider") != "gemini"]
        if not chosen:
            selection = None
    if selection:
        for entry in chosen:
            spec = (providers.get(entry["provider"]) or {}).get("agent") or {}
            if spec.get("custom"):
                p = providers[entry["provider"]]
                # {NAME} in a base URL (Cloudflare's account id) becomes ${NAME}: Hermes fills it from the environment when it reads
                # the config, so the value itself is never written into config.yaml
                custom[spec["provider"]] = {"name": spec["provider"], "base_url": re.sub(r"\{([A-Z][A-Z0-9_]*)\}", r"${\1}", p["baseUrl"]),
                                            "key_env": p["keyEnv"], "transport": "openai_chat"}

        def agent_name(entry):
            spec = (providers.get(entry["provider"]) or {}).get("agent") or {}
            return spec.get("provider", entry["provider"])

        ordered = chain_roles.demote(chosen, marks, agent_name)      # a model that did not answer goes last for a while; Gemini is already removed
        cfg["model"] = {"provider": agent_name(ordered[0]), "default": ordered[0]["model"]}
        cfg["fallback_providers"] = [{"provider": agent_name(e), "model": e["model"]} for e in ordered[1:]]
        stale = chain_roles.chat_stale_seconds()
    else:
        cfg.pop("model", None)
        cfg["fallback_providers"] = []
        stale = None

    # Providers Pixin manages are the custom ones named in providers.json (Groq, ...). They are rewritten from scratch each
    # time; no marker key is stored in the entry (the agent warns about unknown keys). A leftover entry from an older
    # version that still carries the old "_pixin" marker is dropped too.
    prov = dict(cfg.get("providers") or {}) if isinstance(cfg.get("providers"), dict) else {}
    ours = {((x.get("agent") or {}).get("provider")) for x in providers.values() if (x.get("agent") or {}).get("custom")}
    for name in list(prov):
        if name in ours or (isinstance(prov[name], dict) and prov[name].get("_pixin")):
            del prov[name]
    for name, entry in custom.items():
        prov[name] = dict(entry)
    if stale:                                                          # a model that does not answer in this many seconds is given up on (Hermes: next model), instead of waiting minutes
        for entry in (chosen if selection else []):
            nm = ((providers.get(entry["provider"]) or {}).get("agent") or {}).get("provider", entry["provider"])
            prov[nm] = dict(prov.get(nm) or {}, stale_timeout_seconds=stale)
        agent = dict(cfg.get("agent") or {})
        agent["api_max_retries"] = 1                                    # one attempt per model, then the next one (the default is 3 attempts with minutes of waiting)
        cfg["agent"] = agent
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


def install_plugins(owner, src=None, dest=None):
    """Copy Pixin's own plugins into HERMES_HOME/plugins (root-owned, read-only for the agent). Only the plugins named in PIXIN_PLUGINS; a removed one is deleted.
    -> the names installed."""
    src, dest = src or PLUGINS_SRC, dest or PLUGINS_DEST
    os.makedirs(dest, exist_ok=True)
    done = []
    for name in PIXIN_PLUGINS:
        s, d = os.path.join(src, name), os.path.join(dest, name)
        if not os.path.isdir(s):
            continue
        shutil.rmtree(d, ignore_errors=True)
        for root, dirs, files in os.walk(s):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            rel = os.path.relpath(root, s)
            target = d if rel == "." else os.path.join(d, rel)
            os.makedirs(target, exist_ok=True)
            os.chmod(target, 0o755)
            for f in files:
                if f.endswith(".pyc"):
                    continue
                with open(os.path.join(root, f), "r", encoding="utf-8") as fh:
                    atomic_write(os.path.join(target, f), fh.read(), 0o644, owner=(0, owner[1]) if owner else None)
        done.append(name)
    if os.path.isdir(dest):                                                    # a plugin of an older release that is no longer listed
        for entry in os.listdir(dest):
            if entry.startswith("pixin-") and entry not in PIXIN_PLUGINS:
                shutil.rmtree(os.path.join(dest, entry), ignore_errors=True)
    return done


def plugins_are_current(src=None, dest=None):
    src, dest = src or PLUGINS_SRC, dest or PLUGINS_DEST
    for name in PIXIN_PLUGINS:
        s = os.path.join(src, name)
        if not os.path.isdir(s):
            continue
        for root, dirs, files in os.walk(s):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if f.endswith(".pyc"):
                    continue
                other = os.path.join(dest, name, os.path.relpath(os.path.join(root, f), s))
                try:
                    with open(os.path.join(root, f), "rb") as a, open(other, "rb") as b:
                        if a.read() != b.read():
                            return False
                except OSError:
                    return False
    return True


def soul_is_current():
    try:
        with open(SOUL_SRC, "r", encoding="utf-8") as fh:
            want = fh.read()
        with open(SOUL_DEST, "r", encoding="utf-8") as fh:
            have = fh.read()
        return want == have and (os.stat(SOUL_DEST).st_mode & 0o777) == 0o444
    except OSError:
        return False


def _has_skill(path):
    for _, _, files in os.walk(path):
        if "SKILL.md" in files:
            return True
    return False


def quarantine_bundled_skills(skills_dir, dest_dir, owner=None):
    """Move the bundled skills that an earlier boot synced into the volume out of skills/.

    Only names listed in the sync manifest (.bundled_manifest) are touched, and they are MOVED (not deleted) into
    dest_dir, so nothing is lost. A category folder left with no skill in it is moved too. Skills Pixin wrote
    himself are not in the manifest and stay. Safe to run on every boot. Returns the list of moved paths."""
    manifest = os.path.join(skills_dir, ".bundled_manifest")
    names = set()
    try:
        with open(manifest, "r", encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    names.add(line.split(":", 1)[0].strip())
    except OSError:
        return []
    if not names or not os.path.isdir(skills_dir):
        return []
    moved = []

    def merge_move(src, dest):
        """Move src to dest; if dest is already a folder (an earlier move put a sibling there), merge into it."""
        if os.path.isdir(src) and os.path.isdir(dest):
            for child in os.listdir(src):
                merge_move(os.path.join(src, child), os.path.join(dest, child))
            os.rmdir(src)
            return
        if os.path.exists(dest):
            dest = dest + "-" + str(int(time.time()))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)

    def move(src):
        rel = os.path.relpath(src, skills_dir)
        merge_move(src, os.path.join(dest_dir, rel))
        moved.append(rel)

    for root, dirs, files in list(os.walk(skills_dir)):
        rel = os.path.relpath(root, skills_dir)
        depth = 0 if rel == "." else len(rel.split(os.sep))
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if depth > 3:
            dirs[:] = []
            continue
        if depth >= 1 and os.path.basename(root) in names and "SKILL.md" in files:
            dirs[:] = []
            if os.path.exists(root):
                move(root)
    for entry in sorted(os.listdir(skills_dir)):
        path = os.path.join(skills_dir, entry)
        if os.path.isdir(path) and not entry.startswith(".") and not _has_skill(path):
            move(path)
    if moved and owner and os.path.isdir(dest_dir):
        for base, dirs, files in os.walk(dest_dir):
            for name in dirs + files:
                try:
                    os.chown(os.path.join(base, name), owner[0], owner[1])
                except OSError:
                    pass
    return moved


def load_inputs(yaml):
    existing = {}
    if os.path.exists(MARKER) and os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            existing = yaml.safe_load(fh) or {}
    models = read_json(os.path.join(DATA_DIR, "models.json"))
    return existing, models


def render(yaml, cfg):
    return ("# Managed by Pixin (pixin/apply_config.py). The toolsets, mcp_servers, terminal, skills, model, fallbacks and\n"
            "# providers blocks are rewritten on every boot (and a drift check puts them back within a minute).\n"
            "# Change them in the pixin repo, not here.\n"
            + yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False))


def status_line(models):
    sel = (models or {}).get("selection") if isinstance(models, dict) else None
    model = ("%s/%s" % (sel["primary"]["provider"], sel["primary"]["model"])) if sel else "none yet"
    return ("[pixin-config] applied: schema=%d toolsets=%s mcp=pixin(wiki + behaviour files only) terminal=off bundled-skills=off dashboard=off model=%s "
            "paid-lane=BLOCKED (auxiliary.free_only=true; only :free OpenRouter models are ever selected)" % (
                agent_config_version(), ",".join(PIXIN_TOOLSETS), model))


def drifted(yaml):
    """True when config.yaml or SOUL.md differs from what Pixin manages (edited, or rewritten by a migration)."""
    existing, models = load_inputs(yaml)
    if not os.path.exists(CONFIG_PATH) or not os.path.exists(MARKER):
        return True
    return build_config(existing, models, providers_by_name(), chain_roles.read_marks()) != existing or not soul_is_current() or not plugins_are_current()


# Which variables the self-knowledge tools may report: NAMES that are set / not set (never values), and a few settings that are not secret (their values). Written at every boot,
# because the tool process has a filtered environment and cannot see the real one.
TRACKED_VARS = ["HERMES_WEBUI_PASSWORD", "PORT", "TZ", "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
                "PIXIN_WIKI_TOKEN", "PIXIN_WIKI_BASE_URL", "PIXIN_TELEGRAM_BOT_TOKEN", "PIXIN_TELEGRAM_CHAT_ID", "XFLUX_API_KEY", "PIXIN_RUN_ONCE", "PIXIN_NIGHT", "PIXIN_X_HANDLE", "PIXIN_OWNER_X_HANDLE",
                "PIXIN_NEWS_FEED_URL", "PIXIN_COMMUNITY_EVERY", "PIXIN_BEGINNER_TIP_EVERY_WEEKS", "PIXIN_NIGHT_DAILY_CALLS", "XFLUX_DAILY_CAP", "PIXIN_LLM_SKIP_MINUTES", "PIXIN_LLM_LONG_TIMEOUT",
                "GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN", "GDRIVE_ROOT_FOLDER_ID",
                "X_POSTING", "X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN", "X_ACCESS_TOKEN",
                "X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN_SECRET",
                "PIXELSDOJO_SITE_URL", "PIXIN_MENTION_AUTO_REPLY", "PIXIN_AUTO_APPROVE"]
PLAIN_SETTINGS = ["TZ", "PIXIN_RUN_ONCE", "PIXIN_NIGHT", "PIXIN_X_HANDLE", "PIXIN_OWNER_X_HANDLE", "PIXIN_COMMUNITY_EVERY", "PIXIN_BEGINNER_TIP_EVERY_WEEKS", "PIXIN_NIGHT_DAILY_CALLS", "XFLUX_DAILY_CAP",
                  "PIXIN_LLM_SKIP_MINUTES", "PIXIN_LLM_LONG_TIMEOUT", "X_POSTING", "PIXELSDOJO_SITE_URL", "PIXIN_MENTION_AUTO_REPLY", "PIXIN_AUTO_APPROVE"]


def env_info(environ=None):
    env = os.environ if environ is None else environ
    names = TRACKED_VARS + [k for k in sorted(env) if k.endswith("_API_KEY") and k not in TRACKED_VARS]
    have = [n for n in names if (env.get(n) or "").strip()]
    return {"written": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "set": have, "unset": [n for n in names if n not in have],
            "values": {n: (env.get(n) or "").strip()[:80] for n in PLAIN_SETTINGS if (env.get(n) or "").strip()}}


def write_env_info(owner=None):
    atomic_write(os.path.join(DATA_DIR, "env-info.json"), json.dumps(env_info()), 0o644, owner=owner)


def main(argv=()):
    yaml = load_yaml_module()
    owner = hermes_owner()
    if "--if-drift" in argv and not drifted(yaml):
        return 0
    os.makedirs(DATA_DIR, exist_ok=True)
    if owner:
        os.chown(DATA_DIR, owner[0], owner[1])
    existing, models = load_inputs(yaml)
    cfg = build_config(existing, models, providers_by_name(), chain_roles.read_marks())
    atomic_write(CONFIG_PATH, render(yaml, cfg), 0o640, owner=owner)
    atomic_write(MARKER, "applied %d\n" % int(time.time()), 0o644, owner=owner)
    install_soul(owner)
    install_plugins(owner)
    write_env_info(owner)
    try:
        from night import behaviour
        behaviour.seed_from_code(home=HERMES_HOME, owner=owner)
    except Exception as err:
        print("[pixin-behaviour] skipped: %s" % type(err).__name__, flush=True)
    try:
        import memory_clean
        memory_clean.clean_dir(os.path.join(HERMES_HOME, "memories"))      # an old memory entry that makes him open sentences with a catchphrase is removed (chats started after this boot read the clean memory)
    except Exception as err:
        print("[pixin-memory] skipped: %s" % type(err).__name__, flush=True)
    moved = quarantine_bundled_skills(SKILLS_DIR, QUARANTINE_DIR, owner)
    if moved:
        print("[pixin-config] moved %d bundled skill folders out of skills/ into %s" % (len(moved), QUARANTINE_DIR))
    print(status_line(models), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
