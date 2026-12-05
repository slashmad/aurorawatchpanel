"""The SDO timelapse waits for the daily backfill, so it never deletes frames still being filled."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import fetch_timelapse as tl


class WaitForBackfillTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / ".sdo_hv_state.json"
        patcher = mock.patch.object(tl, "STATE_PATH", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, ymd):
        self.state.write_text(json.dumps({"daily.backfill_ymd": ymd}))

    def test_done_only_after_the_next_day_run(self):
        today = date(2026, 12, 5)
        yesterday = date(2026, 12, 4)
        self.write("20261204")                      # the run that filled 3 Dec
        self.assertFalse(tl.daily_backfill_done(yesterday, today))
        self.write("20261205")
        self.assertTrue(tl.daily_backfill_done(yesterday, today))
        self.write("20261201")
        self.assertTrue(tl.daily_backfill_done(date(2026, 11, 28), today))   # older day: no wait
        self.state.unlink()
        self.assertTrue(tl.daily_backfill_done(yesterday, today))            # no state: no wait

    def test_waits_until_the_backfill_finishes_or_the_limit(self):
        sleeps = []
        ticks = iter(range(0, 10 ** 6, 300))
        with mock.patch.object(tl, "daily_backfill_done", side_effect=[False, False, False, False, True]):
            self.assertTrue(tl.wait_for_daily_backfill(date(2026, 12, 4), sleep=sleeps.append,
                                                       clock=lambda: next(ticks)))
        self.assertEqual(sleeps, [tl.WAIT_POLL_SECONDS] * 3)
        # Never finished: give up after WAIT_HOURS and make the videos anyway.
        ticks = iter(range(0, 10 ** 6, 1800))
        with mock.patch.object(tl, "daily_backfill_done", return_value=False), \
             mock.patch.object(tl, "WAIT_HOURS", 1):
            self.assertFalse(tl.wait_for_daily_backfill(date(2026, 12, 4), sleep=lambda s: None,
                                                        clock=lambda: next(ticks)))

if __name__ == "__main__":
    unittest.main()
