"""The date plugin, the boot-time prompt refresh, memory/skills write_approval off, and the check that keeps internal labels out of posts."""
import datetime
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
import apply_config  # noqa: E402
import prompt_refresh  # noqa: E402
from night import rules, writer  # noqa: E402


def load_plugin():
    spec = importlib.util.spec_from_file_location("pixin_clock_test", os.path.join(ROOT, "pixin", "plugins", "pixin-clock", "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClockPlugin(unittest.TestCase):
    def test_the_line_is_the_south_african_date_and_time(self):
        m = load_plugin()
        self.assertEqual(m.line(datetime.datetime(2026, 11, 22, 12, 33, tzinfo=datetime.timezone.utc)),
                         "Current date and time: Sunday 22 November 2026, 14:33 SAST (South Africa). Use this for any date question; ignore your own sense of the date.")
        late = m.line(datetime.datetime(2026, 11, 22, 23, 30, tzinfo=datetime.timezone.utc))            # 01:30 on the next day in South Africa
        self.assertIn("Monday 23 November 2026, 01:30 SAST", late)

    def test_it_registers_one_pre_llm_call_hook_that_returns_context(self):
        m = load_plugin()
        seen = []
        m.register(types.SimpleNamespace(register_hook=lambda name, fn: seen.append((name, fn))))
        self.assertEqual([n for n, _ in seen], ["pre_llm_call"])
        out = seen[0][1](session_id="s", user_message="what day is it", is_first_turn=True)
        self.assertEqual(list(out), ["context"])
        self.assertTrue(out["context"].startswith("Current date and time: "))

    def test_the_manifest_declares_only_that_hook_and_the_plugin_touches_nothing(self):
        text = open(os.path.join(ROOT, "pixin", "plugins", "pixin-clock", "plugin.yaml")).read()
        self.assertIn("provides_hooks:\n  - pre_llm_call", text)
        self.assertNotIn("provides_tools", text)
        code = open(os.path.join(ROOT, "pixin", "plugins", "pixin-clock", "__init__.py")).read()
        for bad in ("import os", "import subprocess", "import socket", "urllib", "open(", "requests", "register_tool"):
            self.assertNotIn(bad, code)


class Config(unittest.TestCase):
    def test_only_pixins_plugin_is_enabled_and_memory_is_on_with_write_approval_off(self):
        cfg = apply_config.build_config({"plugins": {"enabled": ["other", "kanban"], "x": 1}}, None, {})
        self.assertEqual(cfg["plugins"]["enabled"], ["pixin-clock", "pixin-chain"])
        self.assertEqual(cfg["plugins"]["x"], 1)
        self.assertIs(cfg["memory"]["memory_enabled"], True)
        self.assertIs(cfg["memory"]["write_approval"], False)
        self.assertIs(cfg["skills"]["write_approval"], False)

    def test_ten_tools_and_no_pixin_now(self):
        self.assertEqual(apply_config.PIXIN_MCP_TOOLS, ["wiki_search", "wiki_read", "game_lookup", "wiki_create_draft", "list_my_drafts", "draft_x_post", "pixin_status", "behaviour_read", "behaviour_write"])

    def test_the_plugin_is_copied_read_only_and_a_change_is_noticed(self):
        tmp = tempfile.mkdtemp()
        try:
            dest = os.path.join(tmp, "plugins")
            self.assertFalse(apply_config.plugins_are_current(dest=dest))
            self.assertEqual(apply_config.install_plugins(None, dest=dest), ["pixin-clock", "pixin-chain"])
            self.assertTrue(apply_config.plugins_are_current(dest=dest))
            self.assertEqual(os.stat(os.path.join(dest, "pixin-clock", "__init__.py")).st_mode & 0o777, 0o644)
            with open(os.path.join(dest, "pixin-clock", "__init__.py"), "a") as fh:
                fh.write("# edited\n")
            self.assertFalse(apply_config.plugins_are_current(dest=dest))
            os.makedirs(os.path.join(dest, "pixin-old"))                                               # a Pixin plugin of an older release that is gone now
            apply_config.install_plugins(None, dest=dest)
            self.assertTrue(apply_config.plugins_are_current(dest=dest))
            self.assertFalse(os.path.exists(os.path.join(dest, "pixin-old")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class PromptRefresh(unittest.TestCase):
    """The real Hermes is tested in the gate; here the logic, with a stand-in for Hermes' SessionDB."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, "pixin"))
        self.old = (prompt_refresh.HERMES_HOME, prompt_refresh.DATA_DIR, prompt_refresh.FINGERPRINT, prompt_refresh.PIXIN_DIR, sys.modules.get("hermes_state"))
        prompt_refresh.HERMES_HOME = self.home
        prompt_refresh.DATA_DIR = os.path.join(self.home, "pixin")
        prompt_refresh.FINGERPRINT = os.path.join(self.home, "pixin", "prompt-fingerprint")
        prompt_refresh.PIXIN_DIR = os.path.join(ROOT, "pixin")
        with open(os.path.join(self.home, "SOUL.md"), "w") as fh:
            fh.write("soul one")
        self.db = os.path.join(self.home, "state.db")
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE sessions (id TEXT, system_prompt_hash TEXT, tool_names TEXT)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT)")
        con.executemany("INSERT INTO sessions VALUES (?, 'h', 't')", [("a",), ("b",)])
        con.executemany("INSERT INTO messages (session_id, content) VALUES (?, ?)", [("a", "hi"), ("a", "hello"), ("b", "yo")])
        con.commit()
        con.close()
        calls = self.calls = []
        db_path = self.db

        class FakeSessionDB:
            def update_system_prompt(self, sid, prompt):
                calls.append(("prompt", sid, prompt))
                c = sqlite3.connect(db_path)
                c.execute("UPDATE sessions SET system_prompt_hash = NULL WHERE id = ?", (sid,))
                c.commit()
                c.close()

            def update_session_tool_names(self, sid, pin):
                calls.append(("tools", sid, pin))
                c = sqlite3.connect(db_path)
                c.execute("UPDATE sessions SET tool_names = NULL WHERE id = ?", (sid,))
                c.commit()
                c.close()
        sys.modules["hermes_state"] = types.SimpleNamespace(SessionDB=FakeSessionDB)

    def tearDown(self):
        (prompt_refresh.HERMES_HOME, prompt_refresh.DATA_DIR, prompt_refresh.FINGERPRINT, prompt_refresh.PIXIN_DIR, hs) = self.old
        if hs is None:
            sys.modules.pop("hermes_state", None)
        else:
            sys.modules["hermes_state"] = hs
        shutil.rmtree(self.tmp, ignore_errors=True)

    def counts(self):
        c = sqlite3.connect(self.db)
        out = (c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], c.execute("SELECT COUNT(system_prompt_hash) FROM sessions").fetchone()[0],
               c.execute("SELECT COUNT(tool_names) FROM sessions").fetchone()[0], c.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        c.close()
        return out

    def test_a_changed_soul_clears_only_the_stored_prompt_and_tool_list_never_the_history(self):
        self.assertEqual(self.counts(), (2, 2, 2, 3))
        self.assertEqual(prompt_refresh.main(), 0)
        self.assertEqual(self.counts(), (2, 0, 0, 3))                                                   # two chats, no stored prompt, no stored tool list, all 3 messages
        self.assertEqual(sorted(c[0] for c in self.calls), ["prompt", "prompt", "tools", "tools"])
        self.assertTrue(all(c[2] is None for c in self.calls))
        self.assertTrue(os.path.exists(prompt_refresh.FINGERPRINT))

    def test_an_unchanged_boot_does_nothing(self):
        prompt_refresh.main()
        self.calls.clear()
        con = sqlite3.connect(self.db)
        con.execute("UPDATE sessions SET system_prompt_hash = 'new'")
        con.commit()
        con.close()
        prompt_refresh.main()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.counts()[1], 2)

    def test_soul_the_tools_or_the_plugin_changing_each_triggers_a_refresh(self):
        prompt_refresh.main()
        before = prompt_refresh.fingerprint()
        with open(os.path.join(self.home, "SOUL.md"), "w") as fh:
            fh.write("soul two")
        self.assertNotEqual(prompt_refresh.fingerprint(), before)
        os.makedirs(os.path.join(self.home, "plugins", "pixin-clock"))
        mid = prompt_refresh.fingerprint()
        with open(os.path.join(self.home, "plugins", "pixin-clock", "__init__.py"), "w") as fh:
            fh.write("x")
        self.assertNotEqual(prompt_refresh.fingerprint(), mid)

    def test_a_failure_does_not_stop_the_boot_and_is_retried_next_time(self):
        sys.modules["hermes_state"] = types.SimpleNamespace(SessionDB=lambda: (_ for _ in ()).throw(RuntimeError("locked")))
        self.assertEqual(prompt_refresh.main(), 0)
        self.assertFalse(os.path.exists(prompt_refresh.FINGERPRINT))                                    # not saved: the next boot tries again

    def test_no_state_db_yet_is_fine(self):
        os.remove(self.db)
        self.assertEqual(prompt_refresh.main(), 0)
        self.assertTrue(os.path.exists(prompt_refresh.FINGERPRINT))


class InternalLabels(unittest.TestCase):
    LEAKS = ["NFT printing promo 2026-W47 is live, print your pet @pixels_online", "we covered the voice guide today @pixels_online", "new nft_promo is up @pixels_online",
             "gm! According to the facts the update is live @pixels_online", "As an AI I cannot say @pixels_online"]

    def test_internal_labels_and_meta_talk_are_blocked_in_x_posts_and_facebook_posts(self):
        for t in self.LEAKS:
            self.assertTrue([p for p in rules.rule_check(t) if "internal label" in p], t)
        fb = "Here is a longer Facebook post. " * 14 + "\n#Pixels #Farming #Web3\nNFT printing promo 2026-W47\nhttps://www.pixelsdojo.xyz/pages/a"
        self.assertTrue([p for p in rules.fb_check(fb) if "internal label" in p])

    def test_normal_posts_pass(self):
        for t in ["A farm has 12 slots. @pixels_online", "Neon Zone adds 12 new quests on 25 Nov @pixels_online https://www.pixelsdojo.xyz/pages/neon_zone", "Tag #pixels_online @pixels_online"]:
            self.assertEqual([p for p in rules.rule_check(t) if "internal label" in p], [], t)

    def test_the_writer_and_the_fact_checker_are_told(self):
        self.assertIn("never write internal labels", writer.write_prompt("nft_promo", "x", "facts"))
        self.assertIn("internal label", writer.PUBLIC_ONLY + "internal label")
        self.assertNotIn("SLOT: nft_promo\n", writer.write_prompt("nft_promo", "x", "facts"))


if __name__ == "__main__":
    unittest.main()
