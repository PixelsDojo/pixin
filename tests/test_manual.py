"""The manual and the how-to-fix guide: generated from the code (so they cannot drift), written as read-only files in the WebUI file panel, and readable in the chat through
pixin_status (sections manual and fix)."""
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
import apply_config  # noqa: E402
import manual  # noqa: E402
import status  # noqa: E402
from night import approvals, calendar, runner, telegram  # noqa: E402

BANNED = ("not in the facts", "checker", "item dropped", "Traceback", "snapshot", "payload", "ledger")


class NoDrift(unittest.TestCase):
    def test_every_command_in_the_code_is_in_the_help_groups_and_so_in_the_manual(self):
        cmds = manual.commands_text()
        full = manual.manual_full()
        for root in ("yes", "no", "edit", "show", "note", "basic", "giveaway", "winner", "runnerup", "voice", "posted", "list", "status", "help", "ama list", "ama date", "ama done", "ama skip",
                     "ama redo", "event list", "event time", "event skip", "share", "article redo", "handle", "transcript"):
            self.assertRegex(cmds, r"(?m)(^|\s)%s\b" % re.escape(root), root)
            self.assertIn(root, full)
        for word in re.findall(r"\(([a-z|]+)\)", telegram.COMMAND.pattern):                               # (yes|y|no|n|...) the parsed command words
            for w in word.split("|"):
                if len(w) > 2 and w not in ("runner", "ups"):
                    self.assertTrue(re.search(r"(^|\s)%s\b" % w, cmds) or w in ("runner-?ups?",), w)

    def test_every_night_step_every_weekday_every_job_and_every_variable_is_described(self):
        for name, h, m in runner.STEP_TIMES:
            self.assertIn(name, manual.STEP_WORDS, "describe night step " + name)
            self.assertIn("%02d:%02d" % (h, m), manual.schedule_text())
        self.assertIn("%02d:%02d" % runner.LIST_AT, manual.schedule_text())
        for i, (name, label, link) in calendar.THEMED.items():
            self.assertIn(name, manual.DAY_WORDS, "describe the weekday post " + name)
            self.assertIn(calendar.DAYS[i] + ":", manual.week_text())
        for job in status.JOB_HELP:
            self.assertIn("  %s: " % job, manual.manual_full())
        for var in apply_config.TRACKED_VARS:
            self.assertIn(var, manual.VAR_WORDS, "describe the variable " + var)
            self.assertIn("  %s: " % var, manual.manual_full())
        self.assertNotIn("(no description yet)", manual.vars_text())

    def test_the_release_number_and_its_plain_line_are_kept_in_step(self):
        self.assertEqual(manual.RELEASE, manual.RELEASES[0][0])
        nums = [r for r, _ in manual.RELEASES]
        self.assertEqual(nums, sorted(nums, reverse=True))
        self.assertEqual(len(set(nums)), len(nums))
        self.assertIn("Written for release %d" % manual.RELEASE, manual.manual_full())
        for _, line in manual.RELEASES:
            for bad in BANNED:
                self.assertNotIn(bad, line)

    def test_the_text_is_plain_and_the_fix_guide_has_its_steps_and_the_start_prompt(self):
        text = manual.manual_full() + manual.fix_full()
        for bad in BANNED:
            self.assertNotIn(bad, text)
        for want in ("Step 1: ask Pixin", "Step 2: the usual problems", "Step 3: look at the logs", "Never delete the Railway volume", "Step 4: when you need Claude Code",
                     "If chat is slow or doesn't answer: start a new chat. Old chats keep the model they started with.", "REPORT FIRST", "Never push to main unless the full scripts/gate.sh passes", "Push only to main", "PIXIN_RUN_ONCE=ama_content:2", "show dropped", "pixin-night"):
            self.assertIn(want, text)
        self.assertIn("never shows a secret", text)

    def test_the_short_guide_says_to_start_a_new_chat(self):
        self.assertIn("If chat is slow or doesn't answer: start a new chat. Old chats keep the model they started with.", manual.fix_short())

    def test_the_short_texts_fit_the_status_tool(self):
        self.assertLess(len(manual.manual_short()), 3000)
        self.assertLess(len(manual.fix_short()), 3000)
        for j in ("ama_content", "night_now", "telegram_test"):
            self.assertIn(j, manual.manual_short())


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (manual.WORKSPACE, manual.DATA_DIR, os.environ.get("PIXIN_DATA_DIR"))
        manual.WORKSPACE = os.path.join(self.tmp, "workspace")
        manual.DATA_DIR = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_DATA_DIR"] = manual.DATA_DIR

    def tearDown(self):
        manual.WORKSPACE, manual.DATA_DIR, env = self.old
        if env is None:
            os.environ.pop("PIXIN_DATA_DIR", None)
        else:
            os.environ["PIXIN_DATA_DIR"] = env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_files_are_written_read_only_and_the_soul_copy_is_the_real_soul(self):
        paths = manual.write_all()
        self.assertEqual(len(paths), 4)
        for p in paths:
            self.assertEqual(os.stat(p).st_mode & 0o222, 0, p)                                              # nobody can write: read-only
        with open(os.path.join(manual.WORKSPACE, "Pixin SOUL.md")) as fh:
            copy = fh.read()
        with open(os.path.join(ROOT, "pixin", "SOUL.md")) as fh:
            soul = fh.read()
        self.assertTrue(copy.endswith(soul))
        self.assertIn("read-only copy", copy.split("\n")[0])
        with open(os.path.join(manual.WORKSPACE, "Pixin manual.md")) as fh:
            full = fh.read()
        self.assertIn("# Pixin manual", full)
        self.assertIn("# How to fix Pixin without Claude chat", full)

    def test_it_can_run_again_over_its_own_read_only_files(self):
        manual.write_all()
        self.assertEqual(len(manual.write_all()), 4)

    def test_pixin_status_reads_the_short_manual_and_the_short_guide(self):
        manual.write_all()
        out = status.section("manual")
        self.assertTrue(out.startswith("[Now: "))
        self.assertIn("Pixin manual (short", out)
        self.assertIn("help amas", out)
        out = status.section("fix")
        self.assertIn("How to fix Pixin without Claude chat", out)
        self.assertIn("type status", out)
        self.assertNotIn("(shortened", out)
        for name in ("manual", "fix"):
            self.assertIn(name, status.SECTIONS)

    def test_before_the_first_boot_the_sections_say_so(self):
        out = status.section("manual")
        self.assertIn("not there yet", out)
        self.assertIn("not there yet", status.section("fix"))

    def test_main_never_stops_the_boot(self):
        manual.WORKSPACE = "/proc/not-writable/x"
        self.assertEqual(manual.main(), 0)


if __name__ == "__main__":
    unittest.main()
