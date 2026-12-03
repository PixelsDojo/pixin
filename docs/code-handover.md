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
- Live before this release: pixin 58cd333 (release 18: xflux paths), site unchanged. Do not touch the companion, Content-HQ, or the site companion routes.
- This release (manual release 19, the commit that adds this line): behaviour files in the WebUI folder pixin-behaviour (seeded once, an edit is never overwritten, a bad edit falls back to the built-in text and says so). Chat tools behaviour_read and behaviour_write (preview, then save). Telegram: setMyCommands, /command and /command@bot, Yes/No/Edit buttons, send retries. Gemini is not called (GEMINI_API_KEY stays set). A saved models.json that still lists Gemini is cleaned on load, so the boot probe and the chain log do not call it or list it. xflux HTTP 429 stops that night's creator reads, waits once for Retry-After (max 20 s), and does not count the refused call.
- No new Railway variables. Nothing to approve on Railway for this release. Do not push around 04:30 SAST.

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
