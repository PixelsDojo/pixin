# Pixin: running spec (what Lizzy has asked for)

Last updated: 15 Nov 2026. Add to this as new wishes come up; Code builds from it phase by phase. Commit a copy to the pixin repo as docs/p3-spec.md.

## X decisions (settled)
- The Pixels Dojo X account (existing, established) becomes an automated AI-posting account with X's automated label (managing account = Lizzy's personal X).
- READING / research = xflux (third-party, READ-ONLY, not for posting). Variable XFLUX_API_KEY. Hard cap 25 calls/day (plan is 1,000/month).
  - Base URL: https://www.xfluxapi.com/api/v1 . Auth header: `Authorization: Bearer xflux_...` . Example: GET /api/v1/users/<username> . Also user timelines, tweet search, single tweet by ID, account monitors (dashboard-configured; webhooks on paid plans only).
  - Docs: https://www.xfluxapi.com/docs and https://www.xfluxapi.com/llms.txt . MCP package @xflux/xflux-mcp-server (tools: xflux_get_user, xflux_search_tweets, xflux_get_user_tweets, xflux_get_tweet, monitors).
- POSTING + replies = Lizzy's own X developer app (pay-per-use; keys in her password manager, variable names chosen in P5). Credits bought later.
- NO Buffer.
- AI-generated replies may need X's prior approval: check in P5.

## Setup (P1 done, 14 Nov, main 2977326)
- Own Railway service `pixin` in the Pixels Dojo project, repo PixelsDojo/pixin, branch main, volume /opt/data.
- Hermes Agent v0.22.5 + WebUI, pinned. One service, one volume, one HERMES_HOME.
- WebUI = the only web door (it is Lizzy's dashboard: chat, sessions, jobs). The agent's separate admin dashboard is removed and can never start.
- Telegram = daily numbered approval list + alerts only.
- Tools: memory, session_search, clarify + the Pixin wiki tools (P2). No terminal, file, browser or code.
- Free models only (free_only on). Probe has daily call budgets and backs off on rate limits.
- Fully separate from the Lizzyland bots.

## Self-knowledge: Pixin must work without Claude (from Lizzy, 21 Nov)
- Problem: the WebUI chat Pixin can't see his own jobs (AMA list, queue, schedule, logs), didn't know today's date (said 13 Nov on 21 Nov), and has no readable documentation. Lizzy can't see SOUL.md. If Claude isn't available, she must still be able to run, check and fix him.
- Wants:
  1. Today's date/time (SAST) in every chat.
  2. Read-only status tools in the chat: AMA list + status, approval queue + Ready to post, upcoming calendar/rotation, events, giveaway, round-up, last night run (OK/failed + why), model chain health, recent errors, live commits, which PIXIN_RUN_ONCE values exist and what they do.
  3. His own logs kept on the volume (last days, rotated) so he can read and explain them.
  4. A plain-language manual in the WebUI file panel (SOUL.md visible + "Pixin manual.md": what he does, schedule, commands, Railway variables, how to fix common problems step by step), updated in every release.
  5. A "doctor" check (chat + Telegram `status`): runs the checks and says in plain words what's wrong and what to do.
  6. "How to fix Pixin without Claude chat" guide: start a Code session, the standing start prompt, the rules (gate, main only, site first), where the spec/handover live.
- Still read-only: no terminal, file-write, browser or code tools for the chat agent.
- Release 1 (built 22 Nov): items 1, 2, 3, 5. Release 2: items 4 and 6.

## Models (done 15 Nov)
- 24bd9bf fixed-order chain; a0f529d GitHub Models removed; eebb97e site probe reused only when the key fingerprint matches. Chain: 5/5 providers (NVIDIA primary, Cloudflare, OpenRouter, Groq, Gemini with Pixin's own key). Mistral/Cerebras skipped.

## P2 (done, 14 Nov): wiki door, game knowledge, voice
- Site 9af4417: token-protected /api/pixin/* door, drafts only, author "Pixin" (not admin).
- Pixin 29c1362: MCP tools wiki_search, wiki_read, game_lookup, wiki_create_draft, list_my_drafts; SOUL.md.
- Pixin f3333df: PIXIN_RUN_ONCE switch runs jobs from Railway variables, results in the deploy log. Lizzy has no shell.
- Coverage map (draft id 90, keep as draft, never publish): 45/45 pages read; 22 are AMA recaps; missing topics Honey (has game data), Guilds, Chapters, Premium membership (need Lizzy); 9 thin pages incl. beginner guides; 19 without summary; possible duplicate "Staked App" vs "How to Use the Stacked App".

## P3 split (agreed 15 Nov, report by Code)
- P3a-1 engine: scheduler, tracker + idea bank, weekly calendar with extras, writer + checker (checker on a different provider), queue, voice-guide job. Sources: Pixels Post feed, wiki door, xflux.
- P3a-2: YouTube AMAs, community.pixels.xyz, and extras depending on them (AMA thread + wiki draft, event alerts, giveaway reminder).
- P3b: suggested edits (site release first).
- P3c: Drive, text backups, housekeeping.
- YouTube transcripts are blocked from cloud servers: fallback = video description/chapters + Lizzy pastes the transcript (Pixin asks her for it 24h after an AMA).

## Editing existing pages (P3b) - BUILT in release 14 (24 Nov)
- Every edit is a SUGGESTED EDIT, never direct: exact-text suggestions (find + replace / insert, with a reason), because whole-page revisions would break the door's no-raw-HTML rule and rich pages.
- /admin shows before/after with approve / reject. Nothing on a live page changes until Lizzy says yes.
- Uses: summaries (meta descriptions) and keywords, beef up thin pages, fix out-of-date pages, merge duplicates.
- Same for Lizzy's own and contributors' pages. Never delete pages.

## First job: study and access test
1. Read the existing Pixels Dojo X posts via xflux (within its cap) to learn the tone.
2. Read the whole wiki through the wiki door. (Done in P2.)
3. Read the community hub request boards. (P3a-2: `community_test` built 19 Nov; the page is a JS shell, but the page's own script loads the requests from a public read-only endpoint, api.community.pixels.xyz/v1/feature-requests, no login/key: `community_test:2` probes it (robots.txt, ONE request, max 8, 1.5 s apart). Never use or show the request authors. Max 1 API call a week. The Saturday round-up is built only after a YES on Railway.)
4. Report back: a draft voice guide based on the real posts, for Lizzy's approval.

## Voice and persona (from Lizzy, 13 Nov)
- Pixin is the bunny ninja (Lizzy's own pixel art). No "Pixels Professor" label.
- Knowledgeable and to the point, but friendly and helpful.
- Excited about Pixels, but no hype, no filler ("Don't miss out!").
- Common crypto/gaming abbreviations (gm, lfg, wagmi, idk, tldr) used lightly.
- Some emojis, not too many. Simple, translator-friendly words. Own broadcasts default to English; creator spotlights may credit a non-English post. Not wordy.
- Tone learned from the existing Pixels Dojo posts.

### Content level (from Lizzy, 16 Nov)
Posts and wiki articles must be MORE ADVANCED. No basics every player already knows (where to get Clayum, starter resources, first-day tasks).
- Audience: mid to advanced players. Strategy, efficiency, hidden mechanics, numbers from game data, what is new or changed.
- Writer prompt carries this audience rule; the checker rejects drafts that are beginner basics (they never reach the owner).
- Tracker keeps a "too basic, never post" list, seeded with Clayum; the idea bank never suggests anything on it. It grows with Telegram replies `basic 2` or `basic: <topic>`.
- Beginner material goes only into the wiki's beginner pages, never into daily posts (wiki pages marked Beginner are not used for daily tips).

### Posting by hand (from Lizzy, 16 Nov, until P5)
Lizzy posts to X manually from the browser where the WebUI is open. Telegram stays the quick approval (04:30 list; yes / no / edit). Approved posts are collected
in ONE WebUI file, "Ready to post" (newest first): each post is its own block holding only the final text, threads split per tweet with a "Tweet 1/5" label
above each block, rejected items never there. Telegram confirms with one short line: "Ready to post: 2 items in the WebUI".

## Tagging
- Always tag @pixels_online (first tweet of a thread).
- AMA threads: also tag whoever ran the AMA: Heidi = @heidichristne, Luke (handle to confirm), co-hosts e.g. AlRicky = @AlrickChewy.
- Creator spotlights: tag the creator.

## Links
- Always link to pixelsdojo.xyz pages (wiki articles, /companion, /merch), never off-site where an on-site page exists. In threads, put the link only in the last tweet (link posts cost more on the X API).

## Content rules (approved by Lizzy)
- No money talk: never predict the PIXEL price or tell anyone to buy or sell. Facts about rewards are fine.
- Only confirmed news. Rumours or leaks not at all, or only if clearly labelled "unconfirmed".
- Exploits and bugs: never explain how to use one; point people to report it to Pixels.
- No botting tips. No bashing other games, guilds or creators.
- Trolls: one polite factual answer, never an argument. Anything nasty goes to Lizzy as an alert.
- Mistakes: draft a correction for Lizzy's approval.
- Promos are honest; giveaways follow X's rules.

## Mission
1. Keep the wiki current: new wiki articles as Pixels developments happen, each shared to social media.
2. Promote education: recycle wiki info as posts, especially hints and tips.
3. Draw attention to Pixels Dojo services: NFT merch printing and the Companion.
4. Elevate other creators.
5. Answer people who tag Pixels Dojo (P5).
6. SEO and reach: Google-friendly wiki articles (clear title, headings, meta description, keywords, internal links, FAQ) and about 1–2 hashtags on X; more on Facebook and TikTok.
7. Discuss community requests from the community hub boards, explained with game data and companion knowledge.

## Content calendar (confirmed by Lizzy)
About 2 posts a day, 7 days a week: 1 daily Pixels post + 1 themed slot.

| Day | Daily Pixels post | Themed slot |
|---|---|---|
| Mon | Tip or news | Companion promo (weekly) |
| Tue | Tip or news | Wiki article #1 + social share |
| Wed | Tip or news | Creator spotlight: best creator post of the week, added to Dojo Picks + shared |
| Thu | Tip or news | NFT printing promo (weekly) |
| Fri | Tip or news | Wiki article #2 + social share |
| Sat | Tip or news | Hints and tips (recycled wiki) or community board requests round-up |
| Sun | Tip or news | Week ahead: upcoming events + what's new |

Extras, OVER AND ABOVE the 2 daily posts (never replace a slot):
- AMA thread: from 24h after an AMA, look for the transcript (or ask Lizzy for it); recheck daily until found. Then X thread + wiki draft (Canva AMA template as image 1).
- News: nightly check of the Pixels Post and X. New development → posts for all written channels for approval.
- Events: tell Lizzy straight away when announced, remind her on the day at the start time. (Built, 19 Nov: sources = Pixels Post + @pixels_online timeline, within the xflux cap; date/time read by code, start time missing = Pixin asks on Telegram `event time N HH:MM`; all times SAST; no time = no day-of reminder, only the announcement alert.)
- X giveaway once a month; remind Lizzy a week ahead to get prize details ready. (Built 19 Nov: see the Giveaways section.)

## Giveaways (from Lizzy, 19 Nov 2026)
Monthly X giveaway. The post shows the prize (usually an NFT) plus runner-up prizes. To enter: like the post, tag a friend in a reply, follow Pixels Dojo (@pixelsdojo). All eligible entrants go into a random wheel spin that picks the winner and the runner-ups.
**NOW (P3a-2, built):**
- Lizzy gives Pixin the date, the prize and the runner-up prizes in Telegram (`giveaway 2026-12-12`, `giveaway prize: ...`, `giveaway runnerups: ...`, optional `giveaway ends YYYY-MM-DD`; `giveaway` shows the state). A week ahead (or when the date is set later) Pixin reminds her to get the prize details ready.
- With a prize, Pixin drafts the giveaway post with the three entry steps for her approval (writer + checker on another provider, same rules as every post; `giveaway post` drafts it right now). It never adds other conditions, odds or delivery details.
- Lizzy checks the entries and spins the wheel herself, then tells Pixin: `winner @handle`, `runnerup @handle` (several at once allowed, `winner remove @handle` undoes). Pixin NEVER picks a winner. Pixin drafts the winner post for approval (the winners' handles are added by code; tonight, or right now with `giveaway winners`).
- The giveaway date is the day it starts; the next month's date is asked on the 1st to 3rd once the last giveaway is over (25 days after its date).
**P5 (later, NOT built; the data is ready):** Pixin collects the likers, the tag replies and a follow check, does a fair logged random spin (a wheel GIF/video is ideal), and sends Lizzy the list and the result to approve BEFORE anything is announced.
Data for P5 (tracker tables): `giveaways` (date, ends, prize, runner-up prizes, rules), `giveaway_entries` (per giveaway and handle: liked, tagged, follows, eligible, source), `giveaway_draws` (per draw: method `manual` now / `auto` in P5, seed, number of entrants, winners with places, status `recorded` / `proposed`: a proposed draw waits for her yes).

## Approvals and automation
- Start: everything goes into the daily approval list for Lizzy's yes.
- Later: standing approvals per post type once proven accurate.

## Content tracker
- Ledger of every topic covered: date, platform, link, topic.
- Idea bank: Lizzy's ideas plus Pixin's suggestions, each marked covered or not. No repeats.
- Already covered (seed the ledger): 15 Nov 2026, wiki + X thread, AMA recap 11 Nov 2026, https://www.pixelsdojo.xyz/pages/ama-recap-11-nov-2026
- Backlog (from Lizzy): the new HUD, the new backpack, the new player controls, the Neon Zone update, the 2 AMAs between 16 Sep and 11 Nov (wiki recaps stop at 16 Sep), current community board requests.
- From the coverage map: Honey article; Guilds, Chapters, Premium membership (Lizzy's input); summaries for 19 pages; beef up 9 thin pages (beginner guides first); merge the Staked/Stacked duplicate.
- Game-update items need Lizzy's screenshots (only she plays).

## Sources he watches
- Pixels YouTube (AMAs), the Pixels Post (Substack), X via xflux (cap 25 calls/day), community.pixels.xyz incl. request boards, pixelsdojo.xyz wiki and companion knowledge.

## Media
- Graphics from Lizzy's Canva frames + text, plus images inspired by Pixels. Videos later (P6) from Lizzy's screenshots/recordings + music.

## Google Drive (P3c) - ONLY the post-save job was built (release 15); inventory, housekeeping and the rest below are NOT planned
- Pixels Dojo Google account on normal free Gmail. OAuth app "In production", scope `drive`, "unverified app" warning expected. Authorize via Google's OAuth Playground with her own client (no shell). Token only in Pixin's variables. Tool limited to the root folder. Permanent delete blocked in code (bin only).
- Variables: GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN, GDRIVE_ROOT_FOLDER_ID.
- Folders: 01 Inbox, 02 Brand, 03 Music, 04 Pixin Output, 05 Archive, 06 Posts (Facebook, X, TikTok, YouTube, Pixels Dojo Blog).
- Pixin reads everything, writes only to Pixin Output and Posts, moves used Inbox files to Archive, never touches Lizzy's uploads otherwise.

## Text backups
- Final approved words of every post/thread/blog/wiki article as a text file in the matching 06 Posts subfolder, named date first ("2026-11-14 Facebook post - <topic>.txt"). Only once approved.

## Only correct things kept
- Only approved items in Pixin Output and Posts. Rejected/unapproved drafts and images removed in daily housekeeping (Drive bin + Pixin's server). Pixin may only bin his own files marked rejected/unapproved.

## Drive inventory
- Index of everything in the Drive (file, folder, date, type, status, used for), updated on every change and checked against Google's change list daily.

## Daily schedule (confirmed)
- Night 01:00–03:30 SAST: research, news, AMA check, drafts, checker pass.
- 04:30 SAST: one numbered approval list on Telegram.
- Daytime: publish approved items at good times; event reminders at event time.
- Daily housekeeping: silent unless something fails (one Telegram alert).

## Phases
- P3a-1, P3a-2, P3b, P3c (above). P4 Telegram approvals. P5 publishing (X API with Lizzy's own developer app, Discord, Dojo Picks, replies when tagged). P6 media.

## YouTube transcripts (from Lizzy, 16 Nov)
All three direct ways (library, watch page, player endpoint) are blocked from Railway (IpBlocked / HTTP 429 / LOGIN_REQUIRED). Method D: send the public YouTube URL
to Gemini with Pixin's own GEMINI_API_KEY (Google fetches the video; free tier up to 8 hours of video per day). Ask for a full transcript with timestamps and speaker
names (Luke/Heidi/guests); low media resolution; if one call is too big for the free per-minute limits, split into 15-minute pieces with start/end offsets.
This is the AMA transcript source in P3a-2. Fallback: Lizzy pastes the transcript.

## Post rules from the first 04:30 list (from Lizzy, 17 Nov)
1. A draft the checker flags (invented facts, too long) is rewritten automatically (at most 2 rewrites) BEFORE it reaches the list. Still failing: dropped, and the list says one line: "item dropped, reason: ...". A draft that no other provider could check is dropped too.
2. Over 280 characters: split into a thread automatically; the link only in the last tweet.
3. Never start a post with @. @pixels_online goes at the END of the first tweet.
4. One link per post. News links go to https://www.pixelsdojo.xyz/news (the site's Pixels Post feed), never straight to Substack.
5. The checker is a strict fact-checker ("Vimes"): every number, name and date must appear with the same value in the FACTS or the source article (Pixels Post text, game data, wiki); anything else fails. Always a different provider from the writer. Code also checks every number and @handle against the facts.
Voice guide: the study reads the timeline BY HANDLE (/users/pixelsdojo/tweets?limit=N, as xflux's docs say; release 18), then a "from:pixelsdojo" search (/search) as the fallback.

## AMA transcripts (decided 17 Nov)
- YouTube blocks Railway; Gemini video method is too slow. Lizzy pastes the transcript herself.
- Pixin detects new AMAs/live streams (Pixels YouTube channel feed and/or @pixels_online posts) and sends a Telegram reminder 24h after the stream: "AMA transcript should be out: paste it". He keeps reminding daily until she pastes it. Then: X thread + wiki draft.

## Articles from Lizzy (asked 17 Nov)
- Lizzy sends Pixin her text (typed, pasted or a Word .docx) plus pictures (screenshots).
- Pixin edits it into a Google-friendly wiki article (title, headings, meta description, keywords, internal links, FAQ), keeps her facts and meaning, places her pictures, and creates a wiki draft with the images.
- He sends a preview link; Lizzy approves; it gets published (until P5: she presses publish in /admin). Plus an X share post for approval.

## Build order for these (17 Nov, approved)
2a AMA detection + daily reminder + transcript intake (Telegram .txt file, or several messages "transcript: ..." then "transcript done"; a .docx works too). Channel: @pixels_xyz, id UCGWT4IEdvQNO8ttikHiuJLA.
2b the X thread + wiki draft from a pasted transcript. 2c article intake (text/.docx) -> Google-friendly wiki draft + preview link + X share post. 2d pictures: a minimal image upload endpoint on the wiki door (the site) and an `img` block.
Method D (Gemini video) is parked: the code stays, off by default.

## Community requests round-up (decided 19 Nov, built release 6)
- Source: the hub's own public read-only endpoint (api.community.pixels.xyz/v1/feature-requests?view=hot|progress|funded&status=open), no login/key. robots.txt first, 1.5 s between requests, 3 data requests, ONLY on round-up Saturdays (none on other days), counted before each request (cap 3 a day). Never author names (also not inside bounty/stage objects).
- Saturday rotation (counted from 28 Nov 2026): beginner tip every other Saturday; of the other Saturdays the round-up every second one (first: 5 Dec 2026), hints in between; `PIXIN_COMMUNITY_EVERY=1` = every free Saturday.
- Featured: top 3 by votes (not featured in the last two round-ups) + up to 2 new this week + what moved to in progress / funded since the last round-up. The first round-up has no baseline: "in progress / funded right now", never "moved". Explained with game data only when the game lookup has something; wording is always "players are asking for", never promises, no PIXEL amounts, no rumours.
- Link: the evergreen page pixelsdojo.xyz/community-requests (updated only after Lizzy approves; "Player suggestions, not a roadmap"). X thread: 4-6 tweets, 1-2 hashtags in the first tweet only; Facebook 3-5 hashtags; two items in the 04:30 list; approving either updates the page first.

## AMA dates (decided 20 Nov)
- The YouTube feed gives the day a stream was scheduled, not the day it aired: use the stream page's real start where available (flagged "from the feed" when not); the owner can set the real date with Telegram `ama date N YYYY-MM-DD` or the /admin Pixin form (a field next to the transcript box + an AMA date form for any AMA). A changed date updates the title (if it names the old date) and makes the recap thread + wiki draft again (an approved one stays; she deletes the old wiki draft). AMA 1 was corrected to Wed 18 Nov 2026.

## How Pixin talks to Lizzy (decided 22 Nov, built in the checker + plain-language release)
Lizzy has ADHD and no shell, so every message from Pixin must be easy to read. These rules apply to Telegram, the WebUI chat (SOUL.md), the doctor / `status` and every template in the code. The words live in one place (`pixin/night/words.py`).
- **Greeting.** A short, friendly hello with the weekday and the date ("Hi Lizzy, it is Monday 23 Nov.").
- **Plain words.** Everyday words and short sentences. No internal terms the owner never needs: "facts", "checker", "item dropped", "thread:", job names, slot names, raw error text.
- **Errors.** Say what happened, whether Lizzy has to do anything ("You do not need to do anything" when she does not), and the ONE exact thing to type or press when she does.
- **The daily list.** At most 6 lines before the items. Items are numbered, one plain line each ("1. X post - gm Pixels..."). The list ends with "Type help for all commands." and carries NO command menu. A skipped idea is one plain sentence ("I skipped 1 idea ... You do not need to do anything.").
- **Help.** The long command menu appears ONLY on `help`, split into groups: Daily list, AMAs, Events, Giveaways, Articles. `help daily` (or amas, events, giveaways, articles) shows one group. A message Pixin does not understand gets one line ("Sorry, I did not get that. Type help to see what you can say."), never the menu.
- **Technical reasons** appear only in `show N` (who wrote it, who checked it, what was flagged), `show dropped` (why an idea was skipped) and the logs. The raw reason is kept in the item, so nothing is lost.
- **Say what you did and did not do** (also in SOUL.md).
- **Checker and thread numbering.** Numbers that only count the tweets of a thread (1/5, 1/, 1., 1), (1/5), [1/5], Part 1, Tweet 2, 1 of 5, number emojis) are not facts and are never checked. A real number in the text (12 new quests) is still checked against the facts.
- **Audience (SOUL.md).** For Pixin's own topic picks the readers are mid-to-advanced players (no basics like Clayum or first-day tasks). Lizzy's articles, AMAs and news are always shared.

## Date plugin, prompt refresh, manual (decided 23 Nov, built in releases 9 and 10)
Checked against the Hermes v0.22.5 source in our image (the docs site is not reachable from the build machine).
- **Date:** the `pixin-clock` plugin (`pre_llm_call` hook) puts today's South African date and time on every message. It replaces the `pixin_now` tool.
- **After a SOUL.md / tools / plugin change:** Hermes reuses each chat's stored system prompt, so boot clears the stored prompts (never the history) when a fingerprint changed (`pixin/prompt_refresh.py`).
- **Skills are not used for the manual:** the skills toolset adds three tools and an index to the prompt (inside the token budget) and `skill_manage` would let the model write its own skills. The manual is served by `pixin_status` (sections `manual` and `fix`) and as read-only files in the WebUI file panel (`Pixin manual.md`, `Pixin SOUL.md`), regenerated at every boot from the code.
- **Memory** stays on with `write_approval` off. **Fallback and cron:** unchanged (chat uses the native `fallback_providers`; the night engine keeps its own chain and timers). **Later phases:** no Google Workspace or xurl skill in v0.22.5; build our own tools with approval when P3c / P5 come.
- **Posts:** internal labels, week codes and notes about the task are blocked by code (`rules.internal_label_problems`) and the writer and the fact-checker are told.

## Run a job from Telegram (decided 23 Nov, release 10)
So Lizzy does not need Railway to start a job: `run` alone lists the jobs in plain words; `run night`, `run ama`, `run news`, `run roundup` (and the other words in the list) start one now. It is the SAME program that `PIXIN_RUN_ONCE` starts at a redeploy (`night_job.py <job>` through `run_once.run_job`: same time limits, same output in the deploy log with the prefix `[pixin-run-once]`, and a START line marked "started from Telegram").
- **Messages:** "Started: ..." at once, then "Done ✅ ..." or a plain failure message (what happened, "You do not need to do anything", the one thing to type: `run <word>`). A daily limit that is used up is said in plain words.
- **One job at a time:** a second `run` is refused ("I am already busy ... Only one job runs at a time") while a job runs from Telegram, while a `PIXIN_RUN_ONCE` job started by Railway has not ended (its marker says started, less than 75 minutes old), or while a night step is working. While a Telegram job runs the night clock waits.
- **Caps:** nothing is bypassed. The X read cap (`XFLUX_DAILY_CAP`), the hub cap (`API_CAP_PER_DAY`) and the AI helper budgets are enforced inside the jobs, as before. `run roundup` is the existing trial of the Saturday round-up (it shows what would be featured; nothing is saved or posted; it counts in the hub's daily cap).
- **New job:** `news` (the first night step on its own). `help jobs` is the new help group; the manual and the how-to-fix guide explain it. The doctor warns when a job started in Telegram never reported an end.

## List numbers, doubts, reading a draft, AMA checks (decided 23 Nov, release 11)
- **One number per item for the whole day.** A number is given once (the next free one) and never changes or is reused: list, `show N`, `yes N`, `no N`, `edit N`, `note N` always mean the same item. Older releases renumbered the pending items at every list and left the old numbers on decided items, so two items shared a number and `show 1` opened an older tweet; `number_items` now repairs such duplicates (the pending item keeps the number) and `by_number` prefers a pending item. Test: every number of a list, sent twice with approvals in between, opens and approves exactly that item.
- **Doubts in plain words.** An item with a doubt gets its own line under it ("⚠ My second reader was not sure about it. Type show 3 to read it."). A flag that is only information (for example "approving this also saves the wiki recap draft") is a note, shown in `show N`, not a doubt. The technical text stays under "Details" in `show N`.
- **`pixin_status` can read a waiting draft** (section `draft`, argument `item`): the full text, its doubts in plain words, and for a wiki recap the draft article; read-only (the tracker is opened read-only).
- **AMA checks compare with the whole transcript.** The writer sees the short notes, but the number check (code) compares with the notes AND the whole transcript, and the checker model gets the notes plus excerpts of the transcript around the draft's numbers, dates and names (the right part of a 60,000-character text). A two-digit year with an apostrophe ('26) is the year in the facts. When a number is still refused, the log says where it stands in the draft.
- **Missing wiki recap draft.** The wiki draft of an AMA recap is created only when the item is approved; if the article step failed the item keeps only its X thread (and says so). `run wiki` (job `ama_wiki`) makes the missing article from the facts stored with the item and the whole transcript; the item keeps its number.

## Models by role and the real-size test (decided 23 Nov, release 12)
Her chain of 15 Nov (NVIDIA nemotron-3-ultra, Cloudflare llama-4-scout, OpenRouter ernie-5.5-flash:free and particle-1:free, Groq qwen3.8-27b and gpt-oss-20b, Gemini) showed that the chat kept falling to llama-4-scout, which never answered. Free providers stay free (`freeOnly` unchanged).
- **Real-size test (`pixin/real_test.py`, run by the probe after the canaries):** one request as big as the real chat request (the SOUL.md system prompt plus the nine tool definitions, about 24,000 characters, about 5,900 tokens), with `PIXIN_CHAT_STALE_SECONDS` (default 45) to answer. A model that passes the small canaries but does not answer it moves to the last-resort tier (`tier_of`). At most 3 models per provider per pass and 6 requests per provider per day (ledger `real:<provider>`), a result is reused for a day; a 429 or a key problem is not recorded. `PIXIN_REAL_TEST=off` switches it off. The probe version is 6 so every machine tests again after this release.
- **Roles (`providers.json`, `roles`):** `chat` = NVIDIA's strongest, then Gemini's best, then the best other models that pass, and never a model whose id matches `exclude` (Llama) unless nothing else is usable. `writer` = strongest first (Llama may stay for short jobs; `long_exclude` drops it for long prompts). `checker` = strong models only (never the "good" tier), never Llama, and at call time never the writer's provider. `reader` = the AMA transcript parts alternate between the `spread` (2) providers with the biggest free `allowance` (an estimate of free tokens a day per provider, editable). The probe writes the lists to `models.json` (`selection.roles`); `llm.role_chain` uses them; without them every job uses the chat chain.
- **Rules after the live check of 23 Nov (release 13):** a model that FAILED the real-size test (an error, no answer in time, invented tool names, http-4xx) is in no role list and never primary; "NVIDIA first" is only for an NVIDIA model that passed (before any test has run, the best one). Chat also drops models whose real-size answer took longer than 15 s (`PIXIN_CHAT_MAX_SECONDS`). Models not tested yet come after the tested ones. If nothing passes, chat still gets the least bad model and the note says so. The checker list has at least 2 models on at least 2 providers (strong ones first, then the best "good" ones that passed and answered within 30 s), so one is never the writer's provider.
- **Round-up filters (release 13):** the money filter matches the token (`$PIXEL`, `vPIXEL`, `PIXEL` in capitals), the phrases "Pixel(s) token/price/...", and "burn" only next to token / NFT / coin / PIXEL; the game words "Pixel", "Pixels" and "burning" alone never match. Request descriptions are cut at a word end with an ellipsis; a text that stops in the middle of a word loses that partial word.
- **`run models`** (job `chain`) prints the chat / writer / checker / reader lists and the real-size results.
- **Limit (WebUI):** a chat remembers the model it was started with, so the new chat order applies to every NEW chat; an old chat keeps its model. The manual and the how-to-fix guide say so: "If chat is slow or doesn't answer: start a new chat. Old chats keep the model they started with."

## NEXT small release: the chat hang part (not shipped; decided 23 Nov)
Built on 23 Nov and shipped in release 14 (24 Nov).
- `apply_config`: `providers.<id>.stale_timeout_seconds` (45) for every model in the chain and `agent.api_max_retries: 1`, so Hermes gives up on a model that does not answer and tries the next one (Hermes' defaults wait minutes).
- the plugin `pixin-chain` (`api_request_error` hook): a model that timed out or failed with a server error is written to `chat-slow.json`; a stale stream shows up in the hook as "Connection error" with no status after about the limit, and that counts. For 30 minutes (`PIXIN_CHAT_DEMOTE_MINUTES`) `build_config` puts the model at the END of the chain (the one-minute drift check applies it), then it comes back. 429 and 4xx are Hermes' own business and are not marked. It also writes `chat-errors.log` (one line per failed request).
- gate section 18b (hang flag on the OpenRouter stand-in): the reply is not lost, the model is marked and moved to the end, a new chat goes straight to a working model, the mark runs out. On the real Hermes all of this worked; the open question is **open chats**: the WebUI pins each chat to the model it started with, so an open chat still asks the hanging model first and waits the limit on every message. Options for that release: accept it (documented), or move the pinned model of open chats.

## Later (not planned)
The project is finished at release 16. These were wished for and are NOT planned or built:
- replies when someone tags Pixels Dojo: Phase 3 drafts one reply per tag, in the mention's language, under 280 characters, queued on Telegram unless `PIXIN_MENTION_AUTO_REPLY=on`
- giveaway checks (likers, tag replies, follow check, a fair logged random spin)
- Discord
- Dojo Picks
- wiki auto-publish (Pixin never publishes; she does)
- standing approvals per post type
- merging duplicate wiki pages
