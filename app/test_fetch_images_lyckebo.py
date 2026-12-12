"""Lyckebo frames get a burned-in local date and time from the web server's upload time."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest import mock

from PIL import Image

_ROOT = tempfile.TemporaryDirectory()
os.environ["IMAGE_ROOT"] = _ROOT.name          # the module creates its folders on import
import fetch_images_lyckebo as ly  # noqa: E402

# The camera's own name for the frame uploaded at 10:49:46 UTC on 12 Dec 2026.
NAMED = ly.parse_dt_from_filename("26-12-12_11-53-34_9999.JPG")


class CaptureTimeTest(unittest.TestCase):
    def test_the_server_upload_time_wins_over_the_fast_camera_clock(self):
        t = ly.capture_time("Sat, 12 Dec 2026 10:49:46 GMT", NAMED)
        self.assertEqual(t, datetime(2026, 12, 12, 10, 49, 46, tzinfo=timezone.utc))
        self.assertEqual(ly.label_for(t), "Lyckebo  2026-12-12 11:49 CET")

    def test_without_a_usable_server_time_the_name_is_read_as_swedish_time(self):
        expected = datetime(2026, 12, 12, 10, 53, 34, tzinfo=timezone.utc)
        for header in (None, "", "not a date", "Sat, 12 Dec 2026 06:00:00 GMT"):   # last: hours off
            with self.subTest(header=header):
                self.assertEqual(ly.capture_time(header, NAMED), expected)

    def test_summer_frames_are_labelled_in_cest(self):
        named = ly.parse_dt_from_filename("26-07-01_22-15-02_9999.JPG")
        t = ly.capture_time("Wed, 01 Jul 2026 20:11:40 GMT", named)
        self.assertEqual(ly.label_for(t), "Lyckebo  2026-07-01 22:11 CEST")


class DownloadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(ly, "BASE_DIR", Path(tmp.name) / "lyckebocam")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_downloaded_frame_carries_the_label_in_its_lower_left_corner(self):
        raw = BytesIO()
        Image.new("RGB", (2400, 1600), (255, 255, 255)).save(raw, format="JPEG")
        response = mock.Mock(content=raw.getvalue(), headers={"Last-Modified": "Sat, 12 Dec 2026 10:49:46 GMT"})
        with mock.patch.object(ly, "http_get", return_value=response), \
                mock.patch.object(ly, "IMAGE_ROOT", ly.BASE_DIR.parent):
            self.assertTrue(ly.ensure_one(mock.Mock(), {}, NAMED, "https://example.invalid/x.JPG", "x.JPG"))
        saved = ly.out_path_for(NAMED)
        self.assertEqual(saved.name, "Lyckebo_20261212T115334Z.jpg")     # archive naming unchanged
        with Image.open(saved) as im:
            corner = im.crop((0, 1500, 900, 1600)).convert("L")
            top = im.crop((0, 0, 900, 100)).convert("L")
            self.assertLess(min(corner.getextrema()), 60)                 # dark label backdrop
            self.assertGreater(min(top.getextrema()), 200)                # rest of the frame untouched
        self.assertTrue(ly.thumb_path_for(NAMED).exists())


if __name__ == "__main__":
    unittest.main()
