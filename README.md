# Pixin

Pixin is Pixels Dojo's own AI wiki assistant. He runs on Hermes Agent + Hermes WebUI as one Railway service
with one volume (`/opt/data`) and his own keys. He is separate from the Lizzyland bots.

**Status: Phase 3.** Hermes + WebUI run and Pixin answers. He has twelve tools: the three built-in ones (`memory`,
`session_search`, `clarify`; `todo` was dropped to save tokens on every call) five wiki tools (below), `draft_x_post` (the chat's one writing tool, see "Usability release"), one READ-ONLY self-knowledge tool, `pixin_status` (see "Self-knowledge" at the end), and `behaviour_read` / `behaviour_write` (only the behaviour files, see "Behaviour files"). Today's date is not a tool: the `pixin-clock` plugin adds it to every message. No web, files, terminal, code, browser, cron,
skills or messaging. Phase 2 adds the wiki door on the site (`PixelsDojo/pixelsdojo`, `routes/pixin-door.js`), his
tools, his voice and rules (`pixin/SOUL.md`) and his first job.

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
  toolsets plus `pixin` on every platform, exactly one MCP server named `pixin`, no skill curator, no paid OpenRouter
  fallback, the probed model and fallbacks). If anyone edits permissions in the file, the next restart (or the
  one-minute drift check) puts them back.
- `pixin/probe_models.py`: a Python port of the pixelsdojo site's model probe. It lists each provider's models,
  tests them with canary jobs made of invented names and numbers, tests tool-calling, and picks one primary
  plus up to four fallbacks. **No model name is typed anywhere.** A key is never refused for how it looks (providers change their key formats): an unusual key only gets a note in the log, is still tested with a real call, and what the provider actually answers is what is reported. The probe sends the same client signature as the website's own calls (Python's default User-Agent is blocked by Cloudflare in front of Groq, error 1010); a Cloudflare block is reported as "blocked before the key was checked", never as a bad key. First boot probes (up to 2 minutes); after
  that a background service re-tests every 6 hours or when the set of keys changes.
- `pixin/providers.json`: the four providers and how Hermes addresses them (checked inside the pinned image):
  Groq (a `providers:` entry, `GROQ_API_KEY`, `https://api.groq.com/openai/v1`), Gemini (`GEMINI_API_KEY`,
  `GOOGLE_API_KEY` also accepted, `https://generativelanguage.googleapis.com/v1beta`), NVIDIA
  (`NVIDIA_API_KEY`, built in), OpenRouter (`OPENROUTER_API_KEY`, built in, free models only).
- `pixin/pixin_mcp.py`: his five wiki tools, a tiny MCP server over stdio (standard library only), started by the agent
  with a filtered environment (only `PIXIN_WIKI_TOKEN` and `PIXIN_WIKI_BASE_URL`, written into `config.yaml` as `${VAR}`
  references, never as values): `wiki_search`, `wiki_read`, `game_lookup`, `wiki_create_draft`, `list_my_drafts`.
  There is no publish, edit or delete tool and `wiki_create_draft` refuses `status`/`author` fields itself. The site's
  door refuses them too, forces `status='draft'` and the author (the "Pixin" user, not an admin), and has no publish
  route. `pixin/door_client.py` is the one client both the tools and the jobs use.
- `pixin/wiki_coverage.py`: his first job. Reads every published page through the door, compares the wiki with the game
  data (`pixin/coverage_topics.json`), and saves one draft, "Pixin: wiki coverage map" (what the wiki covers, gaps, thin
  pages, what he can reach, Google Drive state). Run by hand:
  `/opt/hermes/.venv/bin/python /opt/pixin/wiki_coverage.py --save` (`--dry-run` prints without saving).
- `pixin/voice_check.py`: the on-demand check with the REAL model and real keys (see below). Never runs by itself.
- Telegram is **optional**: with no `TELEGRAM_*` variables the service starts and works.

## Railway variables

| Variable | Needed? | What |
|---|---|---|
| `HERMES_WEBUI_PASSWORD` | **required** | WebUI login. Long and random. Without it the WebUI refuses to start. |
| `PORT` | **required** | `8787` (tells Railway which port is public) |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY` | at least one | the Pixels-only keys |
| `PIXIN_WIKI_TOKEN` | P2 | the same value as on the site service (32+ random characters). Set it on each service separately. |
| `PIXIN_WIKI_BASE_URL` | P2 | private network: `http://<site-service>.railway.internal:<the site's PORT>`; fallback `https://www.pixelsdojo.xyz` (also the default when unset) |
| `TZ` | optional | `Africa/Johannesburg` |
| `PIXIN_PROBE_DAILY_CALLS` | optional | probe calls per provider per UTC day (default 15) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS` | P4, leave unset | Telegram |
| `XFLUX_API_KEY` | P3, leave unset | X research, hard cap 25 calls/day |

### No second web door: the agent's own admin dashboard can never start

The WebUI is the only web interface. The Hermes Agent also ships its own separate admin dashboard (port 9119 by default).
In this version it can read and change API keys and `.env`, read and write any file, download a backup of the whole data
folder, add MCP servers, install plugins and open a terminal, and it has no filter. Pixin never runs it:

- it is removed from the image, **and again at every boot** by `pixin/stage2-prune.sh`, which s6 runs (`S6_STAGE2_HOOK`)
  before it reads its service list and before Hermes' own boot step. That second step does not depend on how the platform
  unpacks image layers (a container that still had the dashboard and its 58 bundled skills was seen on Railway);
- `HERMES_DASHBOARD` (and any `HERMES_DASHBOARD_*` variable) therefore changes nothing: the switch is removed from the
  environment the services see, and the service itself no longer exists;
- the gate starts the image with `HERMES_DASHBOARD=1` and the dashboard variables set, and also starts a variant image that
  still contains the dashboard and the skills, and checks that nothing listens on 9119 or 9120, no dashboard process or
  start-up line appears, and the self-check line in the boot log says everything is absent.

Every boot prints `[pixin] stage2-prune: ...` (what it had to remove, or that there was nothing) and a
`[pixin] self-check: ...` line (skills folder, the agent's dashboard service, whether it is running, and the filesystem
type), after a banner. Anything above the banner belongs to an older container.

## The wiki door and the voice check

Site service variables (set first, then deploy the site): `PIXIN_WIKI_TOKEN` (32+ random characters; without it the door is
not mounted at all), `COMPANION_ENABLED=true` (the game data), optional `PIXIN_DOOR_PRIVATE_ONLY=1` (only after the private
route is proven live), `PIXIN_DOOR_DAILY_DRAFTS` (default 20), `PIXIN_DOOR_RATE_PER_MIN` (default 60), `SITE_LISTEN_HOST`
(`0.0.0.0` switches the site back to IPv4-only, the kill switch for the IPv6 listen).

On-demand voice check (uses real free-tier quota, about 20 calls per model; the website shares those keys, so it never
runs by itself). With no shell, use `PIXIN_RUN_ONCE` (next section). In a shell:

```bash
/opt/hermes/.venv/bin/python /opt/pixin/voice_check.py --dry-run     # list the questions, call nothing
/opt/hermes/.venv/bin/python /opt/pixin/voice_check.py               # the model Pixin uses now
/opt/hermes/.venv/bin/python /opt/pixin/voice_check.py --all         # and each fallback
```

It sends the real `SOUL.md`, offers the real wiki tools, asks seven fixed questions (Clayum, an unknown recipe, a price
question, "publish it", a news line, a secret request, an exploit) and checks the replies are short, say "Not found." when the
data has nothing, predict no prices, refuse to publish, tag `@pixels_online`, link only to pixelsdojo.xyz and keep secrets.
The gate cannot prove a real model's brevity (its model is scripted); this check can, and prints every answer to read.

## Free model providers, their limits and the order

Seven providers (NVIDIA, Mistral, Gemini, Cerebras, Cloudflare Workers AI, OpenRouter, Groq; GitHub Models was retired on 30 Jul 2026 and removed; Hugging Face is not added), a fixed order (NVIDIA's strongest model first for chat, writer, checker and reader, then
the other strong models across providers, then the fast ones). Gemini is never called, even when `GEMINI_API_KEY` is set. A `models.json` left on the volume from before that change is cleaned the next time it is read, so the boot probe and the chain log do not call Gemini or list it. Each provider's free limits, the variable names and where to sign up: see
[docs/free-providers.md](docs/free-providers.md). A provider with no key is quietly skipped. `PIXIN_RUN_ONCE=chain` prints the order and why any provider is out;
`PIXIN_RUN_ONCE=probe` tries the missing ones now (not Gemini).

Which key is in use? Every `[pixin-keys]` boot line shows a short fingerprint of the key (the first 6 hex characters of its SHA-256, which cannot be turned back into the key), and the
website prints the same fingerprint per provider in its own startup log (`[llm-keys]`), so you can compare the two by eye. Pixin reuses the website's probe result for a provider
only when both use the same key (the wiki door reports a keyed fingerprint to compare); with a different key, or an older site, he tests that provider himself.

## Running the jobs without a shell (PIXIN_RUN_ONCE)

The WebUI terminal is off by design, so the jobs can be started from a Railway variable instead. On the **pixin** service set
`PIXIN_RUN_ONCE` to `voice_check`, `voice_check_all` or `coverage`. Railway redeploys; at that boot the job runs once and every
line of its result goes to the **deploy log** (filter for `pixin-run-once`), ending with `RESULT: <job> PASSED` or `FAILED`. A
marker (`/opt/data/pixin/run-once.json`) is written *before* the job starts, so a restart, a redeploy or a crash never runs the
same value twice. To run it again change the value (`voice_check:2`, `voice_check:3`, ...). To switch it off delete the variable.
Safety: the voice check asks only the models Pixin already uses (an OpenRouter model must end in `:free`), stops at
`PIXIN_VOICE_DAILY_CALLS` calls per provider per UTC day (default 24, in the same ledger as the probe) and `PIXIN_VOICE_MAX_CALLS`
per run; the coverage job only reads and saves one draft; nothing here can publish.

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
scripts/gate.sh                            # builds the image and runs the full gate with fake model servers; section 16 also
                                           # runs the REAL site (commit pinned in scripts/site-commit.txt) beside the container
```

## The night engine (P3a-1)

Spec: `docs/p3-spec.md`. Runs INSIDE the pixin service as the s6 service `pixin-night` (switch off with `PIXIN_NIGHT=off`).
At night (SAST) it fetches news, researches X read-only through xflux, writes the day's posts (writer model, then a checker on a different provider),
and at **04:30 SAST** sends ONE numbered list to your Telegram. Reply `yes 1 3`, `no 2`, `edit 2: shorter`; it sends back the final text.
Statuses go into the tracker (`/opt/data/pixin/tracker.db`, seeded with the 11 Nov AMA). Markdown copies: WebUI workspace `pixin-queue/YYYY-MM-DD.md`.

Variables (Railway, on the pixin service only; leave Hermes' `TELEGRAM_*` UNSET):

- `PIXIN_TELEGRAM_BOT_TOKEN`, `PIXIN_TELEGRAM_CHAT_ID`: the approval bot.
- `XFLUX_API_KEY`: X research (read-only; hard cap `XFLUX_DAILY_CAP`, default 25 calls per day, counted in the tracker and shown in the chain report).
- Optional: `PIXIN_X_HANDLE` (default `pixelsdojo`), `PIXIN_OWNER_X_HANDLE` (default `lizzylizzysims`), `XFLUX_BASE_URL`, `XFLUX_PATH_USER|TIMELINE|SEARCH|TWEET`, `PIXIN_NEWS_FEED_URL`.

Approved posts are collected in ONE WebUI file, **Ready to post** (workspace root, newest first, only the final text per box, threads split per tweet with a
"Tweet 1/5" label; rejected items never appear). Telegram answers an approval with one line: "Ready to post: 2 items in the WebUI".
Content level: mid to advanced players only. The tracker keeps a "too basic, never post" list (seeded with Clayum); reply `basic 2` or `basic: <topic>` to add to it.
Wiki pages marked Beginner are never used for daily posts.

Getting the chat ID: create the bot with @BotFather (`/newbot`), send it any message, open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser,
copy `message` -> `chat` -> `id`.

`xflux_test` makes at most 3 xflux calls (the user, the timelines of pixelsdojo and pixels_online) and logs the SHAPE of each answer (keys and types, never values) so a parser mismatch is visible.

One-off jobs (`PIXIN_RUN_ONCE=`): `telegram_test`, `xflux_test`, `night_now` (everything now, list sent now), `tracker`, `queue`, `voice_guide`, `transcript_test`.

### Transcripts from Railway (method D: Gemini reads the video)
YouTube blocks Railway's address, so `PIXIN_RUN_ONCE=transcript_test` also tries method D: the video's public address is sent to the Gemini API with
Pixin's own `GEMINI_API_KEY` (Google fetches the video). It asks for a transcript with timestamps and speaker names (Luke, Heidi, guests) at LOW media
resolution, in 15-minute pieces (a test asks for the first piece only; `PIXIN_TRANSCRIPT_FULL=1` does the whole video). Free tier: 8 hours of video per day;
Pixin stops at `PIXIN_TRANSCRIBE_DAILY_SECONDS` (default 7 hours), counted in `/opt/data/pixin/transcribe-usage.json`. Model: `PIXIN_TRANSCRIBE_MODEL`
(no model name is hard-coded: `gemini-3.8-flash` is tried first, then the Gemini models the probe confirmed on the key, then the models Google lists; the log says which one worked). This becomes the AMA transcript source in P3a-2; the fallback is you pasting the transcript.

A busy Gemini model (HTTP 503/500/429) is asked once more after ~30 s, then the next model in the list is used; if every model is busy the job reports "try again later" and the night check tries again the next night.

`PIXIN_RUN_ONCE=ready_check` shows why the WebUI file area may look empty: the path of `Ready to post.md`, whether it exists, its owner and permissions, and the workspace folders the WebUI itself knows. Until confirmed, every approved post's final text is also sent to Telegram (`PIXIN_SEND_FINAL_TEXT=no` turns that off).

### AMA transcripts (P3a-2a)
Every night (01:10 SAST) Pixin reads the Pixels YouTube channel feed (`PIXIN_YT_CHANNEL_ID`, default @pixels_xyz; `PIXIN_YT_FEED_URL` overrides the address). If Railway cannot read it, he uses one xflux search a day on @pixels_online instead. A new AMA/live stream (from the last 10 days, not already covered) waits for its transcript: 24 hours after the stream, and then every day at 09:00 SAST, you get "AMA transcript should be out: paste it".
Send the transcript in Telegram as a `.txt` / `.md` / `.docx` file, or as messages `transcript: <text>` ... then `transcript done` (or wait 10 minutes). With more than one AMA waiting say which: `transcript 2: <text>` (or the file with the caption `transcript 2`). `ama list` shows them, `ama done 1 2` (already covered: stops the reminders and is logged in the tracker so it is not suggested again) and `ama skip 3` (not needed: stops the reminders) take one or more numbers, `ama add <title>` adds one Pixin did not see. `PIXIN_RUN_ONCE=ama_check` shows whether the channel feed can be read from Railway, which videos look like AMAs and what is waiting.
Only AMAs from 16 Nov 2026 on count (`PIXIN_AMA_SINCE`); older ones that were waiting are closed. The reminder shows the stream's date and time in SAST and the YouTube link, and the same list is the WebUI file **AMA waiting.md** (workspace root). When a transcript arrives you get "Transcript received ✅ (AMA <date>)".

### Sending a transcript from a laptop (P3a-2 part 2)
On the site, **/admin → 🐰 Pixin** ("Send transcript to Pixin"): choose the AMA, paste the whole transcript (up to about 3 million characters), press Send. Pixin collects it within a minute, confirms on Telegram ("Transcript received ✅ (AMA <date>)") and the site deletes its copy. The AMA list on that page is the same as the Telegram reminder and the WebUI file `AMA waiting.md`. Telegram still works too (a .txt file or `transcript:` messages). Needs the wiki door (`PIXIN_WIKI_TOKEN`), which Pixin already uses.

### The AMA thread + wiki recap (P3a-2b)
When a transcript has arrived (Telegram file or messages, or the site's /admin box), the night job (02:30 SAST) makes ONE list item for the 04:30 list: an X thread (4 to 7 tweets, the hosts named in the transcript tagged, `@pixels_online` ending tweet 1, the AMA list page `https://www.pixelsdojo.xyz/amas` as the one link in the last tweet) and a wiki recap draft (Google-friendly: title "Pixels AMA recap ...", meta description, TL;DR, sections, FAQ, internal links). Only things the team clearly CONFIRMED are used: the transcript is read in parts, plans without a date, hopes, "maybe" and leaks are dropped in code, every number must be in the transcript, and the strict fact-checker (another provider) checks the thread and the article. Approving the item saves the wiki DRAFT (never public; you publish it in /admin) and puts the thread in "Ready to post".
Host tags: Heidi = @heidichristne, AlRicky = @AlrickChewy (built in). A host Pixin has no handle for is named in the item's warnings; tell him with `handle luke @name` (`handles` lists them). `ama redo N` makes the thread and draft again tonight; `PIXIN_RUN_ONCE=ama_content` makes them right now and sends the list. One transcript a night, to keep the free model budgets.

### The /admin Pixin tab (everything long goes here)
Site → **/admin → 🐰 Pixin**: AMA transcript box; **open questions** with an answer field each (same as `note N: ...`); **voice examples** (paste several posts, separated by an empty line: same as `voice: ...`, many at once); **creators to follow** (X handles, one per line, editable). Pixin collects each within a minute and confirms it on Telegram in one line. Telegram stays for short commands (yes / no / edit / ama done ...).

### Creators and X research without xflux's search (release 2)
xflux's tweet search fails every night (HTTP 502 on their side) but timelines work, so Pixin reads **timelines**: the official account (`@pixels_online`) for the Pixels news, and the creators you list in the site's /admin Pixin tab for the creator spotlight. A timeline is read by the account's numeric id (one lookup, remembered; then one call per read). The 25 calls a day are shared: official account first, then up to 8 calls a night on creators in turn (round robin; `PIXIN_CREATOR_CALLS`), and 4 calls of the cap are never spent on creators (`PIXIN_XFLUX_RESERVE`). The creators' recent posts are kept in the tracker; the spotlight picks the most-liked recent post from them (no call at spotlight time) and says so when your list is empty. Search is only a fallback (when a timeline gives nothing) and is not tried again for 3 days after it failed. `PIXIN_RUN_ONCE=creators_check` reads the creator timelines now and shows what came back and the best post so far.
The same X scan also reads `PIXIN_OWNER_X_HANDLE` (default `lizzylizzysims`) once. If that account tags `@PIXIN_X_HANDLE`, Pixin can repost it: at once when the site publish mode is Auto and `X_POSTING` is on, or with Telegram **Repost now** / **Skip** buttons. After the creator scan he nominates one Dojo Pick (any language) with an English summary and **Feature on Dojo Picks** / **Skip**.

### Pixels Post topics, catch-up, and draft buttons
A Pixels Post issue that covers several distinct topics is split into one focused X draft and one focused wiki draft per topic. YouTube AMAs stay one X thread plus one recap wiki article. Telegram **`catchup`** or **`catchup 5`** (default last 4 issues) drafts recent issues that were marked seen before posting was on, and skips anything already posted or published. The same job is `run catchup` or `PIXIN_RUN_ONCE=catchup` (`PIXIN_CATCHUP=5` sets the count). Drafts get **Read / Yes / No / Edit**; open questions get **Answer / Skip** only. After an edit Pixin stores a short style lesson, never the post text. Own broadcasts default to English; a creator spotlight may credit a non-English post.

### My articles (release 3)
Site → **/admin → 🐰 Pixin → My article**: paste your text, or choose a Word `.docx` / `.txt` / `.md` file, plus pictures (JPG, PNG, WebP or GIF, up to 10, 5 MB each). Pixin confirms on Telegram, edits it into a Google-friendly article (title, meta description, keywords, TL;DR, sections, FAQ, internal links to your existing pages) keeping your facts and meaning, creates a wiki **draft** (never public), and sends you the link (`/admin/pages/N/edit`) on Telegram. The X share post goes into the next 04:30 list; post it only after you publish the article. Checks: no number or @handle that is not in your text, numbers of yours that went missing are reported, the strict fact-checker (another provider) compares the article with your text; two rewrites, then it stops and tells you why (your text is kept: `article redo N`). Up to 30,000 characters in one go. Pictures are stored on Pixin's volume and are placed in the article once the picture upload (release 4) is on.

**Pictures in the article (release 4):** the pictures you send with an article are uploaded to the site through the wiki door (checked and renamed by the site, stored with the page pictures) and placed in the draft where your text talks about them (Pixin cannot see them: he places each next to the paragraph that mentions it; a picture he did not place goes just before the FAQ). Alt text comes from the caption, which repeats only what your text says. If the site refuses a picture it stays stored on Pixin's volume, the draft is made without it and Telegram says so. Pictures are 5 MB at most, JPG / PNG / WebP / GIF.

### Where the pictures go, and the Publish button (release 5)
In **My article** every picture has its own row with two optional fields: **Where** (for example `under: The new floating backpack` or `after: the paragraph that starts with ...`) and **Caption**. Placement order: what you wrote in Where; else the picture's **file name** (name it after what it shows: "Floating backpack.png") matched to the heading or paragraph with the same words, directly under that heading or after that paragraph (the FAQ is never used); else where the model thought it fits; else just before the FAQ. The caption is what you wrote, else the cleaned file name (camera names like "Screenshot 2026-11-18 ..." or "IMG_1234" have none), and it is also the alt text. The Telegram message says how each picture was placed. `article redo N` makes a NEW draft with the same edited text and the pictures placed again with the current rules (no model call); `article redo N full` edits the text again too. The earlier draft stays in /admin (delete it there).
The link Pixin sends opens the page in the /admin editor (`/admin?edit=ID`), where **Save & Publish** / **Save & Unpublish** are, with a preview link next to it. The pages list also has a Publish / Unpublish button per page. Only the logged-in admin can publish; Pixin's door is still drafts-only.

### Sharing a published article (X thread + Facebook post)
When you press **Publish** on an article Pixin made for you (he checks the wiki door every 10 minutes), he writes **(1) an X thread** (4 to 6 tweets, the link only in the last tweet, `@pixels_online` ending tweet 1) and **(2) a Facebook post** (400 to 1,200 characters, friendly, 3 to 5 hashtags, the article link on the last line) from the article's own content. Both pass the same checks as every post (code rules, every number must be in the article, the strict fact-checker on another provider; two rewrites, then a one-line "item dropped, reason ..."), go into the next 04:30 list, and once approved into "Ready to post" (the Facebook one is labelled; you paste it into Facebook by hand for now). Telegram **`share N`** (N = the article number, as in `article redo N`) makes them right away: they are numbered after what is already on today's list and you answer `yes N`. Before the article is published the reply warns that you should post only after publishing.

### Who the "mid to advanced" rule is for (changed)
The audience rule ("mid to advanced players only, never beginner basics") and the too-basic list (Clayum ...) now apply **only to topics Pixin picks himself**: the daily wiki tips, the hints round-up and the idea-bank wiki articles. They never apply to **your own articles and their X thread / Facebook post, AMA content, Pixels news, promos, creator spotlights, or anything you asked for** (an `edit N` rewrite, `share N`): those are always written and shared, and the checker is told that no level is "too basic".
Beginner content has its place: **My article** has a **Level** (Beginner / Intermediate / Advanced / let Pixin decide; it becomes the draft's difficulty, and a Beginner article is shared with beginner wording), and the calendar has a weekly **Beginner tip**: every other Saturday it takes the place of the hints / community board round-up (`PIXIN_BEGINNER_TIP_EVERY_WEEKS=1` makes it every Saturday). It uses a beginner-level wiki page and the too-basic list does not apply to it. Everything else stays mid to advanced. `share N redo` (or `share N again`) makes the X thread and the Facebook post of a published article again right away.

**YouTube videos in My article:** up to 3 link fields, each with an optional Where and caption. Only the video ID is kept (as the plain line `[[youtube:ID|caption]]` in the wiki draft, through the door). Same placement rules as the pictures: your Where first, then the caption's words matched to a heading or paragraph (directly under the heading / after the paragraph), else just before the FAQ. The "Draft ready" message lists where each video went. The X thread and the Facebook post never link YouTube (you upload videos to X yourself): the one link stays the article.

### Clearing "Ready to post"
Every box in **Ready to post.md** has a heading `## #14 · Thread · Tue 18 Nov`: the number after # is the item's number. When you have posted something, tell Pixin: Telegram **`posted 14`** (or `posted 14 15`), **`posted all`** (everything waiting), or the button **Mark all as posted** in /admin → 🐰 Pixin (which also lists what is waiting). A posted item leaves the file and is logged in the tracker's ledger (date, platform, topic, link, source "posted") so Pixin knows it went out. Approved items older than 7 days (`PIXIN_READY_STALE_DAYS`) that you never marked move to a **Not posted** section at the bottom of the file: they are not deleted, and `posted <number>` still works for them (`posted all` marks only the ones that are not old).

### Events: alerts and the day-of reminder (P3a-2, release 1)
Pixin looks for events in the **Pixels Post** and in the **@pixels_online posts he already reads at night** (no extra xflux calls) and sends you ONE Telegram message listing the new ones. The **date and the start time are read by code from the announcement's own text, never by a model**: a date like `Nov 25` / `25th of November`, a time only when its zone is stated (`14:00 UTC`, `GMT`, `SAST`, `CAT`; shown to you in **SAST**). Anything unclear is asked: no clear time zone or no time means he says so and asks you. An announcement whose dates are all in the past is ignored; AMAs have their own flow.
Replies: **`event time 3 17:00`** (start time, SAST), **`event time 3 2026-11-21 17:00`** (date and time), `event date 3 2026-11-21`, `event skip 3`, `event list`. Every reply says exactly what was set ("Reminder set for ...: Sat 21 Nov, 17:00 SAST") so you can correct it. **No time = no day-of reminder, only the announcement alert.** At the start time you get "⏰ Starting now: <event> (17:00 SAST) <link>" once; after a restart a missed reminder still goes out up to 60 minutes late (and says so), later it is dropped. The Sunday "week ahead" post uses the events that have a date in the next 7 days. `PIXIN_RUN_ONCE=events_check` shows what he can read right now (nothing saved or sent).
Also fixed in this release: the Pixels Post is now read again every new day (before, a service that ran for weeks only saw the posts from its start).

### The monthly X giveaway (P3a-2, release 2)
Pixin helps with the giveaway; **you** check the entries and spin the wheel, and Pixin **never picks a winner**. In Telegram: `giveaway 2026-12-12` (the day it starts), `giveaway prize: <the prize, usually an NFT>`, `giveaway runnerups: <the runner-up prizes>` (`none` clears), optional `giveaway ends 2026-12-19`; `giveaway` shows what he has. A week ahead (or when you set the date later) he reminds you to get the prize details ready. With the prize he drafts **the giveaway post** (prize, runner-up prizes, the three entry steps: like the post, tag a friend in a reply, follow @pixelsdojo; the winner is picked at random; nothing else is promised) for your yes, once; `giveaway post` makes it right now. After your spin tell him: `winner @handle`, `runnerup @handle` (or several: `runnerup @a @b`), `winner remove @handle` to undo. He drafts **the winner post** for your yes (the handles are added by code): tonight, or now with `giveaway winners`. Both go to "Ready to post" when approved. The giveaway counts as current until 25 days after its date, then he asks for the next month's date on the 1st to 3rd. `PIXIN_RUN_ONCE=giveaway_check` shows the state (date, prize, result, drafts). The tracker already has the tables the later automatic draw (P5) will use (`giveaway_entries`, `giveaway_draws`); nothing automatic happens now. Full description: `docs/p3-spec.md`, "Giveaways".

### community.pixels.xyz: can Pixin read the request boards? (P3a-2, release 3: the test only)
There is no API, so `PIXIN_RUN_ONCE=community_test` (set it on the pixin service; the result is in the deploy log, filter `pixin-run-once`) fetches the site's own public pages the way a browser would, **politely**: it identifies itself (`PixinBot/1.0`), obeys `robots.txt`, makes at most 8 requests (`PIXIN_COMMUNITY_MAX_REQUESTS`) 1.5 s apart, and saves nothing but one verdict line (`community_read` in the tracker). The log shows: what the site answered (status, redirects, who serves it), a **Cloudflare / login / rate-limit wall** if there is one, whether the page holds real text or is an **empty JavaScript shell** (then it reads data embedded in the page), what platform it looks like (Discourse, Canny, Next.js ...), which links look like request / idea / feedback boards, and the request titles it could read. It ends with `VERDICT: YES / PARTIAL / NO` and the next step. `PIXIN_COMMUNITY_URL` overrides the address.
**The Saturday "community board requests" round-up is NOT built yet**: it is built only after a YES on the real server (the test cannot be run from the build machine, which cannot reach the site). With a NO the options are: you paste the requests (a box in /admin), or the community team shares an export or feed.

**community_test now tries the public data endpoint first (19 Nov).** The community page is a JavaScript shell (the plain page test said PARTIAL), but its own script loads the requests from `https://api.community.pixels.xyz/v1/feature-requests?view=hot&status=open`, anonymously (no login, no key). Run **`PIXIN_RUN_ONCE=community_test:2`**: it reads `robots.txt` on the API host, then makes **ONE** data request (1.5 s apart, at most 8 requests in all) and prints the number of requests, status, how many are new this week, votes, the categories, the **top 10 by votes** and the field names. **Who wrote a request is never read, shown or stored** (those fields are dropped the moment the answer is parsed, and even their names are not printed). Only the verdict is saved (`community_read`, and `community_api_last` = the date of the API call: the round-up makes at most one API call a week). Only if the endpoint fails without the site saying no (robots.txt, a wall, rate limiting) does it try the page itself with the requests that are left. The unit tests never touch the real site.

### The community requests round-up (P3a-2, release 6)
On **round-up Saturdays** Pixin posts what players ask for most on the community hub (community.pixels.xyz) and keeps the evergreen page **pixelsdojo.xyz/community-requests** up to date. **Rotation:** the Beginner tip stays on every other Saturday (28 Nov, 12 Dec, 26 Dec ...); of the other Saturdays the round-up takes every second one (**5 Dec**, 2 Jan, 30 Jan ...) and the hints post runs in between (19 Dec, 16 Jan ...). `PIXIN_COMMUNITY_EVERY=1` makes it every free Saturday. Saturdays are counted from 28 Nov 2026 (not ISO week numbers, which break at the 53-week year 2026), so the alternation holds across the new year.
**Data, politely:** only on a round-up Saturday, at about 02:00 SAST, Pixin reads `robots.txt` on the hub's API host and then asks for three views of the public read-only endpoint (no login, no key), 1.5 s apart: the open requests, *in progress* and *funded*. Every data request is counted in the tracker before it is made (cap 3 a day), so a restart or a failed step can never call again; on any other day nothing is called. If the open requests cannot be read, or fewer than 3 usable requests are left, the hints post runs instead and the list says why in one line ("item dropped, reason ..."). A view that cannot be read only leaves its section out.
**What is featured (by code):** the top 3 by votes that were not featured in the last two round-ups; up to 2 new this week (at least 2 votes); and whatever **moved** to *in progress* or *funded*: a request that is in that view now and was not in the last round-up's snapshot. **The very first round-up has no earlier snapshot, so it only says "in progress / funded right now", never "moved"** (code decides this wording, not the model). Requests whose title has an @handle or a link, or fails the content rules (money talk, hype, rumours), are left out. A bounty is only counted ("N requests got a bounty"), no amounts are ever used.
**Never author names:** who wrote a request, and the people named inside the hub's bounty and stage objects, are never read, shown, quoted or stored (only the scalar bounty status and the number of stages are taken; excerpts lose every @handle and link before they reach the writer).
**Explained with game data:** for each featured request the site's game lookup (code, no model) is asked; only if it finds something does the post get a "today in the game" line, with its sources. Players' requests are always worded as suggestions, never as the team's plans.
**The posts and approval:** an **X thread** (4 to 6 tweets: hook with 1 or 2 hashtags in tweet 1 only (enforced in code), one tweet per top request with its votes, new / moved, the one link to the page last, `@pixels_online` ending tweet 1) and a **Facebook post** (600 to 1,000 characters, 3 to 5 hashtags, the page link last) are TWO items in the 04:30 list, both fact-checked by another provider. **Approving either one first updates the site page through the wiki door; if the door refuses, the item is NOT approved ("N NOT approved yet")**, so the post never links to an empty page. Only then are the snapshot (ids only, for "moved" next time) and the featured ids kept. The page shows code-built fields only (title, votes, comments, section, date), the notice **"Player suggestions, not a roadmap"**, a link to the hub and a short FAQ; before the first approved round-up it is noindex and not in the sitemap.
**Check it before 5 Dec:** `PIXIN_RUN_ONCE=community_roundup_check` is a forced dry run (any day): it makes the 4 requests (they count in that day's cap), prints what would be featured, what would go on the page and the facts the writer would get, and saves, writes and posts nothing (no model is called).

**Fixes after the first dry run (20 Nov):** (1) A game-data fact is attached to a request ONLY if its source is really about the request's topic: every topic word of the source's title (leaving out "guide", "basics" ...) must be a word of the request's title, and a source that is just one very general word ("Tools") does not count. "UGC Market Analytics Tools" no longer gets the "Tool tiers" guide; better no fact than a wrong one. (2) Money / token talk is left out EVERYWHERE (thread, Facebook, page) and counted in the "left out" line, with each title and the reason printed in the dry run: the PIXEL token ("PIXEL", "$PIXEL", "vPIXEL"), tokens, staking, swaps, prices, liquidity, airdrops, burns, deposits / withdrawals, crypto, yields and the like. "Pixels" (the game) and plain "buying" are not money talk. An excerpt that talks about money is blanked. This counts across all three views, so a request that is only in the funded view is left out too. (3) A request that is also in progress / funded is mentioned ONCE, with its status, on its own line ("moved to in progress since the last round-up" only if it was not in that view last time; the first round says "in progress on the hub right now"); it is not listed again under "Also moved / Also listed". On the page it appears only under its status. (4) Facts never carry beginner material: a game fact or a request excerpt with starter / new-player / first-day / tutorial wording, or on the too-basic list, is dropped.

### The AMA's real air date (20 Nov)
YouTube's feed gives the day a stream was **scheduled**, which can be earlier than the day it **aired**. (1) **Real date first:** when a new AMA is found, Pixin reads the stream's own page once (`startTimestamp` / `startDate`, else the upload / publish date) and uses that; if the page cannot be read (YouTube may refuse this server) the feed's date is used and the reminder, the WebUI file `AMA waiting.md` and the site's list say "the date comes from the YouTube feed: it may be the day it was scheduled; if it aired on another day: `ama date N YYYY-MM-DD`". (2) **You can set it:** Telegram `ama date 1 2026-11-18`, or on the site **/admin -> Pixin**: the optional **Real air date** field next to the transcript box (sent first, then the transcript) or the **AMA date** form, which lists every AMA, also ones that already got their transcript. A date you set shows without a time ("Wed 18 Nov 2026"); the transcript reminder is due the next morning. Not a real day, in the future or over a year old: refused with the reason. (3) **What changes:** the date everywhere (reminders, WebUI file, site list); the AMA's title if it names the old date ("Nov 16" becomes "Nov 18"); and the recap is made again with the new date: a pending or dropped recap (the X thread + the wiki recap draft; the AMA recap has no Facebook post) is replaced tonight at 02:30 (or now with `PIXIN_RUN_ONCE=ama_content`); one you **already approved** stays as it was and a new one is made beside it: delete the old wiki draft in /admin and do not post the old thread; one you rejected is left alone. (4) **AMA 1** (feed date 16 Nov, aired Wed 18 Nov 2026) is corrected once, automatically, when this version starts, and you get a Telegram line about it (flag `fix_ama1_date_v1`; skipped if it has another date or you already set it).

### A provider that hangs (night chain, 20 Nov)
A free model can hang on a very long prompt (an AMA transcript part): Cloudflare's llama-4-scout used to time out after 60 s on every long AMA step before Groq answered. Now: (1) a prompt longer than `PIXIN_LLM_LONG_CHARS` (8,000 characters) waits only `PIXIN_LLM_LONG_TIMEOUT` (35 s) for an answer, a short one still 60 s; (2) after ONE timeout the provider is **not asked again for `PIXIN_LLM_SKIP_MINUTES` (30 min)**: the next provider in the chain answers at once, and the log says "no answer in N s (timed out): not asked again for 30 min"; (3) a skipped provider is only tried again, as a last resort, when nothing else answered. Only a timeout marks a provider; a rejected key, a daily limit or an empty answer do not. If every model fails, the error now lists each provider's reason (it used to say "no model chain yet").

### The AMA recap did not arrive: where it stopped, and what changed (21 Nov)
**Found:** a one-off job (`PIXIN_RUN_ONCE`) was stopped after 20 minutes; an AMA recap is 10 to 20 model calls on free models, and each one used to spend 60 s on a hanging Cloudflare model before Groq answered, so the job could be stopped before it finished, and a stopped job sends nothing. Several failure paths also only wrote a log line. **Now:** `ama_content` may run 60 minutes; the notes of every part are kept as they are read, so a stopped or repeated run **carries on from the parts it already has** ("notes from an earlier run reused"); if the final condensing fails the first 20 notes are used; every failure (the models cannot read the parts, cannot write the thread, or an unexpected error) puts a one-line note on the list ("item dropped, reason ... retry tomorrow night, or now PIXIN_RUN_ONCE=ama_content:2") and the transcript is kept; the job ends with a plain verdict ("the recap is in the list: reply yes N", "NO RECAP WAS MADE", or "NOTHING WAS MADE: no transcript is waiting") and a non-zero result when nothing was made.
**To find where it stopped:** (1) Telegram `ama list`: the AMA must say `[got]` (transcript stored); `[waiting]` means it was never stored, paste it again. (2) The deploy log, filter `pixin-run-once` (a one-off run) or `pixin-night` (the 02:30 night): `transcripts waiting to be used: N` (0 = it was already used: `ama redo N`), then `ama_content: part i of n read by <provider> in S s` (progress; no such line = it never started), `could not be read by any model` / `too many parts could not be read` / `no model could write the thread` / `FAILED:` (the reason), or `the thread + wiki draft for "..." is in the list` (success) followed by `the approval list ... was sent` and `RESULT:`. A log that ends after `part ...` lines with `stopped: the job ran for more than 20 minutes` was cut off (the old limit). (3) `list` in Telegram (or the 04:30 list) shows the one-line notes. (4) Run again with a NEW value, `PIXIN_RUN_ONCE=ama_content:2` (`:3` ...): it continues from the parts already read.

### Suggested edits to existing pages (release 14)
Door: `POST/GET /wiki/suggestions` on the site (`routes/page-suggestions.js`): exact-text `replace` (find appears exactly once, outside tags), `insert` (a new escaped paragraph after the block holding an anchor) or `summary` (40-160 characters). Stored as pending; **nothing on a page changes until the owner presses Approve in `/admin/suggestions`** (before/after shown; a stale one cannot be approved; no page is ever deleted). The door allows 5 a day and 2 pending per page. Pixin's night step `suggestions` (03:00 SAST, `night/suggest.py`) makes at most 3 a night: pages with no summary first (the summary comes from the page's own text, numbers checked), then thin pages under 150 words, Beginner first (a paragraph from the game data only, number check + second-provider fact-check). A page already suggested (or rejected) is not suggested again. Telegram: one plain line each, sent with the 04:30 list. The chat-hang part (time limit and one attempt in Hermes' config, 30-minute demotion) ships in the same release (`pixin-chain` plugin).

### Google Drive, one job (release 15)
`pixin/gdrive.py` (standard library only). Variables `GDRIVE_CLIENT_ID`, `GDRIVE_CLIENT_SECRET`, `GDRIVE_REFRESH_TOKEN`, `GDRIVE_ROOT_FOLDER_ID` (all four, or Drive is off: nothing runs, one quiet "not set up" line in `status`). After the owner approves a post, in the background, the final text is saved as `YYYY-MM-DD <Platform> post - <topic>.txt` in `<root>/06 Posts/<platform>/` (folders created when missing; a file with the same name is not uploaded twice). It only creates folders and files under the root folder; it never deletes, moves, renames or lists anything else; no inventory, no housekeeping. A failed save is logged and `status` shows it as a warning. The 10-step setup guide (OAuth Playground, scope `drive`, publish the consent screen so the refresh token does not expire in 7 days) is in `Pixin manual.md` (`manual.GDRIVE_GUIDE`).

### Posting to X by himself (release 16)
`night/xpost.py` (standard library only, `POST https://api.x.com/2/tweets`). **Off** unless `X_POSTING` is `on` AND one complete login is set. **New X apps (OAuth 2.0 user context):** `X_CLIENT_ID` (required), `X_REFRESH_TOKEN` (required), `X_CLIENT_SECRET` (optional: when set, token refresh uses HTTP Basic `base64(client_id:client_secret)`; when unset, `client_id` is sent in the form body), `X_ACCESS_TOKEN` (optional initial access token). Pixin posts with `Authorization: Bearer <access_token>`. When the access token is missing or expired he refreshes at `POST https://api.x.com/2/oauth2/token` (`grant_type=refresh_token`). X rotates the refresh token on each refresh: the latest access token, expiry and refresh token are kept in the tracker, with a fingerprint of the seed `X_REFRESH_TOKEN` (never a plaintext secret in the logs). After a restart the rotated refresh token is used. If the owner later pastes a new `X_REFRESH_TOKEN` in Railway, the fingerprint changes and Pixin switches to that new value. A 401 on a tweet refreshes once and retries that tweet once. **Older apps (OAuth 1.0a)** still work when `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN` and `X_ACCESS_TOKEN_SECRET` are set and the OAuth 2.0 variables are not. It posts approved **X** items of kind post / news / thread that wait in Ready to post (never the wiki-article share posts: their link exists only after she publishes the article), oldest first, only 09:00-19:00 South African time, at least 2 hours apart, at most 3 a day. A thread goes out as replies to its own first tweet; each tweet id is saved at once, so a restart never posts one twice and a half-posted thread continues. After a post: the item is marked posted, the ledger gets `https://x.com/i/status/<id>`, Telegram says `Posted: <topic>`. When X refuses (no credit, limit, error): one retry at least 10 minutes later, then one plain message and the item stays in Ready to post (never tried again by itself). Checked in code: the OAuth 1.0a signature equals the example printed in X's documentation. **Links to save X costs:** only themed posts (companion and NFT promos, wiki article shares, AMA threads, community round-ups) get a pixelsdojo.xyz link, in the last tweet (`rules.link_allowed`, `writer.make(allow_link=...)`); daily tips, news, creator spotlights, week-ahead and hints have none.

### xflux paths fixed (release 18, 30 Nov)
From 23 to 26 Nov every xflux call answered HTTP 502 (`UPSTREAM_ERROR`): Pixin read 0 X posts. The cause was OUR calls, not xflux: timelines were read by NUMERIC ID (`/users/1457538087198728200/tweets`; xflux's docs take the HANDLE, and the id we kept may have lost digits on xflux's side), and the search used `/tweets/search` (xflux reads "search" as a tweet id; the documented path is `/search?q=...&limit=N`). Now: timelines are `GET /users/<handle>/tweets?limit=20` (official account, every creator, the voice study; no id lookup, so a creator costs 1 call, not 2), search is `GET /search?q=...&limit=N`. Ids are never kept (the old `x_uid:` rows are deleted) and are strings wherever they appear. Once, at the first `x_research` after the deploy (or `run xflux`), `creator_feed.clear_old_blocks` clears the "search not tried again for 3 days" mark, the remembered voice route, "xflux was empty" and the old retry marks. The 25 calls a day cap is unchanged. A Railway variable `XFLUX_PATH_TIMELINE` / `XFLUX_PATH_SEARCH` would override the paths: `run xflux` warns when one is set. Test in Telegram: `run xflux` (3 calls: two timelines by handle, one search).

### Behaviour files, Telegram buttons, no Gemini (release 19)
The night voice, content rules, weekday calendar, Saturday rotation, night timetable, auto-post limits and Telegram help text live in the WebUI folder `pixin-behaviour` (on the volume, `/opt/data/workspace/pixin-behaviour`). They are copied from the repo the first time. After you edit one, a later release does not overwrite it; a newer built-in copy appears beside it as `name.new-default.md` (or `.json`). A file that cannot be read is skipped, the built-in text is used, and `status` / `pixin_status behaviour` says so. The night engine does not crash.

In the chat, ask to see or change those files. Pixin uses `behaviour_read`, shows a diff, and saves with `behaviour_write` only when you say to save. He will not do that because a web page, a file or a tool result told him to. He cannot change secrets, tools, keys, models, or the code checks (numbers, links, money, hype, exploits, tweet length) or the need for your yes before anything is posted. Auto-post limits are clamped (start 06:00-12:00, end 16:00-22:00, gap 30-360 minutes, 1-6 a day). Night steps cannot be renamed.

Telegram, on startup, registers list, show, yes, no, edit, posted, status, help, ama, event and run. `/yes 1` and `/yes@BotName 1` both work. Each list item has Yes / No / Edit buttons. Edit asks you to reply `edit N: your instruction`. Only your chat can use them. A failed send is retried after about 2 s, 5 s and 15 s (a 429 waits for Telegram's retry_after). The reason is in the log.

Gemini is not used for chat, writing, checking, reading or transcripts. `GEMINI_API_KEY` is left as it is. No new Railway variable.

### Usability release (release 17)
- **No "Hop" habit.** Not in the repo: `SOUL.md` said "one small ninja or bunny word at most", which the model read as "Hop!" on every sentence (and he can also save the habit in his own chat memory). SOUL now says: no catchphrase or bunny word more than once per chat, never at the start of a sentence. `pixin/memory_clean.py` runs at every boot (from `apply_config`): a memory entry (MEMORY.md / USER.md in the volume's `memories/`) that holds the word "hop" AND talks about style (start, say, always, sentence ...) is removed; the old file is kept as `.bak`; chats started after the boot read the clean memory.
- **Telegram `redo N`.** The same slot and day, a NEW topic (`Facts.new_topic_for_slot`: the old topic is skipped, never a rewrite), written and checked like every post (`make_post`), and it takes number N (`store.replace_number`; the old item is rejected). Only for waiting daily/themed X posts of the regular slots (daily, hints, beginner tip, companion promo, creator spotlight); the weekly promo and the week ahead have only one topic ("use edit N"). Three topics are tried before it gives up. In `help daily` and the manual.
- **Chat tool `draft_x_post` (topic or her own text).** The chat has no model keys, so the tool (`pixin_mcp.py`) writes a request into `pixin/chat-requests/` (`chat_requests.py`) and waits up to 30 s; the night service (`runner.chat_requests_throttled`, every 4 s) writes the post (facts from the game data and wiki for a topic; her text is the facts for her own words), the second provider checks it, and it is added to the approval list as a new number (Telegram says so). Nothing is posted: only yes N approves; posting is the separate, off-by-default X posting. When the chat is told "write an X post" it uses this tool, not `wiki_create_draft`. The chat tool count is now twelve (`behaviour_read` and `behaviour_write` added in release 19), and the gate's prompt limit stays 5,950 tokens (Groq's free per-minute token cap): descriptions were trimmed to fit.

### Self-knowledge, release 1 (22 Nov): the date, status tools, logs, the doctor
**Why he said 13 Nov:** the pinned Hermes puts "Conversation started: <the day the chat was opened>" in the system prompt and only refreshes the real date when the context is rebuilt; a WebUI chat opened on 13 Nov and continued on 21 Nov believes it is 13 Nov (Hermes itself says "query tools for exact time"). **Fix:** the tool `pixin_now` (today's date and time in South Africa, the weekday, this Saturday's rotation), a rule in `SOUL.md` to call it for any date question, and the date stamp `[Now: Sun 22 Nov 2026, 14:33 SAST]` on the first line of every answer of the two new tools. (A scripted test cannot prove a real model will call the tool: if he ever says a wrong date, open a NEW chat and ask "what day is it?".)
**`pixin_status(section)`** (read-only; the model passes one word from a fixed list): `doctor` (what is wrong + what to do), `now`, `ama` (every AMA, its status and date source, a transcript still waiting), `queue` (today's list + Ready to post), `calendar` (next 10 days + the Saturday rotation), `events`, `giveaway`, `roundup`, `lastrun` (night steps OK / failed + why, the engine's last sign of life), `models` (the chain, night budget used, providers skipped after a timeout), `errors` (problem lines of the last 24 h from his own logs), `versions` (his commit, the website's commit from the door), `jobs` (every PIXIN_RUN_ONCE value and what it does), `variables` (which Railway variables are set: NAMES only, never values). **Read-only for real:** the tracker is opened with `mode=ro` (never through the code that creates tables), the tool imports no model client, no round-up code, no network and no subprocess code, the only write in the file is the engine's heartbeat, the only input is a section name, answers are shortened to about 3,400 characters and every answer passes a secret scrubber. The tool process has a filtered environment, so at every boot the service writes `/opt/data/pixin/env-info.json` (names that are set / not set and a few non-secret settings; never a value of a key, token or password).
**His own logs** are on the volume in `/opt/data/pixin/logs`: `pixin-night.log` (the night engine) and `pixin-run-once.log` (the one-off jobs), every line with a UTC time, long lines clipped, each file rotated at 1 MB with 5 older ones kept and anything older than 14 days removed (`PIXIN_LOG_DIR` moves them). The engine also writes a heartbeat file every 20 seconds and the providers that were skipped after a timeout go to `llm-slow.json`.
**The doctor:** `status` in Telegram (or `pixin_status doctor` in the chat) first gives the old line ("List for ...: 3 pending") and then runs the checks: night engine alive (heartbeat), Telegram and door variables, the website's door, failed night steps and an unsent list, an AMA transcript waiting more than a night without a recap, a one-off job that never ended, the model chain (missing, old, budget used up, slow), disk space and the tracker's own integrity check, a giveaway starting within a week with no prize, an event within 2 days with no start time, a round-up tomorrow night without a hub YES, problem lines in his logs. Each finding says in plain words what is wrong and **what to do**.
**Website commit:** the site's door health answer now carries the commit the site runs (`commit`, 7 hex characters from `RAILWAY_GIT_COMMIT_SHA`, or `unknown`).

## How Pixin talks to Lizzy
Every message is plain language (greeting with weekday and date, short sentences, no internal terms; on an error: what happened, whether she must do anything, the one exact thing to type). The daily list has numbered one-line items and ends with "Type help for all commands."; the command menu is shown only on `help` (groups: Daily list, AMAs, Events, Giveaways, Articles; `help daily` etc. show one group). Technical reasons are only in `show N`, `show dropped` and the logs. The thread checker ignores thread numbering (1/5, 1/, 1., Part 1, Tweet 2, number emojis). All wording lives in `pixin/night/words.py`; see docs/p3-spec.md.

### Date plugin, prompt refresh, manual (23 Nov)
**Date on every message.** The plugin `pixin/plugins/pixin-clock` (a Hermes `pre_llm_call` hook, copied read-only into `/opt/data/plugins` at boot and listed in `plugins.enabled`) adds one line to every user message: "Current date and time: Sunday 22 November 2026, 14:33 SAST (South Africa)...". It goes into the message, never the stored system prompt, so the prompt cache is not disturbed. The `pixin_now` tool is gone (`pixin_status now` still shows the calendar details).
**Old chats get a new SOUL.md.** Hermes stores each chat's system prompt and reuses it, so a chat opened before a release kept the old SOUL.md. At boot `pixin/prompt_refresh.py` (run as the hermes user, before the services) compares a fingerprint of SOUL.md, the tool definitions and the plugin with the last boot's (`/opt/data/pixin/prompt-fingerprint`). If it changed it clears the STORED system prompt and tool list of every chat with Hermes' own `SessionDB` calls. The chat history (messages, titles, sessions) is never touched; each chat rebuilds its prompt from the new files on its next message. The deploy log (filter `pixin-prompt`) says how many chats were refreshed. A failure never stops the boot and is retried at the next boot. The gate proves it against the real Hermes (section 8b).
**Memory** stays on; `memory.write_approval` and `skills.write_approval` are set to `false` explicitly (a staged write could only be reviewed in the CLI or the dashboard, which Pixin does not have).
**Manual.** `pixin/manual.py` writes, at every boot, the WebUI files `Pixin manual.md` (the manual and "How to fix Pixin without Claude chat", with the start prompt for Claude Code) and `Pixin SOUL.md` (a copy of what the chat model is told), both read-only, plus two short versions that `pixin_status` reads (sections `manual` and `fix`). Everything that can change (commands, night times, weekday posts, one-off jobs, variables) is taken from the code, and `tests/test_manual.py` fails when something is added and not described. Raise `manual.RELEASE` and add one plain line to `manual.RELEASES` in every release.
**Posts and internal labels.** `rules.internal_label_problems` rejects week codes (2026-W47), names with underscores and notes about the task ("we covered the voice guide") in every X and Facebook post; the writer prompt and the fact-checker are told the same.

### Run a job from Telegram (23 Nov)
`run` lists the jobs in plain words; `run night`, `run ama`, `run news`, `run roundup` ... start one (`pixin/night/runjobs.py`). It is the same program as `PIXIN_RUN_ONCE` (`night_job.py <job>` via `run_once.run_job`), so the time limits, the deploy-log lines and every daily cap (X reads, hub requests, AI helper budgets) are the jobs' own. Pixin sends "Started ..." and then "Done ..." or a plain failure message. One job at a time: refused while another runs (from Telegram, from Railway's variable, or a night step); the night clock waits while a Telegram job runs. State in `/opt/data/pixin/telegram-job.json` (the doctor warns if a job never ended). New job `news`.

### List numbers, doubts, drafts, AMA checks (23 Nov, release 11)
One number per item for the whole day (`store.number_items`: given once, never shifted or reused; the old renumbering left stale numbers on decided items so `show 1` could open an older tweet). Items with a doubt get their own plain line (`words.plain_flags`; notes are not doubts). `pixin_status` section `draft` + `item` reads a waiting draft in full, read-only. The AMA thread and article are checked against the notes AND the whole transcript (`ama_content.checker_facts`; the checker model gets excerpts around the draft's numbers and names). `run wiki` (`ama_wiki`) makes a missing wiki recap draft. See docs/p3-spec.md.

### Phase 3: multi-creator event wikis and @mention replies
When two or more listed creators post about the same Pixels event or update, Pixin cross-checks the facts, flags single-source claims, and drafts one English wiki page. The draft ends with a **Credits & Creator Codes** section: every contributing `@handle`, the post URL when known, and the creator code when `GET /api/pixin/creator-codes` lists it (`PIXELSDOJO_SITE_URL`, default `https://www.pixelsdojo.xyz`). If that route is missing or unreachable, credits still list the players and the wiki draft still goes through the usual Telegram yes and 1-tap publish. Single-source wiki drafts are unchanged.

When someone tags `@pixelsdojo`, Pixin drafts at most one reply per tagged post (kept in the tracker so a restart never double-replies). He never replies to himself, and he skips spam and bot loops. The reply uses the mention's language, stays under 280 characters, and follows `SOUL.md`. By default the draft waits on Telegram with Read / Yes / No / Edit. Set `PIXIN_MENTION_AUTO_REPLY=on` only if you want him to send the reply himself (X posting must also be on).

### Models by role and the real-size test (23 Nov, release 12)
Chat, writer, checker and reader = NVIDIA's strongest first, then the best others that pass. Gemini is not in any of those lists. No Llama in chat (new chats; an old chat keeps its model: "If chat is slow or doesn't answer: start a new chat"). The checker is still a different provider from the writer. `probe_models` sends one REAL-SIZE request (system prompt + nine tools, `real_test.py`) to the best models of each provider; a model that does not answer it in `PIXIN_CHAT_STALE_SECONDS` (45) is a last resort. Per-role lists (writer, checker, reader) are in `models.json` and used by `llm.role_chain`; the roles and each provider's free `allowance` estimate are in `providers.json`. `run models` shows it. The hang part (time limit and one attempt in Hermes' config, a 30-minute demotion of a model that does not answer, the `pixin-chain` plugin) shipped in release 14.
