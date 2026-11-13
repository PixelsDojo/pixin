# Pixin

Pixin is Pixels Dojo's own AI wiki assistant. He runs on Hermes Agent + Hermes WebUI as one Railway service
with one volume (`/opt/data`) and his own keys. He is separate from the Lizzyland bots.

**Status: Phase 1.** Hermes + WebUI run and Pixin answers. He has four tools only: `memory`, `todo`,
`session_search`, `clarify`. No web, files, terminal, code, browser, cron, skills, messaging or MCP.

## What is pinned

| Thing | Pin |
|---|---|
| Hermes Agent | release `v0.22.5`, image digest `sha256:9c5561579f3f...` (see `Dockerfile`) |
| Hermes WebUI | upstream `nesquena/hermes-webui` commit `01af02003fba4e495b3015d3804de71aa7f9dbdb`, checked after checkout |

To upgrade: change the tag and digest together (or the commit), then run `python3 -m unittest discover -s tests`
and `scripts/gate.sh`. Never `:latest`.

## How it fits together

- `Dockerfile`: agent image + WebUI + `pixin/` + two boot pieces. `railway.toml`: Railway settings.
- `pixin/SOUL.md`: Pixin's rules. Installed **read-only** (root-owned, 0444) on every boot.
- `pixin/apply_config.py`: on every boot rewrites the managed settings in `/opt/data/config.yaml` (the four
  toolsets on every platform, no MCP servers, no skill curator, no paid OpenRouter fallback, the probed
  model and fallbacks). If anyone edits permissions in the file, the next restart puts them back.
- `pixin/probe_models.py`: a Python port of the pixelsdojo site's model probe. It lists each provider's models,
  tests them with canary jobs made of invented names and numbers, tests tool-calling, and picks one primary
  plus up to four fallbacks. **No model name is typed anywhere.** First boot probes (up to 2 minutes); after
  that a background service re-tests every 6 hours or when the set of keys changes.
- `pixin/providers.json`: the four providers and how Hermes addresses them (checked inside the pinned image):
  Groq (a `providers:` entry, `GROQ_API_KEY`, `https://api.groq.com/openai/v1`), Gemini (`GEMINI_API_KEY`,
  `GOOGLE_API_KEY` also accepted, `https://generativelanguage.googleapis.com/v1beta`), NVIDIA
  (`NVIDIA_API_KEY`, built in), OpenRouter (`OPENROUTER_API_KEY`, built in, free models only).
- Telegram is **optional**: with no `TELEGRAM_*` variables the service starts and works.

## Railway variables

| Variable | Needed? | What |
|---|---|---|
| `HERMES_WEBUI_PASSWORD` | **required** | WebUI login. Long and random. Without it the WebUI refuses to start. |
| `PORT` | **required** | `8787` (tells Railway which port is public) |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY` | at least one | the Pixels-only keys |
| `TZ` | optional | `Africa/Johannesburg` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS` | P4, leave unset | Telegram |
| `XFLUX_API_KEY` | P3, leave unset | X research, hard cap 25 calls/day |

Do not set `HERMES_DASHBOARD` (the agent's own dashboard stays off).

## Known limits and decisions to revisit

- The WebUI's embedded terminal is **off**: `apply_config.py` sets `terminal.backend: docker` on every boot, and
  the pinned WebUI refuses to start its terminal (HTTP 400, no shell) for any backend except `local`. The gate
  checks this, including a control run that proves the check can fail. Pixin's own terminal toolset is off too,
  so that backend value is never used. The WebUI still has a file browser for the logged-in owner, so keep the
  password long.
- Pixin's memory writes are on and unapproved in P1 (only the owner talks to him). Revisit at P3, when web text
  starts flowing in: set `memory.write_approval: true`.
- Use an OpenRouter key with no credit. `auxiliary.free_only` blocks the paid lane, but a key with $0 is the
  belt to that braces.
- WebUI edits to `config.yaml` (for example the model picker) last until the next restart.

## Tests

```bash
python3 -m unittest discover -s tests      # fast, no Docker
scripts/gate.sh                            # builds the image and runs the full P1 gate with a fake model server
```
