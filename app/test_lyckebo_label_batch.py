"""Older Lyckebo frames are labelled once, in place, from their saved time."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from PIL import Image

_ROOT = tempfile.TemporaryDirectory()
os.environ.setdefault("IMAGE_ROOT", _ROOT.name)    # the fetcher module creates folders on import
import fetch_images_lyckebo as ly  # noqa: E402
import lyckebo_label_batch as batch  # noqa: E402


def ts(*args):
    return datetime(*args, tzinfo=timezone.utc).timestamp()


class LabelBatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(ly, "BASE_DIR", Path(tmp.name) / "lyckebocam")
        patcher.start()
        self.addCleanup(patcher.stop)

    def frame(self, stamp, mtime):
        day = ly.BASE_DIR / stamp[:4] / stamp[4:6] / stamp[6:8]
        (day / "thumbs").mkdir(parents=True, exist_ok=True)
        path = day / f"Lyckebo_{stamp}Z.jpg"
        Image.new("RGB", (2400, 1600), (255, 255, 255)).save(path, quality=90)
        Image.new("RGB", (320, 213), (255, 255, 255)).save(day / "thumbs" / path.name)
        os.utime(path, (mtime, mtime))
        return path

    def test_only_full_frames_named_before_the_cutoff_are_listed(self):
        a = self.frame("20261211T150834", ts(2026, 12, 11, 14, 5))
        self.frame("20261212T133834", ts(2026, 12, 12, 12, 35))     # labelled by the fetcher
        self.assertEqual(batch.frames("20261212T133834"), [(a, "20261211T150834")])

    def test_the_saved_time_is_used_unless_it_is_far_from_the_camera_name(self):
        near = self.frame("20261211T150834", ts(2026, 12, 11, 14, 4, 50))
        self.assertEqual(ly.label_for(batch.label_time(near, "20261211T150834")), "Lyckebo  2026-12-11 15:04 CET")
        late = self.frame("20260320T221500", ts(2026, 3, 22, 9, 0))  # fetched two days later
        self.assertEqual(ly.label_for(batch.label_time(late, "20260320T221500")), "Lyckebo  2026-03-20 22:15 CET")

    def test_a_frame_is_labelled_in_place_once_and_keeps_its_time(self):
        mtime = ts(2026, 12, 11, 14, 4, 50)
        path = self.frame("20261211T150834", mtime)
        self.assertTrue(batch.label_one(path, "20261211T150834"))
        self.assertEqual(path.stat().st_mtime, mtime)
        with Image.open(path) as im:
            self.assertEqual(im.info.get("comment"), batch.MARK)
            self.assertLess(min(im.crop((0, 1500, 900, 1600)).convert("L").getextrema()), 60)
        with Image.open(path.parent / "thumbs" / path.name) as th:
            self.assertLess(min(th.convert("L").getextrema()), 120)      # thumb made from the label
        before = path.read_bytes()
        self.assertFalse(batch.label_one(path, "20261211T150834"))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [path.name, "thumbs"])

    def test_without_apply_nothing_changes(self):
        path = self.frame("20261211T150834", ts(2026, 12, 11, 14, 5))
        before = path.read_bytes()
        self.assertEqual(batch.main(["--before", "20261212T000000"]), 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(batch.main(["--before", "20261212T000000", "--apply"]), 0)
        self.assertNotEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
