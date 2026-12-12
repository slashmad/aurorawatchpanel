"""Leftover SDO frames of archived days: delete, or re-encode first when the video is short."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fetch_timelapse as tl
import sdo_archive_cleanup as cleanup


class ArchiveCleanupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in (("IMAGE_ROOT", root / "images"), ("VIDEO_ROOT", root / "suvi-timelapse")):
            patcher = mock.patch.object(tl, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.frames = tl.IMAGE_ROOT / "SDO_211"
        self.frames.mkdir(parents=True)

    def day(self, ymd, n, video=True):
        for i in range(n):
            (self.frames / "SDO_211_{}T{:02d}{:02d}00Z.jpg".format(ymd, i // 60, i % 60)).write_bytes(b"x" * 10)
        if video:
            v = cleanup.video_path("SDO_211", ymd)
            v.parent.mkdir(parents=True, exist_ok=True)
            v.write_bytes(b"old")

    def test_plan_covers_only_archived_days_before_the_limit(self):
        self.day("20261128", 5)
        self.day("20261129", 3, video=False)       # no video yet: never touched
        self.day("20261204", 2)                    # not before the limit
        (self.frames / "SDO_211_20261128T235900Z_thumb.jpg").write_bytes(b"t")
        plans = cleanup.scan_channel("SDO_211", "20261204")
        self.assertEqual([(p.day, len(p.frames), len(p.extra), p.nbytes) for p in plans], [("20261128", 5, 1, 50)])

    def test_complete_video_only_deletes_frames(self):
        self.day("20261128", 4)
        plan = cleanup.decide(cleanup.scan_channel("SDO_211", "20261204")[0], probe=lambda v: 4)
        self.assertEqual(plan.action, "delete")
        encoder = mock.Mock()
        self.assertEqual(cleanup.apply_plan(plan, probe=lambda v: 4, encoder=encoder), 4)
        encoder.assert_not_called()
        self.assertEqual(list(self.frames.iterdir()), [])
        self.assertEqual(plan.video.read_bytes(), b"old")

    def test_short_video_is_re_encoded_before_frames_go(self):
        self.day("20261128", 6)
        plan = cleanup.decide(cleanup.scan_channel("SDO_211", "20261204")[0], probe=lambda v: 2)
        self.assertEqual(plan.action, "re-encode")

        def encoder(channel, day, target):
            target.write_bytes(b"new")

        self.assertEqual(cleanup.apply_plan(plan, probe=lambda v: 6, encoder=encoder), 6)
        self.assertEqual(plan.video.read_bytes(), b"new")
        self.assertEqual(list(self.frames.iterdir()), [])

    def test_failed_or_short_re_encode_keeps_everything(self):
        self.day("20261128", 6)
        plan = cleanup.decide(cleanup.scan_channel("SDO_211", "20261204")[0], probe=lambda v: 2)

        def encoder(channel, day, target):
            target.write_bytes(b"partial")

        self.assertEqual(cleanup.apply_plan(plan, probe=lambda v: 5, encoder=encoder), 0)
        self.assertEqual(plan.video.read_bytes(), b"old")
        self.assertEqual(len(list(self.frames.iterdir())), 6)
        self.assertFalse(plan.video.with_name(plan.video.stem + ".regen.mp4").exists())
        # An unreadable stub video is rebuilt; an unreadable large one is left alone.
        stub = cleanup.decide(plan, probe=mock.Mock(side_effect=OSError("moov atom not found")))
        self.assertEqual((stub.action, stub.video_frames), ("re-encode", 0))
        plan.video.write_bytes(b"x" * cleanup.BROKEN_VIDEO_BYTES)
        plan.action = None
        big = cleanup.decide(plan, probe=mock.Mock(side_effect=OSError("no docker")))
        self.assertEqual(big.action, "skip")
        self.assertEqual(cleanup.apply_plan(big), 0)


if __name__ == "__main__":
    unittest.main()
