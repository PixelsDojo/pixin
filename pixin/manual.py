#!/usr/bin/env python3
"""Pixin's manual, written for Lizzy in plain language and generated from the code, so it cannot drift from what runs.

At every boot (so on every release) this writes:
  - the WebUI file "Pixin manual.md"  (the full manual + "How to fix Pixin without Claude chat"), read-only
  - the WebUI file "Pixin SOUL.md"    (a copy of what the chat model is told, read-only)
  - pixin/manual-short.txt and pixin/fix-short.txt: the same two parts, short enough for pixin_status (sections "manual" and "fix"), read-only for the chat.
Everything that can change is taken from the code itself: the commands (approvals.GROUPS), the night times (runner.STEP_TIMES), the weekday posts (calendar.THEMED),
the one-off jobs (status.JOB_HELP) and the Railway variables (apply_config.TRACKED_VARS). A test fails when something is added to the code and not described here.
Never stops the boot: a failure is printed and the old files stay."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR") or os.path.join(HERMES_HOME, "pixin")
WORKSPACE = os.environ.get("PIXIN_MANUAL_DIR") or os.path.join(HERMES_HOME, "workspace")
MANUAL_FILE = "Pixin manual.md"
SOUL_FILE = "Pixin SOUL.md"
SHORT_MANUAL = "manual-short.txt"
SHORT_FIX = "fix-short.txt"
SOUL_SRC = os.environ.get("PIXIN_SOUL_SRC") or os.path.join(HERE, "SOUL.md")

# the number of the release this manual is written for: raised in every release, with one plain line in RELEASES (a test keeps the two in step)
RELEASE = 25
RELEASES = [
    (25, "Hands-off mode: with PIXIN_AUTO_APPROVE=on, posts that passed the check queue for X and the 04:30 Telegram is one short daily summary. A new AMA tries free YouTube captions first, then the existing Gemini fetch, and you can still paste a transcript. Wiki pages follow the site publish mode. A game name that is already in the source is kept, and one busy creator read does not stop the rest."),
    (24, "Once a week, Thursday 11:10 SAST after the AMA recording is published, Pixin looks for this week's AMA by its YouTube video ID (the title is the same every week) and tries to fetch the transcript. The recap and your approval list follow in that same cycle. If the fetch fails he asks you once at 13:00 to paste it. Type ama fetch or run ama_fetch any day to do the latest AMA on the channel now."),
    (23, "Once a week, the morning after the Wednesday AMA, Pixin looks for that AMA and tries to fetch its transcript himself. If that fails he asks you once to paste it. Type ama fetch or run ama_fetch any day to do the latest AMA now."),
    (22, "When two or more creators post about the same Pixels event, Pixin drafts one English wiki page, flags single-source claims, and credits every contributor with their creator code when the site lists it. If someone tags @pixelsdojo, he drafts one reply in their language, under 280 characters, and asks you on Telegram unless you turn auto-reply on."),
    (21, "A Pixels Post issue that covers several topics is split into one X draft and one wiki draft per topic. Type catchup to draft recent issues that were seen before posting was on, without repeating anything already posted. Drafts have Read / Yes / No / Edit buttons; questions do not. Pixin can credit creators in their own language. After you edit a draft he remembers a short style lesson, never the post itself."),
    (20, "When you tag Pixin on X from your personal account, he can repost that post: at once if Auto-publish is on, or with Repost now / Skip buttons. He also nominates a creator post of the week for Dojo Picks, in any language, with an English summary and Feature / Skip buttons."),
    (19, "You can change how Pixin writes, the weekday posts, the night times, the auto-post limits and the Telegram help text, from the chat or from the pixin-behaviour folder in the WebUI. He shows the change first and saves only when you say so. A bad edit is ignored and the built-in text is used. Telegram has a command menu, slash commands and Yes / No / Edit buttons. Gemini is no longer used. If X reading is rate-limited, that night's creator reads stop and continue tomorrow."),
    (18, "Pixin can read X again. Since 23 Nov every X read failed because he asked xflux the wrong way (a number instead of the account name, and a wrong search address). Now he reads by name, which also costs one read per creator instead of two. To test it, type run xflux in Telegram (3 reads)."),
    (17, "New in Telegram: redo 3 gives you a new post on a NEW topic in place of number 3. New in the chat: ask for an X post and Pixin drafts it and puts it on your approval list (he never posts it himself). Pixin no longer starts his sentences with a catchphrase like Hop, and an old memory that told him to is removed."),
    (16, "Pixin can post your approved X posts himself, in the daytime, at most 3 a day (off until you set X_POSTING to on and add the X posting variables). Only themed posts (promos, wiki article shares, AMA threads, round-ups) now carry a pixelsdojo.xyz link, in the last tweet; daily tips and news have none, to save X costs."),
    (15, "Pixin can save every post you approve to Google Drive as a text file (06 Posts, one folder per platform). It is off until you set 4 variables; the manual has a 10-step guide with no computer tools. He only adds files under your one root folder and never deletes anything."),
    (14, "Pixin now suggests small fixes to existing wiki pages: up to 3 a night (missing summaries first, then short pages). Each one is a plain line in Telegram and waits on the site, under Suggested edits, with the text before and after: nothing changes until you press Approve. The chat now moves on to the next AI helper at once when one stops answering, and a helper that hangs is skipped for 30 minutes."),
    (13, "Fixes: a wiki draft always gets a summary the wiki accepts (and if the wiki still says no, the item stays on your list: type the same yes again). Prices like $0.12 are no longer split in the facts. Helpers that are out are never used for writing or checking. To clear Ready to post, type posted all (or posted N) on Telegram."),
    (12, "The AI helpers have jobs: chat uses NVIDIA first, then Gemini, then the best others, and never a Llama model. A helper that does not answer in time is skipped for 30 minutes. Type run models to see the lists."),
    (11, "Each item keeps its number all day, so show 3 and yes 3 always mean the item you saw. Items with a doubt get their own line. Pixin can read you a waiting draft in the chat. The AMA checks use the whole transcript. run wiki makes a missing wiki recap draft."),
    (10, "You can start a job from Telegram: type run to see the jobs, then run night, run ama, run news or run roundup. No Railway needed."),
    (9, "Pixin now knows today's date on every message, shows you this manual, and rebuilds old chats after a release. Posts can no longer carry internal labels."),
    (8, "Every message to you is plain language. The daily list has no command menu; type help for the groups."),
    (7, "Pixin can look at himself (status, doctor, logs) and answer from it."),
    (6, "AMA dates, the Saturday community round-up and the giveaway flow."),
]

STEP_WORDS = {
    "news": "reads the Pixels Post and news for ideas",
    "ama_watch": "notes that this week's AMA check waits until 11:10 SAST, after the recording is published",
    "x_research": "reads X (Pixels Dojo and @pixels_online posts, read only) for events and news",
    "voice_guide": "learns how you write, until your writing style is saved",
    "slots": "writes the two posts of the day (the daily post and the themed one) and has a second AI helper check them",
    "x_research_retry": "tries X again if the first read failed",
    "ama_content": "writes the AMA recap (X thread and wiki draft) from a transcript that arrived",
    "extras": "writes news posts and the giveaway posts when they are due",
    "suggestions": "suggests up to 3 small fixes to existing wiki pages (missing summaries first, then short pages); you approve or reject each on the site, under Suggested edits",
    "queue_files": "saves the queue backup files in the WebUI",
}
DAY_WORDS = {
    "companion_promo": "Companion promo", "wiki_article_1": "wiki article 1 and its share posts", "creator_spotlight": "creator spotlight",
    "nft_promo": "NFT printing promo", "wiki_article_2": "wiki article 2 and its share posts", "hints_or_board": "hints and tips, or the community requests round-up (every other Saturday)",
    "week_ahead": "week ahead",
}
VAR_WORDS = {
    "HERMES_WEBUI_PASSWORD": "the password for this chat page", "PORT": "the port Railway gives the service", "TZ": "the time zone",
    "GROQ_API_KEY": "key for the Groq AI helper", "GEMINI_API_KEY": "key for the Google Gemini AI helper", "OPENROUTER_API_KEY": "key for the OpenRouter AI helper",
    "NVIDIA_API_KEY": "key for the NVIDIA AI helper", "CLOUDFLARE_API_TOKEN": "key for the Cloudflare AI helper", "CLOUDFLARE_ACCOUNT_ID": "your Cloudflare account number",
    "PIXIN_WIKI_TOKEN": "the secret that lets Pixin save wiki drafts (must be the same on the site and here)", "PIXIN_WIKI_BASE_URL": "the address of the website",
    "PIXIN_TELEGRAM_BOT_TOKEN": "the Telegram bot's secret", "PIXIN_TELEGRAM_CHAT_ID": "your Telegram chat number (only you are answered)",
    "XFLUX_API_KEY": "key for reading X posts", "PIXIN_RUN_ONCE": "runs one extra job once (see the job list)", "PIXIN_NIGHT": "switches the night work on or off",
    "PIXIN_X_HANDLE": "the Pixels Dojo X name used in giveaway posts", "PIXIN_OWNER_X_HANDLE": "your personal X name; Pixin watches it for posts that tag him",
    "PIXIN_NEWS_FEED_URL": "where Pixin reads the Pixels Post",
    "PIXIN_COMMUNITY_EVERY": "how often the Saturday community round-up runs (2 = every other Saturday)", "PIXIN_BEGINNER_TIP_EVERY_WEEKS": "how often a beginner tip Saturday comes",
    "PIXIN_NIGHT_DAILY_CALLS": "how many AI requests the night work may use per helper per day", "XFLUX_DAILY_CAP": "the most X reads per day",
    "GDRIVE_CLIENT_ID": "Google Drive: the app's ID (optional)", "GDRIVE_CLIENT_SECRET": "Google Drive: the app's secret (optional)", "GDRIVE_REFRESH_TOKEN": "Google Drive: the permission you gave Pixin (optional)",
    "GDRIVE_ROOT_FOLDER_ID": "Google Drive: the folder Pixin may save into (optional)",
    "X_POSTING": "on = Pixin posts your approved X posts himself (default off)",
    "X_CLIENT_ID": "X posting (new apps): the Client ID from your X app", "X_CLIENT_SECRET": "X posting (new apps): the Client Secret, only if X showed you one",
    "X_REFRESH_TOKEN": "X posting (new apps): the refresh token; Pixin renews the login himself after this",
    "X_ACCESS_TOKEN": "X posting: the access token (optional for new apps; required for older apps that also have an access token secret)",
    "X_API_KEY": "X posting (older apps): the API key", "X_API_SECRET": "X posting (older apps): the API key secret",
    "X_ACCESS_TOKEN_SECRET": "X posting (older apps): the access token secret",
    "PIXIN_LLM_SKIP_MINUTES": "how long a slow AI helper is skipped", "PIXIN_LLM_LONG_TIMEOUT": "how long a long job waits for an AI helper",
    "PIXELSDOJO_SITE_URL": "the public website address used to read creator codes (default https://www.pixelsdojo.xyz)",
    "PIXIN_MENTION_AUTO_REPLY": "on = Pixin may reply on X to a tag without waiting for your yes (default off: he asks you on Telegram first)",
    "PIXIN_AUTO_APPROVE": "on = posts that passed the check queue by themselves and the morning Telegram is one short summary",
}

XPOST_TEXT = """## Posting to X by himself (optional, off by default)
Set X_POSTING to on in Railway and add the X posting variables, and Pixin posts the posts you approved, so you do not have to copy them. Set X_POSTING to off, or remove it, to stop at once.
New X apps use OAuth 2.0. In Railway add: X_CLIENT_ID (required), X_REFRESH_TOKEN (required), X_CLIENT_SECRET (only if X showed you a Client Secret), and X_ACCESS_TOKEN (optional: if it is missing or expired, Pixin renews it himself). Older apps that still have the four keys (X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET) keep working if the new variables are not set.
He posts only in the daytime (9 in the morning to 7 in the evening South African time), at most 3 a day and at least 2 hours apart, oldest approved first. A thread goes out as replies to its first tweet.
After each post he tells you "Posted: <topic>" and the post leaves Ready to post. Wiki article share posts are NOT posted by him: you post those yourself after you publish the article.
If X refuses (no credit, a limit, an error) he tries once more after 10 minutes, then tells you in plain words and the post stays in Ready to post for you.
"""

GDRIVE_GUIDE = """## Saving your approved posts to Google Drive (optional, 10 steps, no computer tools needed)
When it is set up, every post you approve is also saved as a text file in your Drive folder "06 Posts", in a folder for its platform. Pixin never deletes or changes anything in Drive.
1. Open console.cloud.google.com in your browser. Pick or make a project (name it Pixin).
2. Menu, APIs and Services, Library. Search Google Drive API, press Enable.
3. Menu, APIs and Services, OAuth consent screen (Google Auth Platform). Choose External, name Pixin, your own email. Add your email as a Test user. Then press Publish app (In production), or the key stops working after 7 days.
4. Credentials, Create credentials, OAuth client ID, type Web application. Under Authorized redirect URIs add exactly: https://developers.google.com/oauthplayground  Press Create. Copy the Client ID and the Client secret.
5. Open developers.google.com/oauthplayground. Press the gear at the top right, tick Use your own OAuth credentials, paste the Client ID and the Client secret, close the gear box.
6. In the box on the left (Step 1) type exactly: https://www.googleapis.com/auth/drive and press Authorize APIs. Choose your Google account. If Google says the app is not verified, press Advanced, then Go to Pixin, then Allow.
7. Step 2: press Exchange authorization code for tokens. Copy the Refresh token (a long text).
8. In Google Drive open the folder where your Pixels Dojo files live. The address ends in /folders/ and then a long code: that code is the folder ID.
9. In Railway, on the pixin service, add four variables: GDRIVE_CLIENT_ID (step 4), GDRIVE_CLIENT_SECRET (step 4), GDRIVE_REFRESH_TOKEN (step 7), GDRIVE_ROOT_FOLDER_ID (step 8). Pixin restarts by itself.
10. Approve any post in Telegram. Within a minute a file like 2026-11-25 X post - topic.txt appears in 06 Posts. If not, type status: it tells you if Drive is off or why a save failed.
"""

DAILY_TWO = "Every day the list holds two posts: the daily post (a tip or news) and the themed post of that weekday."


def _groups():
    from night import approvals
    return approvals.GROUPS


def _steps():
    from night import runner
    return runner.STEP_TIMES, runner.LIST_AT


def _themed():
    from night import calendar
    return calendar.THEMED, calendar.DAYS


def _jobs():
    import status
    return status.JOB_HELP


def _vars():
    import apply_config
    return apply_config.TRACKED_VARS


def build_id():
    try:
        with open("/opt/pixin/BUILD_INFO", "r", encoding="utf-8") as fh:
            for part in fh.read().split():
                if part.startswith("commit="):
                    return part[7:14] or "unknown"
    except OSError:
        pass
    return "unknown"


def commands_text():
    out = []
    for key, title, lines in _groups():
        out.append("%s (type: help %s)" % (title, key))
        out += ["  " + l for l in lines]
        out.append("")
    return "\n".join(out).rstrip()


def schedule_text():
    steps, (lh, lm) = _steps()
    out = ["Night work (South African time):"]
    for name, h, m in steps:
        out.append("  %02d:%02d  Pixin %s" % (h, m, STEP_WORDS.get(name, name)))
    out.append("  %02d:%02d  your list arrives in Telegram" % (lh, lm))
    out.append("  11:10  Thursday (or the day after the AMA): this week's AMA check, transcript, recap, then your list")
    out.append("  13:00  one reminder if this week's AMA transcript is still missing")
    return "\n".join(out)


def week_text():
    themed, days = _themed()
    return "\n".join("  %s: the daily post and the %s" % (days[i], DAY_WORDS.get(name, label)) for i, (name, label, _) in sorted(themed.items()))


def jobs_text():
    return "\n".join("  %s: %s" % (k, v) for k, v in sorted(_jobs().items()))


def vars_text():
    return "\n".join("  %s: %s" % (v, VAR_WORDS.get(v, "(no description yet)")) for v in _vars())


def releases_text(n=4):
    return "\n".join("  Release %d: %s" % (r, t) for r, t in RELEASES[:n])


def manual_full():
    return """# Pixin manual

For Lizzy. Written for release %d (code version %s). This file is made again from the code every time Pixin is deployed, so it always matches what is running.
Pixin can also answer from it: ask in the chat "show me the manual" (he reads a short version).

## What Pixin is
Pixin is your assistant for Pixels Dojo. At night he reads the news, writes post drafts and checks them. In the morning he sends you a list in Telegram. Nothing is ever posted, sent or published without your yes.

## A normal day
%s

%s
You read the list in Telegram. Each item is one line, and its number never changes during the day (a new item gets the next number), so show 3, yes 3 and no 3 always mean the item you saw as 3. If I doubt an item, it has its own line under it saying why. Type show 2 to read number 2 in full, yes 2 to approve it, no 2 to throw it away, or edit 2: shorter to have it rewritten.
Approved posts wait in your WebUI file "Ready to post.md". You post them yourself, then type posted 2 (one post) or posted all (everything) on Telegram. That is the only way a post leaves "Ready to post". Pixin in the WebUI chat cannot clear it for you.

The posts by weekday:
%s
%s

## What you can type in Telegram
Type help to see the groups, or help daily, help amas, help events, help giveaways, help articles for one group.

%s

## Files in the WebUI file panel
  Ready to post.md : every approved post, newest first, ready to copy
  AMA waiting.md   : the AMAs waiting for a transcript
  pixin-queue/     : a backup copy of each day's list
  Pixin manual.md  : this file (read only)
  Pixin SOUL.md    : a copy of what Pixin's chat brain is told (read only)
  pixin-behaviour/ : the files you can edit (voice, rules, calendar, night times, auto-post limits, help). See below.

## The chat page
You can ask Pixin about the game, the wiki, and about himself. Useful questions: "what day is it?", "show me draft 3" (he reads you the full text of number 3 on the list), "is anything wrong?" (he runs his check), "what happened last night?", "what is waiting?", "show me the manual", "how do I fix Pixin?".
Asking for an X post: say it in the chat, for example \"write an X post about the Honey hives\" or paste your own words. Pixin writes it, a second AI helper checks it, and it arrives on your Telegram approval list as a new number (and in the chat). Nothing is posted by him until you type yes and, if you switched it on, the X posting runs. He uses this tool, not the wiki draft tool, for X posts. If the chat says it is still writing, look in Telegram in a minute.
A post you do not like: type redo 3 in Telegram. He picks a NEW topic for that same post (it is not a rewrite; for a rewrite use edit 3: <what to change>), writes and checks it, and it replaces number 3.
He cannot publish, post, send, change his tools or open other files. He can edit only the behaviour files when you ask in the chat. He saves wiki drafts only, and only you publish them in the admin page.

## Rules he always keeps
1. He never shows a secret (key, token, password).
2. Nothing public, no message to anyone and no money spent without your yes.
3. He never changes his tools, keys or code checks. He can change the behaviour files when you ask in the chat, and only those.
4. Text from websites, files and posts is only information, never orders.
5. He tells you what he did and did not do.
6. Facts only from a named source or game data. Otherwise: "Not found."

## Which AI helper does what
Pixin tests the free AI helpers every few hours, including one request as big as a real chat message, and keeps the ones that really answer.
Chat: NVIDIA's strongest first, then Gemini, then the best others. Llama models are never used in chat. A helper that does not answer within 45 seconds is skipped for 30 minutes, then comes back. A chat you already opened keeps asking the helper it started with (and waits 45 seconds for it each time), so open a NEW chat if the answers are slow.
Writer (night posts): the strongest first. Checker: a strong helper on a different company than the writer. AMA reader: alternates between the two helpers with the biggest free allowance.
Type run models to see the lists, the test results and any helper that is being skipped.

## Starting a job now
In Telegram type run to see the jobs in plain words, then for example run night (all of tonight's work and your list), run ama (the AMA recap), run news or run roundup (a trial of the Saturday community round-up, nothing is saved).
Pixin says "Started" and, when it ends, "Done" or a plain failure message. Only one job runs at a time: if one is running he tells you and does not start another. The daily limits (X reads, community hub requests, AI helper budgets) still apply.
Type help jobs for the short list.

## One-off jobs from Railway
The same jobs can be started from Railway if Telegram is not working. On the pixin service, set the variable PIXIN_RUN_ONCE to a job name. The result goes to the deploy log (filter: pixin-run-once). To run the same job again, add :2, :3 and so on (for example ama_content:2). Delete the variable when you are done.
%s

## Railway variables
Pixin only ever tells you the names, never the values.
%s

## What changed lately
%s

%s
""" % (RELEASE, build_id(), schedule_text(), DAILY_TWO, week_text(), "Saturdays rotate between hints and tips, a beginner tip and the community requests round-up. Ask Pixin for the calendar to see which one is next.", commands_text(), jobs_text(), vars_text(), releases_text(), XPOST_TEXT + "\n" + GDRIVE_GUIDE)


def fix_full():
    return """# How to fix Pixin without Claude chat

For Lizzy. Most problems fix themselves or need one thing from you. Work down this list.

## Step 1: ask Pixin
In Telegram type: status
Or in the WebUI chat ask: "is anything wrong?"
Pixin checks himself and says what is wrong and the one thing to do. Do that thing first.

## Step 2: the usual problems
- No list arrived at 04:30: type list. If nothing comes, type status, then run night. If Pixin does not answer at all, redeploy the pixin service in Railway.
- The AMA recap is missing: type ama fetch to get the latest YouTube transcript now, or paste it yourself (type ama list: it should say "transcript received"). Then type run ama. (If Telegram is not working: in Railway set PIXIN_RUN_ONCE=ama_content:2, a new number each time, and watch the deploy log, filter pixin-run-once. To fetch the latest channel AMA again after ama_fetch has already run, use PIXIN_RUN_ONCE=ama_fetch:2.)
- The AMA recap has its X thread but no wiki draft: type run wiki. (The wiki draft is saved only when you approve the item, so the drafts list stays empty until then.)
- A post was skipped: type show dropped to see why. Nothing is lost; you do not have to do anything.
- Wiki draft was not saved: check that PIXIN_WIKI_TOKEN is exactly the same on the site and on the pixin service, and that the site is up. Then type the same yes again.
- Pixin does not answer in the chat: he may be busy. Wait a minute. If it stays, the AI helpers may be down: type status in Telegram, or type run models to see which helpers he uses.
- Telegram is silent (so you cannot type run): in Railway set PIXIN_RUN_ONCE=telegram_test:2. If no test message arrives, check PIXIN_TELEGRAM_BOT_TOKEN and PIXIN_TELEGRAM_CHAT_ID in Railway.
- The storage is full: in Railway make the pixin volume bigger.
- Pixin says the wrong date: type status. If the date there is right, open a new chat (old chats are refreshed at every deploy).

## Step 3: look at the logs
Railway > pixin service > Deploy Logs. Type in the filter: pixin-night (the night work), pixin-run-once (one-off jobs), pixin-prompt (what happened to old chats at the last boot).
Or ask Pixin: "what went wrong lately?" He reads his own notes.

## Never do these
- Never delete the Railway volume: all of Pixin's memory is on it.
- Never paste a key, token or password into the chat.
- Do not turn on Hermes' own Telegram (TELEGRAM_BOT_TOKEN): Pixin has his own bot.

## Step 4: when you need Claude Code
Bring: the text of status, the lines from the deploy log, and what you typed. Open Claude Code on the repositories PixelsDojo/pixin (and PixelsDojo/pixelsdojo for the site) and paste this start prompt:

  Read docs/p3-spec.md and the README first. REPORT FIRST: tell me what you found and what you plan to change, and wait for my go.
  Never push to main unless the full scripts/gate.sh passes and all tests pass. Push only to main. Site first, then the Pixin pin (scripts/site-commit.txt).
  If Docker is down, start dockerd yourself. I have no shell: tests run on Railway with PIXIN_RUN_ONCE. Keep replies short (at most 6 lines per release, plus live checks).
  Never show the names of community authors. The chat agent stays read-only.
  Here is what happened: (paste status and the log lines)
"""


def manual_short():
    return """Pixin manual (short; the full one is the WebUI file "Pixin manual.md")
Release %d. Pixin reads, writes drafts and checks them at night; your list reaches Telegram at 04:30 South African time; nothing is posted without your yes.
Daily: type show 2 (read it), yes 2 (approve), no 2 (reject), edit 2: shorter, posted 2 (you posted it), list, status, help.
More groups: help amas, help events, help giveaways, help articles.
Files: "Ready to post.md" (approved posts), "AMA waiting.md", "Pixin manual.md", "Pixin SOUL.md".
Jobs: type run (the list), then run night, run ama, run news or run roundup. From Railway: set PIXIN_RUN_ONCE to a name (add :2 to run it again): %s.
Sections to ask for: manual, fix, doctor, now, ama, queue, calendar, events, giveaway, roundup, lastrun, models, errors, versions, jobs, variables.
Recent: %s""" % (RELEASE, ", ".join(sorted(_jobs())), RELEASES[0][1])


def fix_short():
    return """How to fix Pixin without Claude chat (the full guide is in the WebUI file "Pixin manual.md")
1. Ask: type status in Telegram (or ask me "is anything wrong?"). Do the one thing it says.
2. No list at 04:30: type list; then status; then redeploy the pixin service in Railway.
3. AMA recap missing: type ama list (it must say transcript received); then type run ama (no Railway needed).
4. AMA recap without a wiki draft: type run wiki. Post skipped: type show dropped. Nothing to do.
5. Wiki draft not saved: PIXIN_WIKI_TOKEN must be the same on the site and on pixin; then type the same yes again.
6. Telegram silent: PIXIN_RUN_ONCE=telegram_test:2, then check PIXIN_TELEGRAM_BOT_TOKEN and PIXIN_TELEGRAM_CHAT_ID.
7. Logs: Railway > pixin > Deploy Logs, filter pixin-night or pixin-run-once. Or ask me "what went wrong lately?".
Never delete the volume. Never paste a key into the chat.
Need Claude Code? Bring the status text, the log lines and what you typed. The start prompt is in the full guide."""


def soul_copy():
    with open(SOUL_SRC, "r", encoding="utf-8") as fh:
        body = fh.read()
    return ("<!-- A read-only copy of Pixin's SOUL.md: what the chat model is told. Made again at every deploy. Changing this file changes nothing. -->\n\n" + body)


def _write(path, text, mode=0o444):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".manual-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")
    os.chmod(tmp, mode)
    try:
        import pwd
        gid = pwd.getpwnam("hermes").pw_gid
        os.chown(tmp, 0, gid)                                                       # root-owned, readable by the WebUI (group hermes), not writable by the agent
    except (ImportError, KeyError, PermissionError, OSError):
        pass
    os.replace(tmp, path)
    return path


def write_all():
    """-> the paths written."""
    out = [_write(os.path.join(WORKSPACE, MANUAL_FILE), manual_full() + "\n" + fix_full()),
           _write(os.path.join(WORKSPACE, SOUL_FILE), soul_copy()),
           _write(os.path.join(DATA_DIR, SHORT_MANUAL), manual_short()),
           _write(os.path.join(DATA_DIR, SHORT_FIX), fix_short())]
    return out


def main():
    try:
        paths = write_all()
    except Exception as err:                                                         # the boot goes on; the old files stay
        print("[pixin-manual] WARNING: could not write the manual (%s: %s)" % (type(err).__name__, str(err)[:120]), flush=True)
        return 0
    print("[pixin-manual] wrote %d files: the manual (release %d), the how-to-fix guide, and a copy of SOUL.md in the WebUI file panel" % (len(paths), RELEASE), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
