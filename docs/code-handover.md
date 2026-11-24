# Pixin code handover (read this first in a new Code chat)
Keep it under 60 lines, plain words. Update it in EVERY release commit, never as a separate push.

## Rules
- Repos: PixelsDojo/pixin and PixelsDojo/pixelsdojo (the site). Main only. Site first, then the Pixin pin (scripts/site-commit.txt).
- Never push to main unless scripts/gate.sh and all tests pass. Docker down? start dockerd yourself. Kill orphan site processes first.
- Lizzy has no shell. Jobs run via Telegram "run <job>" or PIXIN_RUN_ONCE. Every push redeploys Pixin: never push around 04:30 SAST.
- Read docs/p3-spec.md and both READMEs before work. REPORT FIRST if anything is unclear.

## Live state
- Last live before this release: pixin 73075ea, site 2edb88f (24 Nov). Site unchanged in this release.
- This release (manual release 13, the commit that adds this line) ships:
  1. Wiki article summary always 40-160 characters (rules.fit_summary, used when the article is built and again right before the door call). A door refusal keeps the item pending; Lizzy types the same yes again.
  2. Prices no longer split ("$0. 12"): sources.plain keeps inline tags tight and rejoins a currency sign + split decimal.
  3. probe_models.out_providers: providers that are OUT are dropped from writer, checker and reader lists (when chosen, and again at night in llm.role_chain).
  4. Chat: SOUL.md, manual and pixin_status say "type posted all (or posted N) on Telegram"; no internal codes (#25, 2026-W48) shown. No new chat tool.

## Held back
- docs/hang-release.patch: the hang part (time limit and one attempt in Hermes' config, 30-minute demotion of a model that does not answer). Needs its own gate and a decision about open chats. Apply on top of release 13, then the full gate.

## Open bugs
- Today's (24 Nov) wiki article: if still pending on the list, type the same yes N after this deploy (the summary is repaired on the way). If it was dropped, type: run night.
- Out-provider rule for "not in chat chain but has refused models" is a judgement call: watch the status chain report after deploy (Cloudflare should say OUT and be absent from WRITER).

## Gate gotchas
- Section 18b needs its own volume or its 4 s results leak into section 20.
- The probe caches old results (models.json): a changed rule shows after the next probe (PIXIN_RUN_ONCE=probe).
- The WebUI pins each chat to its first model: after a release, start a NEW chat.
- Full unit run takes about 10 minutes (python3 -m unittest discover -s tests).
