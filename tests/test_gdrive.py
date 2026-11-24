"""Google Drive: one job (save an approved post as a .txt in <root>/06 Posts/<platform>), never deletes, skips quietly when its variables are missing."""
import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import gdrive  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals  # noqa: E402

ENV = {"GDRIVE_CLIENT_ID": "cid-0123456789", "GDRIVE_CLIENT_SECRET": "csecret-0123456789", "GDRIVE_REFRESH_TOKEN": "rtoken-0123456789", "GDRIVE_ROOT_FOLDER_ID": "ROOT123"}


class FakeDrive:
    """Records every request; folders exist only when 'made'."""
    def __init__(self, existing=None, fail_upload=False):
        self.calls, self.folders, self.files, self.fail_upload = [], dict(existing or {}), [], fail_upload

    def __call__(self, req, timeout=0):
        url, method = req.full_url, req.get_method()
        body = req.data.decode("utf-8") if req.data else ""
        self.calls.append((method, url, body))

        class R(io.BytesIO):
            def __enter__(s): return s
            def __exit__(s, *a): return False

        def ok(obj):
            return R(json.dumps(obj).encode())
        if "oauth2.googleapis.com" in url:
            return ok({"access_token": "ya29.TESTTOKEN", "expires_in": 3600})
        if method == "DELETE" or method == "PATCH":
            raise AssertionError("Drive must never delete or change anything")
        if "/upload/drive/v3/files" in url:
            if self.fail_upload:
                raise urllib.error.HTTPError(url, 403, "denied", {}, io.BytesIO(b'{"error":"denied ya29.TESTTOKEN"}'))
            self.files.append(body)
            meta = json.loads(body.split("\r\n\r\n", 1)[1].split("\r\n--", 1)[0])
            self.folders[(meta["parents"][0], meta["name"])] = "F1"
            return ok({"id": "F1"})
        if method == "GET":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["q"][0]
            for (parent, name), fid in self.folders.items():
                if "'%s' in parents" % parent in q and "name = '%s'" % name in q:
                    return ok({"files": [{"id": fid}]})
            return ok({"files": []})
        if method == "POST":
            meta = json.loads(body)
            fid = "ID-" + meta["name"].replace(" ", "")
            self.folders[(meta["parents"][0], meta["name"])] = fid
            return ok({"id": fid})
        raise AssertionError(url)


class DriveTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(gdrive.file_name("2026-11-25", "X", "Honey: 5 jars/day?"), "2026-11-25 X post - Honey 5 jars day.txt")
        self.assertTrue(len(gdrive.file_name("2026-11-25", "X", "a " * 200)) < 140)

    def test_off_without_all_four_variables(self):
        self.assertFalse(gdrive.configured({}))
        self.assertFalse(gdrive.configured(dict(ENV, GDRIVE_REFRESH_TOKEN="")))
        self.assertEqual(gdrive.missing(dict(ENV, GDRIVE_REFRESH_TOKEN="")), ["GDRIVE_REFRESH_TOKEN"])
        self.assertIsNone(gdrive.save_approved({"id": 1, "kind": "post", "text": "x", "platform": "X", "topic": "t"}, "2026-11-25", log=lambda m: None))

    def test_creates_missing_folders_under_the_root_and_uploads_once(self):
        fd = FakeDrive()
        d = gdrive.Drive(env=ENV, opener=fd, sleep=lambda s: None)
        name = d.save_post("2026-11-25", "X", "Honey", "gm @pixels_online honey post")
        self.assertEqual(name, "2026-11-25 X post - Honey.txt")
        creates = [json.loads(b) for m, u, b in fd.calls if m == "POST" and "/upload/" not in u and "oauth2" not in u]
        self.assertEqual([c["name"] for c in creates], ["06 Posts", "X"])
        self.assertEqual(creates[0]["parents"], ["ROOT123"])
        self.assertEqual(len(fd.files), 1)
        self.assertIn("gm @pixels_online honey post", fd.files[0])
        d.save_post("2026-11-25", "X", "Honey", "again")                      # same name: not uploaded twice, nothing overwritten
        self.assertEqual(len(fd.files), 1)

    def test_existing_folders_are_reused_not_duplicated(self):
        fd = FakeDrive({("ROOT123", "06 Posts"): "P1", ("P1", "Facebook"): "FB1"})
        gdrive.Drive(env=ENV, opener=fd, sleep=lambda s: None).save_post("2026-11-25", "Facebook", "Round-up", "text")
        self.assertFalse([1 for m, u, b in fd.calls if m == "POST" and "/upload/" not in u and "oauth2" not in u])
        self.assertIn('"parents": ["FB1"]', fd.files[0])

    def test_a_failure_is_reported_in_plain_words_and_never_leaks_a_token(self):
        logs = []
        fd = FakeDrive(fail_upload=True)
        old = dict(os.environ)
        os.environ.update(ENV)
        try:
            r = gdrive.save_approved({"id": 5, "kind": "post", "text": "x", "platform": "X", "topic": "t"}, "2026-11-25", log=logs.append, drive=gdrive.Drive(env=ENV, opener=fd, sleep=lambda s: None))
        finally:
            os.environ.clear(); os.environ.update(old)
        self.assertIsNone(r)
        self.assertTrue(logs and "could not save" in logs[0])
        self.assertNotIn("ya29", " ".join(logs))


class ApprovalSaves(T.Env):
    def test_approving_saves_to_drive_in_the_background_only_when_set_up(self):
        calls = []
        orig = gdrive.save_approved
        gdrive.save_approved = lambda *a, **k: calls.append(a[0]["id"])
        try:
            iid = self.store.add_item("2026-11-25", "daily", "post", "X", "Honey", "gm @pixels_online honey")
            self.store.number_items("2026-11-25"); self.store.put("list_day", "2026-11-25")
            a = approvals.Approvals(self.store, self.door, day_fn=lambda: "2026-11-25")
            a.handle("yes 1")                                                # Drive not set up: nothing starts
            self.assertEqual(calls, [])
            iid2 = self.store.add_item("2026-11-25", "hints", "post", "X", "Bees", "gm @pixels_online bees")
            self.store.number_items("2026-11-25")
            os.environ.update(ENV)
            a.handle("yes 2")
            import time
            for _ in range(50):
                if calls:
                    break
                time.sleep(0.05)
            self.assertEqual(calls, [iid2])
        finally:
            gdrive.save_approved = orig


if __name__ == "__main__":
    unittest.main()
