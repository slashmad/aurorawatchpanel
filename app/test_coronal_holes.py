"""Unit tests for the AIA 211 coronal hole pipeline (no database, no network)."""
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PIL import Image

import coronal_hole_detection as chd
import coronal_hole_swpc as swpc
import coronal_hole_tracking as trk
import fetch_images
from image_labels import draw_label, label_text

UTC = timezone.utc


def synthetic_disk(size=1024, holes=(), disk_level=120, r_ratio=0.40):
    """Grey sun on black with dark circular holes given as (x_norm, y_norm, radius_norm)."""
    img = np.zeros((size, size), np.uint8)
    c = (size - 1) / 2.0
    r = r_ratio * size
    cv2.circle(img, (int(round(c)), int(round(c))), int(round(r)), disk_level, -1)
    # Slight limb brightening ring like EUV images.
    cv2.circle(img, (int(round(c)), int(round(c))), int(round(r * 1.0136)), min(255, disk_level + 60), 3)
    for x, y, rr in holes:
        cv2.circle(img, (int(c + x * r), int(c - y * r)), int(rr * r), 25, -1)
    return img, r


class EphemerisTest(unittest.TestCase):
    def test_matches_swpc_synoptic_map_fields(self):
        # SWPC map 2026-11-27 14:00 UT: Lt 254.99, Bt 1.35, Pt 17.38
        e = chd.solar_ephemeris(datetime(2026, 11, 27, 14, 0, tzinfo=UTC))
        self.assertAlmostEqual(e["l0"], 254.99, delta=0.15)
        self.assertAlmostEqual(e["b0"], 1.35, delta=0.02)
        self.assertAlmostEqual(e["p"], 17.38, delta=0.05)
        # SWPC map 2025-12-17 04:51 UT: Lt 134.09, Bt -1.18, Pt 9.10
        e = chd.solar_ephemeris(datetime(2025, 12, 17, 4, 51, tzinfo=UTC))
        self.assertAlmostEqual(e["l0"], 134.09, delta=0.15)
        self.assertAlmostEqual(e["b0"], -1.18, delta=0.02)

    def test_carrington_rotation_matches_hmi_header(self):
        # hmi.M_720s_nrt 2026-11-28 22:00 TAI: CAR_ROT 2318, CRLN_OBS 237.41, CRLT_OBS 1.19
        e = chd.solar_ephemeris(datetime(2026, 11, 28, 21, 59, 16, tzinfo=UTC))
        self.assertEqual(e["carrington_rotation"], 2318)
        self.assertAlmostEqual(e["l0"], 237.41, delta=0.2)
        self.assertAlmostEqual(e["b0"], 1.19, delta=0.02)

    def test_semi_diameter_follows_earth_distance(self):
        jan = chd.solar_ephemeris(datetime(2026, 1, 3, tzinfo=UTC))["semi_diameter_arcsec"]
        jul = chd.solar_ephemeris(datetime(2026, 7, 4, tzinfo=UTC))["semi_diameter_arcsec"]
        self.assertAlmostEqual(jan, 975.6, delta=1.0)
        self.assertAlmostEqual(jul, 943.9, delta=1.0)


class DetectionTest(unittest.TestCase):
    when = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)

    def test_finds_holes_with_heliographic_positions(self):
        img, r = synthetic_disk(holes=[(0.0, 0.0, 0.12), (0.5, -0.3, 0.08)])
        det = chd.detect(img, self.when, use_ephemeris_radius=False)
        self.assertEqual(det.quality, "ok")
        self.assertEqual(len(det.regions), 2)
        big, small = det.regions
        self.assertAlmostEqual(det.disk.r, r, delta=3)
        self.assertLess(abs(big.lon_deg), 2.0)
        self.assertLess(abs(big.lat_deg - det.b0), 2.0)
        self.assertGreater(small.lon_deg, 20)       # west of centre
        self.assertLess(small.lat_deg, -10)         # south
        self.assertGreater(big.area_frac, small.area_frac)
        self.assertGreater(det.cm_area_frac, 0.05)
        # Central-meridian passage of the centred hole is the frame time.
        self.assertLess(abs((big.cm_passage - self.when).total_seconds()), 3 * 3600)
        self.assertEqual(big.hss_start - big.cm_passage, timedelta(days=2))

    def test_nearby_fragments_join_but_dim_specks_do_not(self):
        img, r = synthetic_disk(holes=[(-0.30, 0.0, 0.08), (-0.30, -0.19, 0.08), (0.45, 0.30, 0.08)])
        c = 511.5
        # A dim patch (about 0.55 of the disk level) right next to the eastern pair stays out.
        cv2.circle(img, (int(c - 0.30 * r), int(c + 0.35 * r)), int(0.05 * r), 66, -1)
        det = chd.detect(img, self.when, use_ephemeris_radius=False)
        self.assertEqual(len(det.regions), 2)
        pair = max(det.regions, key=lambda reg: reg.area_frac)
        self.assertLess(pair.lon_deg, 0)
        self.assertGreater(det.regions[1].lon_deg, 0)
        dim_y = int(c + 0.35 * r)
        self.assertEqual(int(det.labels[dim_y, int(c - 0.30 * r)]), 0)

    def test_quiet_disk_has_no_regions_and_dark_frame_is_flagged(self):
        img, _ = synthetic_disk()
        self.assertEqual(chd.detect(img, self.when, use_ephemeris_radius=False).regions, [])
        dark, _ = synthetic_disk(disk_level=8)
        det = chd.detect(dark, self.when, use_ephemeris_radius=False)
        self.assertEqual(det.quality, "dark")
        self.assertEqual(det.regions, [])

    def test_dim_quiet_sun_is_not_a_hole(self):
        img, r = synthetic_disk()
        c = 511.5
        cv2.circle(img, (int(c), int(c)), int(0.15 * r), 66, -1)   # ~0.55 of the disk level
        self.assertEqual(chd.detect(img, self.when, use_ephemeris_radius=False).regions, [])

    def test_magnetogram_sampling_gives_polarity_and_field(self):
        img, _ = synthetic_disk(holes=[(0.0, 0.0, 0.12), (-0.4, 0.2, 0.1)])
        det = chd.detect(img, self.when, use_ephemeris_radius=False)
        n = 512
        yy, xx = np.mgrid[0:n, 0:n]
        x = (xx - (n - 1) / 2) / 200.0
        field = np.where(x < -0.2, -6.0, 5.0).astype(np.float32)   # east hole negative, centre positive
        mag = chd.Magnetogram(data=field, timestamp=self.when, crpix1=(n + 1) / 2, crpix2=(n + 1) / 2,
                              radius_px=200.0, crota2=0.0, b0=det.b0, pixel_cm=1.0e8)
        chd.sample_magnetogram(det, mag)
        by_lon = sorted(det.regions, key=lambda r: r.lon_deg)
        self.assertEqual(by_lon[0].polarity, "-")
        self.assertEqual(by_lon[1].polarity, "+")
        self.assertAlmostEqual(by_lon[1].b_mean_g, 5.0, delta=0.6)
        self.assertGreater(by_lon[1].flux_imbalance, 0.9)

    def test_overlay_render_keeps_size(self):
        img, _ = synthetic_disk(holes=[(0.0, 0.0, 0.12)])
        det = chd.detect(img, self.when, use_ephemeris_radius=False)
        self.assertEqual(chd.render_overlay(img, det, 300).shape, (300, 300, 3))


class TrackingTest(unittest.TestCase):
    t0 = datetime(2026, 11, 24, tzinfo=UTC)

    def obs(self, key, carr, lat=0.0, area=0.02, lon=0.0):
        return trk.RegionObs(key=key, carrington_lon=carr, lat_deg=lat, lon_deg=lon, area_frac=area,
                             cm_passage=self.t0, polarity="+", b_mean_g=2.0)

    def test_regions_join_the_nearest_active_track_and_new_holes_start_tracks(self):
        first = trk.assign_regions([self.obs(1, 300.0), self.obs(2, 200.0, lat=-20)], [], self.t0, frame_id=1)
        self.assertEqual(len(first.tracks), 2)
        for i, t in enumerate(first.tracks):
            t.id = i + 1
        later = self.t0 + timedelta(hours=10)
        nxt = trk.assign_regions([self.obs(3, 301.5), self.obs(4, 100.0, lat=40)], first.tracks, later)
        assigned = {a.region_key: nxt.tracks[a.track_index] for a in nxt.assignments}
        self.assertEqual(assigned[3].id, 1)
        self.assertIsNone(assigned[4].id)            # new track
        self.assertEqual(assigned[3].last_seen, later)

    def test_fragments_share_a_track_and_stale_tracks_are_not_reused(self):
        base = trk.assign_regions([self.obs(1, 300.0, area=0.03)], [], self.t0)
        base.tracks[0].id = 9
        frag = trk.assign_regions([self.obs(2, 303.0, area=0.01), self.obs(3, 297.0, area=0.01)],
                                  base.tracks, self.t0 + timedelta(hours=2))
        self.assertTrue(all(frag.tracks[a.track_index].id == 9 for a in frag.assignments))
        late = trk.assign_regions([self.obs(4, 300.0)], base.tracks, self.t0 + timedelta(days=5))
        self.assertIsNone(late.tracks[late.assignments[0].track_index].id)

    def test_recurrence_links_the_previous_rotation(self):
        old = trk.TrackState(id=42, first_seen=self.t0 - timedelta(days=40), last_seen=self.t0 - timedelta(days=14),
                             carrington_lon=120.0, lat_deg=5.0, area_frac=0.02)
        upd = trk.assign_regions([self.obs(1, 125.0, lat=8.0)], [], self.t0, history=[old])
        self.assertEqual(upd.tracks[-1].previous_track_id, 42)

    def test_swpc_match_requires_overlapping_time_and_position(self):
        t = trk.TrackState(id=5, first_seen=self.t0, last_seen=self.t0 + timedelta(days=4),
                           carrington_lon=301.0, lat_deg=-3.0, area_frac=0.02, max_area_frac=0.025)
        self.assertIs(trk.match_swpc(-2.2, 295.7, 0.017, self.t0 + timedelta(days=3), [t]), t)
        self.assertIsNone(trk.match_swpc(-2.2, 200.0, 0.017, self.t0 + timedelta(days=3), [t]))
        self.assertIsNone(trk.match_swpc(-2.2, 295.7, 0.017, self.t0 + timedelta(days=9), [t]))


class SwpcTest(unittest.TestCase):
    def test_parse_label_variants(self):
        self.assertEqual(swpc.parse_label("14\n+/4"), (14, "+", 4))
        self.assertEqual(swpc.parse_label("15\n-4"), (15, "-", 4))
        self.assertEqual(swpc.parse_label("+/4"), (None, "+", 4))
        # OCR dropped the minus sign: the confidence survives, the polarity stays unknown.
        self.assertEqual(swpc.parse_label("52\n13"), (52, None, 3))
        self.assertEqual(swpc.parse_label(""), (None, None, None))

    def test_parse_map_finds_filled_holes_and_positions(self):
        img = np.full((1300, 1800), 240, np.uint8)
        cx, cy, r = 900, 650, 520
        cv2.circle(img, (cx, cy), r, 0, 2)          # printed limb circle, thin as on real maps
        cv2.ellipse(img, (cx + int(0.7 * r), cy), (60, 140), 0, 0, 360, 0, -1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Synoptic_20261127T140000Z.jpg"
            cv2.imwrite(str(p), img)
            smap = swpc.parse_map(p, ocr=lambda g, m: "14\n+/4")
        self.assertEqual(smap.format, "filled")
        self.assertEqual(len(smap.holes), 1)
        h = smap.holes[0]
        self.assertEqual((h.number, h.polarity, h.confidence), (14, "+", 4))
        lat, lon, carr, _ = swpc.hole_position(h, smap.timestamp)
        self.assertAlmostEqual(lon, math.degrees(math.asin(0.7)), delta=3)
        self.assertAlmostEqual(lat, 0.0, delta=3)
        self.assertAlmostEqual(carr, (255.0 + lon) % 360, delta=3)

    def test_hand_drawn_map_has_no_filled_holes(self):
        img = np.full((1300, 1800), 240, np.uint8)
        cv2.circle(img, (900, 650), 520, 0, 2)
        cv2.ellipse(img, (1100, 650), (60, 140), 0, 0, 360, 40, 2)   # inked outline only, not filled
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Synoptic_20261121T160944Z.jpg"
            cv2.imwrite(str(p), img)
            smap = swpc.parse_map(p, ocr=lambda g, m: "")
        self.assertEqual(smap.format, "handdrawn")


class LabelTest(unittest.TestCase):
    def test_label_is_white_in_the_lower_left_corner(self):
        img = Image.new("RGB", (1024, 1024), (0, 0, 0))
        draw_label(img, label_text("SDO/AIA 211", datetime(2026, 11, 28, 1, 32, 22, tzinfo=UTC)))
        a = np.asarray(img)
        corner = a[900:, :512]
        self.assertGreater((corner > 200).all(axis=2).sum(), 50)
        self.assertEqual((a[:512, :] > 200).sum(), 0)
        self.assertEqual(label_text("SDO/AIA 193", datetime(2026, 1, 2, 3, 4, 5)), "SDO/AIA 193  2026-01-02 03:04:05 UTC")


def png_bytes(color):
    bio = BytesIO()
    Image.new("RGB", (64, 64), color).save(bio, format="PNG")
    return bio.getvalue()


class FetchImagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        patches = [mock.patch.object(fetch_images, "IMAGE_ROOT", self.root),
                   mock.patch.dict(fetch_images._LAST_SOURCE_HASH, clear=True),
                   mock.patch.dict(fetch_images._LAST_THUMB, clear=True),
                   mock.patch.object(fetch_images, "_THUMBS_SWEPT", set())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_yesterday_range_is_one_day(self):
        start, end = fetch_images.yesterday_range(datetime(2026, 11, 28, 2, 0, tzinfo=UTC))
        self.assertEqual(start, datetime(2026, 11, 27, tzinfo=UTC))
        self.assertEqual(end, datetime(2026, 11, 27, 23, 59, 59, tzinfo=UTC))

    def test_daily_backfill_runs_after_the_hour_even_when_the_minute_was_missed(self):
        state = {"daily.backfill_ymd": "20261127"}
        self.assertFalse(fetch_images.daily_backfill_due(state, datetime(2026, 11, 28, 1, 59, tzinfo=UTC)))
        self.assertTrue(fetch_images.daily_backfill_due(state, datetime(2026, 11, 28, 7, 30, tzinfo=UTC)))
        state["daily.backfill_ymd"] = "20261128"
        self.assertFalse(fetch_images.daily_backfill_due(state, datetime(2026, 11, 28, 7, 30, tzinfo=UTC)))

    def test_save_burns_in_label_skips_duplicates_and_keeps_one_thumb(self):
        with mock.patch.object(fetch_images, "schedule_coronal_hole_analysis") as sched:
            self.assertTrue(fetch_images.save_jpeg_and_thumb("SDO_211", 1, "2026-11-28 01:32:22", png_bytes((90, 20, 60)), realtime=True))
            self.assertFalse(fetch_images.save_jpeg_and_thumb("SDO_211", 2, "2026-11-28 01:32:22", png_bytes((10, 20, 60))))
            self.assertFalse(fetch_images.save_jpeg_and_thumb("SDO_211", 3, "2026-11-28 01:33:22", png_bytes((90, 20, 60))))
            self.assertTrue(fetch_images.save_jpeg_and_thumb("SDO_211", 4, "2026-11-28 01:34:22", png_bytes((80, 20, 60))))
        self.assertEqual(sched.call_count, 1)
        files = sorted(p.name for p in (self.root / "SDO_211").iterdir())
        self.assertEqual(files, ["SDO_211_20261128T013222Z.jpg", "SDO_211_20261128T013422Z.jpg",
                                 "SDO_211_20261128T013422Z_thumb.jpg"])
        corner = np.asarray(Image.open(self.root / "SDO_211" / files[0]))[56:, :32]
        self.assertGreater((corner > 200).all(axis=2).sum(), 0)

    def test_backfill_skips_covered_minutes_without_requests(self):
        d = self.root / "SDO_171"
        d.mkdir()
        for m in range(0, 60):
            if m not in (20, 21):
                (d / f"SDO_171_20261127T10{m:02d}05Z.jpg").write_bytes(b"x")
        calls = []

        def closest(source, t):
            calls.append(t)
            return 1000 + t.minute, t.strftime("%Y-%m-%d %H:%M:10")

        frames = iter([png_bytes((1, 2, 3)), png_bytes((4, 5, 6))])
        with mock.patch.object(fetch_images, "hv_get_closest_image", side_effect=closest), \
             mock.patch.object(fetch_images, "hv_download_image_png", side_effect=lambda *a: next(frames)):
            saved = fetch_images.backfill_range("SDO_171", 10, datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
                                                datetime(2026, 11, 27, 10, 59, tzinfo=UTC), 1, tolerance_min=0)
        self.assertEqual([t.minute for t in calls], [20, 21])
        self.assertEqual(saved, 2)

    def test_analysis_is_throttled_and_off_thread(self):
        submitted = []
        with mock.patch.object(fetch_images, "ANALYSIS_POOL") as pool, \
             mock.patch.object(fetch_images, "_LAST_CH_RUN", None):
            pool.submit.side_effect = lambda *a: submitted.append(a)
            fetch_images._ANALYSIS_BUSY.clear()
            t = datetime(2026, 11, 28, 1, 0, tzinfo=UTC)
            self.assertTrue(fetch_images.schedule_coronal_hole_analysis(Path("a.jpg"), t))
            fetch_images._ANALYSIS_BUSY.clear()
            self.assertFalse(fetch_images.schedule_coronal_hole_analysis(Path("b.jpg"), t + timedelta(minutes=5)))
            self.assertTrue(fetch_images.schedule_coronal_hole_analysis(Path("c.jpg"), t + timedelta(minutes=11)))
            fetch_images._ANALYSIS_BUSY.clear()
        self.assertEqual(len(submitted), 2)
        self.assertIn("detect_coronal_hole.py", submitted[0][1])


if __name__ == "__main__":
    unittest.main()
