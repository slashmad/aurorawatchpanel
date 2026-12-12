"""Sealed SDO days become verified videos; their frames go only after that."""
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import sdo_timelapse as st

NOW = datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc)


class SdoTimelapseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        images = root / "images"
        for name, value in (("IMAGE_ROOT", images), ("VIDEO_ROOT", root / "suvi-timelapse"),
                            ("STATE_PATH", images / ".sdo_hv_state.json")):
            patcher = mock.patch.object(st, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.frames = images / "SDO_211"
        self.frames.mkdir(parents=True)
        (images / "SDO_BATCH" / "193" / "2014").mkdir(parents=True)
        (images / "Synoptic").mkdir()
        self.videos = {}            # path -> frame count of the fake videos
        self.encoded = []

    def state(self, ymd):
        st.STATE_PATH.write_text(json.dumps({"daily.backfill_ymd": ymd}), encoding="utf-8")

    def day(self, ymd, n):
        for i in range(n):
            (self.frames / f"SDO_211_{ymd}T{i // 60:02d}{i % 60:02d}00Z.jpg").write_bytes(b"x" * 10)

    def fake_video(self, ymd, frames):
        v = st.video_path("SDO_211", ymd)
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_bytes(b"old")
        self.videos[v] = frames

    def count(self, video):
        frames = self.videos.get(video)
        if frames is None:
            raise subprocess.CalledProcessError(1, "ffprobe", stderr=b"moov atom not found")
        return frames

    def encode(self, channel, day, target):
        self.encoded.append(day)
        target.write_bytes(b"new")
        self.videos[target] = len(list(self.frames.glob(f"{channel}_{day}T*Z.jpg")))

    def run_pass(self, failed=None, clock=lambda: 1000.0):
        with mock.patch.object(st, "count_frames", self.count), mock.patch.object(st, "encode", self.encode):
            return st.run_once({} if failed is None else failed, now=NOW, clock=clock)

    def test_a_day_is_sealed_once_the_daily_backfill_of_the_next_day_ran(self):
        self.state("20261212")
        self.assertEqual(st.sealed_before(NOW), "20261212")
        self.state("20261211")                      # today's backfill still running
        self.assertEqual(st.sealed_before(NOW), "20261211")

    def test_old_days_are_sealed_even_without_a_backfill_record(self):
        self.assertEqual(st.sealed_before(NOW), "20261209")
        self.state("20261101")
        self.assertEqual(st.sealed_before(NOW), "20261209")

    def test_a_sealed_day_becomes_a_video_and_its_frames_go(self):
        self.state("20261212")
        self.day("20261211", 5)
        (self.frames / "SDO_211_20261211T235900Z_thumb.jpg").write_bytes(b"t")
        self.day("20261212", 3)                     # today: still collecting
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(self.encoded, ["20261211"])
        self.assertEqual(st.video_path("SDO_211", "20261211").read_bytes(), b"new")
        self.assertEqual(sorted(p.name[8:16] for p in self.frames.iterdir()), ["20261212"] * 3)
        self.assertFalse(any((st.VIDEO_ROOT / ".tmp").iterdir()))

    def test_a_day_is_not_archived_while_its_backfill_may_still_add_frames(self):
        self.state("20261211")
        self.day("20261211", 5)
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(len(list(self.frames.iterdir())), 5)

    def test_a_complete_video_is_kept_and_only_the_frames_go(self):
        self.state("20261212")
        self.day("20261128", 4)
        self.fake_video("20261128", 4)
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(self.encoded, [])
        self.assertEqual(st.video_path("SDO_211", "20261128").read_bytes(), b"old")
        self.assertEqual(list(self.frames.iterdir()), [])

    def test_a_short_or_broken_video_is_replaced_from_the_frames(self):
        self.state("20261212")
        self.day("20261128", 6)
        self.fake_video("20261128", 2)
        self.day("20260831", 3)
        v = st.video_path("SDO_211", "20260831")
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_bytes(b"truncated")                 # ffprobe cannot read it
        self.assertEqual(self.run_pass(), 2)
        self.assertEqual(self.encoded, ["20260831", "20261128"])
        self.assertEqual(v.read_bytes(), b"new")
        self.assertEqual(list(self.frames.iterdir()), [])

    def test_frames_stay_when_the_new_video_is_short_and_the_day_waits_before_a_retry(self):
        self.state("20261212")
        self.day("20261128", 6)
        self.fake_video("20261128", 2)

        def short(channel, day, target):
            target.write_bytes(b"bad")
            self.videos[target] = 5

        failed = {}
        with mock.patch.object(st, "count_frames", self.count), mock.patch.object(st, "encode", short):
            self.assertEqual(st.run_once(failed, now=NOW, clock=lambda: 1000.0), 0)
        self.assertEqual(len(list(self.frames.iterdir())), 6)
        self.assertEqual(st.video_path("SDO_211", "20261128").read_bytes(), b"old")
        self.assertIn(("SDO_211", "20261128"), failed)
        self.assertEqual(self.run_pass(failed, clock=lambda: 1000.0 + 3600), 0)       # too soon
        self.assertEqual(self.encoded, [])
        self.assertEqual(self.run_pass(failed, clock=lambda: 1000.0 + 25 * 3600), 1)  # retried
        self.assertEqual(failed, {})

    def test_an_encoder_error_keeps_the_frames(self):
        self.state("20261212")
        self.day("20261128", 2)

        def broken(channel, day, target):
            target.write_bytes(b"partial")
            raise subprocess.CalledProcessError(1, "ffmpeg", stderr=b"No such file")

        with mock.patch.object(st, "count_frames", self.count), mock.patch.object(st, "encode", broken):
            self.assertEqual(st.run_once({}, now=NOW), 0)
        self.assertEqual(len(list(self.frames.iterdir())), 2)
        self.assertFalse(st.video_path("SDO_211", "20261128").exists())
        self.assertFalse((st.VIDEO_ROOT / ".tmp" / "SDO_211_20261128.mp4").exists())

    def test_only_sdo_channel_folders_are_archived(self):
        self.assertEqual(st.channels(), ["SDO_211"])


@unittest.skipUnless(subprocess.run(["which", "ffmpeg"], capture_output=True).returncode == 0, "needs ffmpeg")
class RealFfmpegTest(unittest.TestCase):
    def test_encode_and_count_with_the_real_tools(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(st, "IMAGE_ROOT", Path(tmp) / "images"), \
                mock.patch.object(st, "VIDEO_ROOT", Path(tmp) / "videos"):
            ch = st.IMAGE_ROOT / "SDO_211"
            ch.mkdir(parents=True)
            for i in range(7):
                Image.new("RGB", (64, 64), (i * 30, 0, 0)).save(ch / f"SDO_211_20261128T00{i:02d}00Z.jpg")
            Image.new("RGB", (64, 64)).save(ch / "SDO_211_20261128T010000Z_thumb.jpg")
            target = Path(tmp) / "out.mp4"
            st.encode("SDO_211", "20261128", target)
            self.assertEqual(st.count_frames(target), 7)


if __name__ == "__main__":
    unittest.main()
