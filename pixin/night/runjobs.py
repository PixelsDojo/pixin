"""'run <job>' in Telegram: start one of Pixin's jobs now, the same job PIXIN_RUN_ONCE starts at a redeploy, but without Railway.

  run            the jobs, in plain words
  run night      starts one (the plain word, or the job's own name)

One job at a time: while one runs (started here, started by Railway's PIXIN_RUN_ONCE, or a night step still working) a second is refused with a plain sentence.
The job is the same program the one-off runner starts (night_job.py ... through run_once.run_job: same time limits, output in the deploy log with the prefix
[pixin-run-once] and in the one-off log file), so every daily cap (xflux reads, hub requests, AI helper budgets) is enforced by the job itself exactly as before.
Pixin answers "Started ..." at once and sends "Done ..." (or a plain failure message) when the job ends. Nothing here publishes anything. Standard library only."""
import json
import os
import threading
import time

from . import calendar, words

HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR") or os.path.join(HERMES_HOME, "pixin")
STATE_FILE = "telegram-job.json"

# (word, job, what it does in plain words, how long it takes, kind). Every job of run_once.JOBS is here (a test checks).
CATALOG = [
    ("night", "night_now", "all of tonight's work now, then your list", "10 to 40 minutes", "main"),
    ("ama", "ama_content", "the AMA recap (X thread and wiki draft) from the transcript you sent, then your list", "10 to 40 minutes", "main"),
    ("amafetch", "ama_fetch", "finds the latest Pixels YouTube AMA, fetches its transcript, and drafts the recap", "10 to 40 minutes", "main"),
    ("news", "news", "reads the Pixels Post for news and events", "a minute", "main"),
    ("catchup", "catchup", "drafts recent Pixels Post issues that were seen before posting was on, skipping anything already posted", "a few minutes", "main"),
    ("wiki", "ama_wiki", "makes the wiki draft that an AMA recap is missing (when the recap only has its X thread)", "a few minutes", "main"),
    ("roundup", "community_roundup_check", "a trial of the Saturday community round-up: shows what it would feature, saves and posts nothing (uses the hub's daily limit)", "a minute", "main"),
    ("voice", "voice_guide", "studies the Pixels Dojo X posts and drafts your writing style (uses X reads)", "a few minutes", "main"),
    ("events", "events_check", "a trial: which events I can read from the Pixels Post right now (nothing saved or sent)", "a minute", "check"),
    ("giveaway", "giveaway_check", "shows how the giveaway stands", "a few seconds", "check"),
    ("creators", "creators_check", "reads the creators' X posts and shows the best one (uses X reads)", "a minute", "check"),
    ("amas", "ama_check", "can I read the Pixels YouTube channel, which videos look like AMAs, what is waiting", "a minute", "check"),
    ("hub", "community_test", "can I read the community hub? (one test request, uses the hub's daily limit)", "a minute", "check"),
    ("xflux", "xflux_test", "three test reads of X: two timelines and a search (uses 3 of the daily X reads)", "a minute", "check"),
    ("telegram", "telegram_test", "sends you one test message", "a few seconds", "check"),
    ("files", "ready_check", "why the file area in the WebUI may look empty", "a few seconds", "check"),
    ("notebook", "tracker", "shows what my notebook holds", "a few seconds", "check"),
    ("queue", "queue", "shows today's list as it would be sent, without sending it", "a few seconds", "check"),
    ("models", "chain", "which AI helpers I use and why the others are out (no requests are made)", "a few seconds", "check"),
    ("probe", "probe", "tests the AI helpers that are not in use now", "a few minutes", "check"),
    ("coverage", "coverage", "reads the whole wiki and saves one draft: the wiki coverage map", "a few minutes", "check"),
    ("transcript", "transcript_test", "can this server get a YouTube transcript? (saves nothing)", "a minute", "check"),
    ("voicecheck", "voice_check", "asks my AI helper the 7 voice questions and shows the answers in the deploy log (uses free requests)", "a few minutes", "check"),
    ("voicecheckall", "voice_check_all", "the same for every AI helper I can use", "10 minutes", "check"),
    ("archive", "archive_backlog", "archives old drafts and queued posts from before a cutoff date, after a backup", "a few seconds", "check"),
]
BY_WORD = {w: (w, j, d, t, k) for w, j, d, t, k in CATALOG}
BY_JOB = {j: (w, j, d, t, k) for w, j, d, t, k in CATALOG}
MARKER_STALE_S = 75 * 60                 # a one-off job that says "started" for longer than this is not running any more (its own limit is 60 minutes)


def lookup(text):
    """'night' or 'night_now' (any case, spaces, dashes) -> the catalog row, or None."""
    t = "".join(ch for ch in str(text or "").lower() if ch.isalnum() or ch == "_").replace("_", "")
    for w, j, d, tm, k in CATALOG:
        if t in (w, j.replace("_", "")):
            return (w, j, d, tm, k)
    return None


def list_text(today=None):
    """'run' alone: the jobs in plain words (the day greeting first)."""
    head = [words.greeting(today or calendar.day_str(calendar.now_sast()))]
    head.append("Here is what I can start now. Type run and the word, for example: run night")
    out = head + ["", "Your usual ones:"]
    out += ["  run %s - %s" % (w, d) for w, j, d, t, k in CATALOG if k == "main"]
    out += ["", "Checks and extras:"]
    out += ["  run %s - %s" % (w, d) for w, j, d, t, k in CATALOG if k == "check"]
    out += ["", "Only one job runs at a time. I tell you when it starts and when it is done.", "Type help for all commands."]
    return "\n".join(out)


def _ago(seconds):
    m = int(seconds // 60)
    return "less than a minute" if m < 1 else ("%d minute%s" % (m, "" if m == 1 else "s"))


class JobRunner:
    """Starts jobs from Telegram. send(text) sends a message to the owner; run_fn(job) -> (exit code, last output lines) runs one job to its end;
    engine_busy() -> the name of a night step that is working right now, or '' (the engine sets it). thread=False runs the job in the caller (tests)."""

    def __init__(self, send, run_fn=None, marker_fn=None, engine_busy=None, now=time.time, thread=True, state_path=None, day_fn=None, log=None):
        self.send, self.now, self.thread = send, now, thread
        self.run_fn = run_fn or self._default_run
        self.marker_fn = marker_fn or self._default_marker
        self.engine_busy = engine_busy or (lambda: "")
        self.state_path = state_path or os.path.join(DATA_DIR, STATE_FILE)
        self.day_fn = day_fn or (lambda: calendar.day_str(calendar.now_sast()))
        self.log = log or (lambda m: None)
        self._lock = threading.Lock()
        self.current = None                                   # (word, job, started) while a job runs

    # ---- the pieces that touch the real world (replaced in tests) ----
    @staticmethod
    def _default_run(job):
        import run_once
        run_once.say("===== START %s (started from Telegram) =====" % job)
        code, last = run_once.run_job(job)
        run_once.say("===== END %s (started from Telegram): exit %s =====" % (job, code))
        return code, last

    @staticmethod
    def _default_marker():
        try:
            import run_once
            return run_once.read_marker()
        except Exception:
            return None

    def busy(self):
        return self.current is not None

    def _railway_job(self):
        """A PIXIN_RUN_ONCE job that Railway started and that has not ended: (job, age in seconds) or None."""
        m = self.marker_fn() or {}
        if m.get("status") != "started":
            return None
        try:
            started = time.mktime(time.strptime(str(m.get("started", "")).replace(" UTC", ""), "%Y-%m-%d %H:%M:%S")) - time.timezone
        except ValueError:
            return None
        age = self.now() - started
        return (m.get("job") or "a job", age) if 0 <= age < MARKER_STALE_S else None

    def _write_state(self, data):
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            with open(self.state_path + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(self.state_path + ".tmp", self.state_path)
        except OSError:
            pass

    # ---- the command ----
    def handle(self, rest):
        """The reply to 'run' / 'run <word>'."""
        rest = (rest or "").strip()
        if not rest:
            return list_text(self.day_fn())
        row = lookup(rest)
        if not row:
            return "I do not know a job called \"%s\". Type run to see the list." % rest[:30]
        word, job, desc, took, kind = row
        with self._lock:
            if self.current:
                cw, cj, started = self.current
                return "I am already busy with \"%s\" (started %s ago). Only one job runs at a time, so I did not start \"%s\". I will tell you when it is done." % (
                    BY_WORD[cw][2][:70], _ago(self.now() - started), word)
            step = self.engine_busy()
            if step:
                return "Tonight's work is running right now, so I did not start \"%s\". Try again in a few minutes." % word
            rj = self._railway_job()
            if rj:
                return "A job started from Railway (%s) is still running (%s). Only one job runs at a time, so I did not start \"%s\". Try again when it is done." % (rj[0], _ago(rj[1]), word)
            self.current = (word, job, self.now())
        started = self.now()
        self._write_state({"job": job, "word": word, "started": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(started)), "status": "started"})
        self.log("run %s: started from Telegram (%s)" % (word, job))
        try:
            self.send("Started: %s. It takes about %s. I will tell you when it is done." % (desc, took))       # sent HERE, before the job can end, so "Started" always comes first
        except Exception as err:
            self.log("run %s: could not send the start message: %s" % (word, type(err).__name__))
        if self.thread:
            threading.Thread(target=self._work, args=(word, job, started), daemon=True).start()
        else:
            self._work(word, job, started)
        return ""                                             # nothing more to say now: the end message comes when the job ends

    def _work(self, word, job, started):
        try:
            code, last = self.run_fn(job)
        except Exception as err:                              # whatever happens, the lock is freed and she is told
            self.log("run %s: crashed: %s %s" % (word, type(err).__name__, str(err)[:120]))
            code, last = 1, []
        took = self.now() - started
        with self._lock:
            self.current = None
        self._write_state({"job": job, "word": word, "started": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(started)),
                           "finished": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(self.now())), "status": "finished OK" if code == 0 else "failed (exit %s)" % code})
        self.log("run %s: ended with exit %s after %d s" % (word, code, took))
        try:
            self.send(self.done_text(word, code, last, took))
        except Exception as err:
            self.log("run %s: could not send the end message: %s" % (word, type(err).__name__))

    def done_text(self, word, code, last, took):
        desc = BY_WORD[word][2].split(" (")[0]
        where = "The details are in the Railway deploy log (filter: pixin-run-once)."
        if code == 0:
            if word in ("night", "ama"):
                return "Done ✅ %s. Type list to see what is waiting for you. %s" % (desc[0].upper() + desc[1:], where)
            return "Done ✅ %s. %s" % (desc[0].upper() + desc[1:], where)
        text = " ".join(last or []).lower()
        if "cap" in text and ("daily" in text or "used up" in text or "reached" in text):
            return "I stopped \"%s\": today's limit for it is used up. You do not need to do anything. Try again tomorrow." % word
        if code == 124:
            mins = max(1, int(took // 60))
            return "I stopped \"%s\" because it took too long (more than %d minute%s). Nothing was lost. You do not need to do anything. To try again, type: run %s" % (word, mins, "" if mins == 1 else "s", word)
        if code == 3:
            return "\"%s\" finished, but some of it could not be done (an AI helper was busy). You do not need to do anything. To try again later, type: run %s" % (word, word)
        return "\"%s\" did not work this time. You do not need to do anything yet. To try again, type: run %s. If it keeps happening, type status. %s" % (word, word, where)
