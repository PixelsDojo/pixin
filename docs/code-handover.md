# Pixin code handover (read this first in a new Code chat)
Keep it under 60 lines, plain words. Update it in EVERY release commit, never as a separate push.

## Rules
- Repos: PixelsDojo/pixin and PixelsDojo/pixelsdojo (the site). Main only. Site first, then the Pixin pin (scripts/site-commit.txt).
- Never push to main unless scripts/gate.sh and all tests pass (site: npm test). Docker down? start dockerd yourself.
- Before the gate: kill orphan site processes (pkill -f server.js). A stopped gate leaves its site running and breaks the next run.
- Test the pinned site before pushing it: commit it locally, then SITE_REPO_URL=file:///path/to/site SITE_NODE_MODULES=/path/to/site/node_modules scripts/gate.sh.
- Lizzy has no shell. Jobs run via Telegram "run <job>" or PIXIN_RUN_ONCE. Every push redeploys Pixin: never push around 04:30 SAST.
- Read docs/p3-spec.md and both READMEs before work. REPORT FIRST if anything is unclear.

## Live state
- Live before this release: pixin eae2197 (release 16: X posting), site 9e8bef2 (unchanged).
- This release (manual release 17, the commit that adds this line): usability. (1) SOUL no longer invites "Hop"; memory_clean.py removes old catchphrase entries at boot. (2) Telegram "redo N" (runner.redo_item). (3) Chat tool draft_x_post (pixin_mcp.py -> chat-requests folder -> runner.chat_requests_throttled -> approval list). Ten tools now: SOUL, apply_config, gate and tests say ten; the prompt limit stays 5,950 (Groq free per-minute tokens): tool descriptions and SOUL were trimmed to fit (measured 5,929).
- The project's planned work is finished: see "Later (not planned)" in docs/p3-spec.md.

## Open bugs
- Watch the first night after the release-14 deploy: status should show the suggestions step done; /admin/suggestions lists what it made.
- Summary-only suggestions can fail the number check when the page has few facts: they are just skipped (log: "suggestions: ... dropped").

## Gate gotchas
- Section 18b needs its own volume or its 4 s results leak into section 20.
- The probe caches old results (models.json): a changed rule shows after the next probe (PIXIN_RUN_ONCE=probe).
- The WebUI pins each chat to its first model: after a release, start a NEW chat.
- The gate fails if a chat call carries 5,950 estimated tokens or more: every SOUL.md word costs. A test also needs the words "no code execution" in SOUL.md.
- The site's pixin-door test can fail once with SQLITE_BUSY when the machine is busy: run it alone before believing it.
- A full gate takes about 40 minutes (unit tests about 10 of them).
