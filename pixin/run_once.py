#!/usr/bin/env python3
"""Run one of Pixin's on-demand jobs ONCE at boot, from a Railway variable, with the full result in the deploy log.

For when there is no shell (the WebUI terminal is off by design). Set the variable PIXIN_RUN_ONCE on the Pixin service:

  voice_check        the voice check on the model Pixin uses now (about 10-20 free-tier calls)
  voice_check_all    the voice check on the primary and every fallback model
  coverage           the wiki coverage map: reads the wiki through the door, saves ONE draft ("Pixin: wiki coverage map")
  transcript_test    can this server fetch a YouTube transcript? tries three ways on the AMA video and prints what each saw
  night_now / news / catchup / ama_wiki / ama_fetch / xflux_test / tracker / queue / voice_guide / telegram_test / ready_check / ama_check / events_check / giveaway_check / community_test / community_roundup_check / archive_backlog   the night engine's one-off jobs (see pixin/night_job.py). ama_fetch targets the latest channel AMA; after it has run once, use ama_fetch:2.
  archive_backlog:YYYY-MM-DD   archive pending drafts and approved/queued posts from before that South African day (backup first; never runs unless this variable is set)
  chain              which models Pixin answers with and WHY every other provider is out (no calls at all)
  probe              test again, now, the providers that are not in the chain (backoff timers ignored; daily budgets apply)

Railway redeploys when a variable changes; at that boot the job runs once, every output line is printed to the deploy log
with the prefix "[pixin-run-once]", and a marker file (PIXIN_DATA_DIR/run-once.json) is written BEFORE the job starts. The same
value never runs twice in a row (a restart, a redeploy or a crash mid-job all see the marker). To run it again, change the
value: add anything after a colon, e.g. voice_check:2, voice_check:3 ... To switch it off, delete the variable.

The last line says PASSED, FAILED (a real answer broke a rule) or INCOMPLETE (some questions could not be asked, e.g. a provider limit;
that is not a failure: run it again later with a new value).
Safety is the jobs' own: the voice check asks only the models Pixin already uses (an OpenRouter model must end in ":free"),
stops at PIXIN_VOICE_DAILY_CALLS calls per provider per UTC day (default 24, counted in the same on-volume ledger as the probe)
and PIXIN_VOICE_MAX_CALLS per run; the coverage job only reads and saves one draft, and waits out the door's rate limit.
Nothing here can publish. This script never prints a secret and never stops the container from starting.
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
DATA_DIR = os.environ.get("PIXIN_DATA_DIR", os.path.join(HERMES_HOME, "pixin"))
MARKER = os.path.join(DATA_DIR, "run-once.json")
PY = os.environ.get("PIXIN_PYTHON", "/opt/hermes/.venv/bin/python")
PREFIX = "[pixin-run-once] "
JOB_TIMEOUT = 20 * 60
JOB_TIMEOUTS = {"ama_content": 60 * 60, "ama_fetch": 60 * 60, "night_now": 45 * 60}            # an AMA recap is 10 to 20 model calls on free models: 20 minutes stopped it before it finished (nothing was sent)

JOBS = {
    "voice_check": [[os.path.join(HERE, "voice_check.py")]],
    "voice_check_all": [[os.path.join(HERE, "voice_check.py"), "--all"]],
    "coverage": [[os.path.join(HERE, "wiki_coverage.py"), "--save"]],
    # can this server get a YouTube transcript? (the AMA video named in PIXIN_TRANSCRIPT_VIDEO, default the owner's); nothing is saved
    "transcript_test": [[os.path.join(HERE, "transcript_test.py")]],
    # the night engine (P3a-1): see pixin/night_job.py
    "night_now": [[os.path.join(HERE, "night_job.py"), "night_now"]],
    "news": [[os.path.join(HERE, "night_job.py"), "news"]],
    "catchup": [[os.path.join(HERE, "night_job.py"), "catchup"]],
    "ama_wiki": [[os.path.join(HERE, "night_job.py"), "ama_wiki"]],
    "xflux_test": [[os.path.join(HERE, "night_job.py"), "xflux_test"]],
    "tracker": [[os.path.join(HERE, "night_job.py"), "tracker"]],
    "queue": [[os.path.join(HERE, "night_job.py"), "queue"]],
    "voice_guide": [[os.path.join(HERE, "night_job.py"), "voice_guide"]],
    "telegram_test": [[os.path.join(HERE, "night_job.py"), "telegram_test"]],
    "ready_check": [[os.path.join(HERE, "night_job.py"), "ready_check"]],
    "ama_check": [[os.path.join(HERE, "night_job.py"), "ama_check"]],
    "ama_content": [[os.path.join(HERE, "night_job.py"), "ama_content"]],
    "ama_fetch": [[os.path.join(HERE, "night_job.py"), "ama_fetch"]],
    "creators_check": [[os.path.join(HERE, "night_job.py"), "creators_check"]],
    "events_check": [[os.path.join(HERE, "night_job.py"), "events_check"]],
    "giveaway_check": [[os.path.join(HERE, "night_job.py"), "giveaway_check"]],
    "community_test": [[os.path.join(HERE, "night_job.py"), "community_test"]],
    "community_roundup_check": [[os.path.join(HERE, "night_job.py"), "community_roundup_check"]],
    "archive_backlog": [[os.path.join(HERE, "night_job.py"), "archive_backlog"]],
    # no calls at all: which models Pixin uses and WHY every other provider is out
    "chain": [[os.path.join(HERE, "chain_report.py")]],
    # test again, now, the providers that are not in the chain (their backoff timers are ignored; daily budgets still apply);
    # the config follows within a minute (the probe service applies it), then the chain is printed
    "probe": [[os.path.join(HERE, "probe_models.py"), "--retry-missing"], [os.path.join(HERE, "chain_report.py")]],
}


def parse(raw):
    """'voice_check:2' -> ('voice_check', None). Unknown -> (None, why). Empty -> (None, None)."""
    value = (raw or "").strip().strip("\"'").strip()
    if not value:
        return None, None
    base = value.split(":", 1)[0].strip().lower()
    if base in JOBS:
        return base, None
    return None, "PIXIN_RUN_ONCE is '%s', which is not a job. Use one of: %s (add ':2', ':3' ... to run the same job again)." % (
        value[:40], ", ".join(sorted(JOBS)))


def next_value(value):
    """The value to suggest for running the same job again: voice_check -> voice_check:2 -> voice_check:3.
    A cutoff date is kept: archive_backlog:2026-12-27 -> archive_backlog:2026-12-27:2."""
    parts = str(value).split(":")
    if len(parts) >= 2 and len(parts[1].strip()) == 10 and parts[1].strip()[4] == "-" and parts[1].strip()[7] == "-":
        if len(parts) >= 3 and parts[-1].strip().isdigit():
            parts[-1] = str(int(parts[-1].strip()) + 1)
            return ":".join(parts)
        return str(value) + ":2"
    base, _, tail = str(value).partition(":")
    return "%s:%d" % (base, int(tail) + 1 if tail.strip().isdigit() else 2)


def read_marker(path=None):
    try:
        with open(path or MARKER, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_marker(data, path=None):
    path = path or MARKER
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def say(line):
    print(PREFIX + line, flush=True)
    try:
        from night import logfile
        logfile.write("run-once", line)                 # also on the volume (rotated), so Pixin can read what a one-off job said
    except Exception:
        pass


def run_job(job, timeout=None):
    """Runs the job's command(s) one after the other, prints every output line with the prefix, returns (exit code, last lines).
    The exit code is the first non-zero one, else 0."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    last, result = [], 0
    timeout = timeout or JOB_TIMEOUTS.get(job, JOB_TIMEOUT)
    deadline = time.time() + timeout
    for args in JOBS[job]:
        try:
            proc = subprocess.Popen([PY] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        except OSError as err:
            say("could not start the job: %s" % err)
            return 127, last
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                say("  " + line)
                last.append(line)
                last = last[-6:]
                if time.time() > deadline:
                    proc.kill()
                    say("stopped: the job ran for more than %d minutes" % (timeout // 60))
                    return 124, last
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            return 124, last
        if code and not result:
            result = code
    return result, last


def main(env=None, runner=run_job, marker_path=None, now=time.time):
    env = os.environ if env is None else env
    raw = (env.get("PIXIN_RUN_ONCE") or "").strip()
    job, problem = parse(raw)
    if problem:
        say(problem)
        return 0
    if not job:
        return 0                                    # not set: say nothing, do nothing
    value = raw.strip("\"'").strip()
    prev = read_marker(marker_path)
    if prev and prev.get("value") == value:
        say("PIXIN_RUN_ONCE=%s already ran at %s (%s). Not running it again. To run it again, change the value (for example %s)." % (
            value, prev.get("started"), prev.get("status"), next_value(value)))
        return 0
    started = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now()))
    # the marker is written BEFORE the job: a crash or a restart in the middle cannot start it a second time
    write_marker({"value": value, "job": job, "started": started, "status": "started"}, marker_path)
    say("===== START %s (PIXIN_RUN_ONCE=%s) at %s =====" % (job, value, started))
    code, last = runner(job)
    status = "finished OK" if code == 0 else ("INCOMPLETE (some questions could not be asked; nothing broke a rule)" if code == 3 else "FAILED (exit %s)" % code)
    write_marker({"value": value, "job": job, "started": started, "finished": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now())),
                  "status": status, "exit": code}, marker_path)
    say("===== END %s: %s =====" % (job, status))
    say("RESULT: %s %s" % (job, "PASSED" if code == 0 else ("INCOMPLETE" if code == 3 else "FAILED")))
    say("Done. This value will not run again until it is changed (for example to %s)." % next_value(value))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # never stop the container from starting
        print(PREFIX + "run-once failed: %s" % type(err).__name__, flush=True)
        sys.exit(0)
