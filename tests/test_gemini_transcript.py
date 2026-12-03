"""Gemini is not called, even when a key is set. The transcript helper refuses before any network call."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import fake_gemini  # noqa: E402
import gemini_transcript as gt  # noqa: E402

VIDEO = "https://www.youtube.com/watch?v=ETJkFMB490E"


class GeminiOff(unittest.TestCase):
    def setUp(self):
        self.srv, self.st = fake_gemini.make(0)
        os.environ["GEMINI_API_KEY"] = fake_gemini.KEY

    def tearDown(self):
        self.srv.server_close()
        os.environ.pop("GEMINI_API_KEY", None)

    def test_transcribe_refuses_and_makes_no_call(self):
        with self.assertRaises(gt.TranscribeError) as cm:
            gt.transcribe(VIDEO, key=fake_gemini.KEY, log=lambda m: None, sleep=lambda s: None)
        self.assertEqual(cm.exception.kind, "disabled")
        self.assertIn("not used", str(cm.exception).lower())
        self.assertNotIn(fake_gemini.KEY, str(cm.exception))
        self.assertEqual(self.st["calls"], [])


if __name__ == "__main__":
    unittest.main()
