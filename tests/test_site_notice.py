import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from backend.v3 import site_notice


class SiteNoticeTest(unittest.TestCase):
    def test_active_before_expiry(self):
        with mock.patch.dict(os.environ, {"SIDERAL_NOTICE_UNTIL": "2026-12-05T19:00:00Z"}):
            data = site_notice.snapshot(datetime(2026, 12, 5, 18, 59, tzinfo=timezone.utc))
        self.assertTrue(data["active"])
        self.assertIn("3.1.23 Patch Nowcasting", data["message"])
        self.assertIn("3.1.53", data["message"])

    def test_expires_at_absolute_time(self):
        with mock.patch.dict(os.environ, {"SIDERAL_NOTICE_UNTIL": "2026-12-05T19:00:00Z"}):
            data = site_notice.snapshot(datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc))
            js = site_notice.script(datetime(2026, 12, 5, 19, 1, tzinfo=timezone.utc))
        self.assertEqual(data, {"active": False})
        self.assertTrue(js.startswith(b"/*"))

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {"SIDERAL_NOTICE_ENABLED": "0", "SIDERAL_NOTICE_UNTIL": "2099-01-01T00:00:00Z"}):
            self.assertFalse(site_notice.snapshot()["active"])


if __name__ == "__main__":
    unittest.main()
