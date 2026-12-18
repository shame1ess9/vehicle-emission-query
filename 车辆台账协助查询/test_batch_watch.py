"""自动看护 batch_watch 的单元测试（不启动真实子进程，不访问网络）。"""
import unittest
from unittest.mock import patch

import batch_watch


class BatchWatchTests(unittest.TestCase):
    def test_night_wait_handles_service_hours(self):
        import time
        self.assertGreater(batch_watch.night_wait(time.strptime("2026-12-18 21:00", "%Y-%m-%d %H:%M")), 0)
        self.assertGreater(batch_watch.night_wait(time.strptime("2026-12-18 02:00", "%Y-%m-%d %H:%M")), 0)
        self.assertEqual(batch_watch.night_wait(time.strptime("2026-12-18 12:00", "%Y-%m-%d %H:%M")), 0)
        self.assertEqual(batch_watch.night_wait(time.strptime("2026-12-18 07:00", "%Y-%m-%d %H:%M")), 0)

    def test_exits_when_already_complete(self):
        with patch.object(batch_watch, "read_progress", return_value=(3, 3, 0, 0)), \
             patch.object(batch_watch, "night_wait", return_value=0), \
             patch.object(batch_watch.subprocess, "call") as call:
            rc = batch_watch.main(["in.xlsx", "out.xlsx"])
        self.assertEqual(rc, 0)
        call.assert_not_called()

    def test_restarts_after_progress_until_done(self):
        progress = [(3, 0, 0, 3), (3, 1, 2, 0), (3, 3, 0, 0)]
        with patch.object(batch_watch, "read_progress", side_effect=progress), \
             patch.object(batch_watch, "night_wait", return_value=0), \
             patch.object(batch_watch.subprocess, "call", return_value=0) as call, \
             patch.object(batch_watch.time, "sleep") as sleep:
            rc = batch_watch.main(["in.xlsx", "out.xlsx"])
        self.assertEqual(rc, 0)
        self.assertEqual(call.call_count, 1)
        sleep.assert_called_once()

    def test_config_error_is_not_restarted(self):
        with patch.object(batch_watch, "read_progress", side_effect=[(3, 0, 0, 3), (3, 0, 0, 3)]), \
             patch.object(batch_watch, "night_wait", return_value=0), \
             patch.object(batch_watch.subprocess, "call", return_value=2) as call:
            rc = batch_watch.main(["in.xlsx", "out.xlsx"])
        self.assertEqual(rc, 2)
        self.assertEqual(call.call_count, 1)

    def test_stops_after_max_stalled(self):
        with patch.object(batch_watch, "read_progress", side_effect=[(3, 0, 0, 3), (3, 0, 0, 3)]), \
             patch.object(batch_watch, "night_wait", return_value=0), \
             patch.object(batch_watch.subprocess, "call", return_value=1), \
             patch.object(batch_watch.time, "sleep"):
            rc = batch_watch.main(["in.xlsx", "out.xlsx", "--max-stalled", "1"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
