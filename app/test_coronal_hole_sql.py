"""Integration tests for the coronal hole tables and API SQL.

They need a disposable MariaDB server and are skipped otherwise (see
test_magnetometer_sql.py for the docker command). The database name must end
in "_test"; these tests drop and recreate the coronal hole tables.
"""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import cv2
import numpy as np

DB_NAME = os.getenv("AURORA_TEST_DB_NAME", "")
ENABLED = bool(os.getenv("AURORA_TEST_DB_HOST")) and DB_NAME.endswith("_test")
UTC = timezone.utc
TABLES = ("coronal_hole_frames", "coronal_hole_regions", "coronal_hole_tracks",
          "swpc_synoptic_maps", "swpc_synoptic_holes")


def connect():
    import pymysql

    return pymysql.connect(
        host=os.environ["AURORA_TEST_DB_HOST"], port=int(os.getenv("AURORA_TEST_DB_PORT", "3306")),
        user=os.getenv("AURORA_TEST_DB_USER", "aurora"), password=os.getenv("AURORA_TEST_DB_PASS", ""),
        database=DB_NAME, autocommit=True, cursorclass=pymysql.cursors.DictCursor)


def disk_with_hole(x, y, size=1024):
    img = np.zeros((size, size), np.uint8)
    c, r = 511.5, 0.40 * size
    cv2.circle(img, (512, 512), int(r), 120, -1)
    cv2.circle(img, (int(c + x * r), int(c - y * r)), int(0.12 * r), 25, -1)
    return img


@unittest.skipUnless(ENABLED, "set AURORA_TEST_DB_HOST and a *_test AURORA_TEST_DB_NAME")
class CoronalHoleSqlTest(unittest.TestCase):
    def setUp(self):
        import coronal_hole_store as store

        self.store = store
        self.conn = connect()
        with self.conn.cursor() as cur:
            for t in TABLES:
                cur.execute(f"DROP TABLE IF EXISTS {t}")
        store.ensure_schema(self.conn)
        store.ensure_schema(self.conn)   # idempotent
        self.addCleanup(self.conn.close)

    def analyse(self, when, x):
        import coronal_hole_detection as chd
        from coronal_hole_tracking import RegionObs

        det = chd.detect(disk_with_hole(x, -0.05), when, use_ephemeris_radius=False)
        for r in det.regions:
            r.polarity, r.b_mean_g = "+", 2.5
        fid, ids = self.store.save_frame(self.conn, det, f"SDO_211_{when:%Y%m%dT%H%M%S}Z.jpg",
                                         f"211/{when:%Y/%m/%d}/SDO_211_{when:%Y%m%dT%H%M%S}Z_ch.jpg", when)
        obs = [RegionObs(key=i, carrington_lon=r.carrington_lon, lat_deg=r.lat_deg, lon_deg=r.lon_deg,
                         area_frac=r.area_frac, cm_passage=r.cm_passage, polarity=r.polarity, b_mean_g=r.b_mean_g,
                         footprint=r.footprint)
               for i, r in zip(ids, det.regions)]
        self.store.track_frame(self.conn, fid, when, det.carrington_rotation, obs)
        return det

    def test_frames_tracks_swpc_link_and_api(self):
        t0 = datetime.now(UTC).replace(microsecond=0) - timedelta(days=2)
        # One hole rotating west across the disk over two days (about 13.2 deg/day).
        for h in range(0, 48, 6):
            self.analyse(t0 + timedelta(hours=h), math_sin(-10.0 + 13.2 * h / 24.0))
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM coronal_hole_tracks")
            self.assertEqual(cur.fetchone()["n"], 1)
            cur.execute("SELECT COUNT(*) n FROM coronal_hole_regions WHERE track_id IS NULL")
            self.assertEqual(cur.fetchone()["n"], 0)
            cur.execute("SELECT * FROM coronal_hole_tracks")
            track = cur.fetchone()
        self.assertEqual(track["polarity"], "+")
        # Re-saving a frame replaces its regions instead of duplicating them.
        self.analyse(t0, math_sin(-10.0))
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM coronal_hole_frames")
            self.assertEqual(cur.fetchone()["n"], 8)

        # An SWPC map hole at the same Carrington position links the official number.
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO swpc_synoptic_holes (map_id, timestamp, source, number, polarity, confidence,
                           lat_deg, carrington_lon, area_frac) VALUES (NULL,%s,'auto',14,'+',4,%s,%s,0.02)""",
                        ((t0 + timedelta(days=1)).replace(tzinfo=None), track["lat_deg"], track["carrington_lon"]))
        self.assertEqual(self.store.link_swpc(self.conn, t0 - timedelta(days=1)), 1)
        self.store.rebuild_tracks(self.conn, t0, log=lambda *_: None)
        with self.conn.cursor() as cur:
            cur.execute("SELECT swpc_number, swpc_source FROM coronal_hole_tracks")
            rows = cur.fetchall()
        self.assertEqual(rows, [{"swpc_number": 14, "swpc_source": "auto"}])

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        import routes_coronal_holes as rc

        app = FastAPI()
        app.include_router(rc.router, prefix="/api")
        client = TestClient(app)
        with mock.patch.object(rc, "get_db", connect):
            latest = client.get("/api/coronal_holes/latest").json()
            self.assertEqual(latest["regions"][0]["swpc_number"], 14)
            self.assertEqual(latest["regions"][0]["polarity"], "+")
            self.assertIsNone(latest["next"])
            self.assertIsNotNone(latest["prev"])
            frames = client.get("/api/coronal_holes", params={"limit": 3}).json()
            self.assertEqual(len(frames), 3)
            self.assertTrue(frames[0]["processed_filename"].startswith("211/"))
            month = (t0 + timedelta(hours=40)).strftime("%Y-%m")
            cal = client.get("/api/coronal_holes/calendar", params={"month": month}).json()
            self.assertTrue(any(d["count"] > 0 for d in cal["days"]))
            grouped = client.get("/api/coronal_holes/grouped", params={"month": month}).json()
            self.assertEqual([o["swpc_number"] for o in grouped["observed"]], [14])
            nxt = (t0 + timedelta(days=27)).strftime("%Y-%m")
            pred = client.get("/api/coronal_holes/grouped", params={"month": nxt}).json()["predictions"]
            self.assertTrue(any(p["rotation_offset"] == 1 and p["swpc_number"] == 14 for p in pred))
            self.assertTrue(client.get("/api/coronal_hole_rotations").json()["rotations"])


    def test_a_hole_missed_by_the_latest_frame_stays_listed_while_on_the_disk(self):
        import coronal_hole_detection as chd
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        import routes_coronal_holes as rc

        t0 = datetime.now(UTC).replace(microsecond=0) - timedelta(days=3)
        seen = self.analyse(t0, math_sin(20.0))

        def quiet(when):
            img = disk_with_hole(0, 0)
            img[img == 25] = 120                     # the hole falls below the threshold
            det = chd.detect(img, when, use_ephemeris_radius=False)
            self.assertEqual(det.regions, [])
            fid, _ = self.store.save_frame(self.conn, det, f"SDO_211_{when:%Y%m%dT%H%M%S}Z.jpg", None, when)
            self.store.track_frame(self.conn, fid, when, det.carrington_rotation, [])

        app = FastAPI()
        app.include_router(rc.router, prefix="/api")
        client = TestClient(app)

        def latest(when):
            with mock.patch.object(rc, "get_db", connect):
                return client.get("/api/coronal_holes/latest", params={"at": when.isoformat()}).json()

        quiet(t0 + timedelta(hours=2))
        held = latest(t0 + timedelta(hours=2))["regions"]
        self.assertEqual(len(held), 1)
        r = held[0]
        self.assertTrue(r["held"])
        self.assertEqual(r["last_seen"], t0.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertAlmostEqual(r["lon_deg"], seen.regions[0].lon_deg + 2 / 24 * 13.2, delta=0.5)   # rotated on
        self.assertAlmostEqual(r["x_norm"], seen.regions[0].x_norm + 0.006, delta=0.01)
        self.assertAlmostEqual(r["y_norm"], seen.regions[0].y_norm, delta=0.01)

        quiet(t0 + timedelta(hours=50))              # held too long
        self.assertEqual(latest(t0 + timedelta(hours=50))["regions"], [])
        with mock.patch.object(rc, "HOLD_MAX_LON", 21.0):     # rotated past the limit
            self.assertEqual(latest(t0 + timedelta(hours=2))["regions"], [])
        self.analyse(t0 + timedelta(hours=3), math_sin(21.6))  # found again: listed once, not held
        found = latest(t0 + timedelta(hours=3))["regions"]
        self.assertEqual([x["held"] for x in found], [False])

    def test_one_swpc_area_merges_our_parts_into_one_numbered_track(self):
        import coronal_hole_footprint as fp
        from coronal_hole_tracking import TrackState

        t0 = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=6)

        def box(lat0, lat1, lon0, lon1):
            lat, lon = np.meshgrid(np.arange(lat0, lat1, 0.5), np.arange(lon0, lon1, 0.5))
            return fp.grid_from_latlon(lat, lon)

        parts = [box(-35, -25, 130, 180), box(-20, -10, 185, 215), box(4, 12, 170, 182)]
        ids = []
        for i, g in enumerate(parts):
            t = TrackState(id=None, first_seen=t0 - timedelta(days=i), last_seen=t0, carrington_lon=150.0 + 20 * i,
                           lat_deg=-20.0, area_frac=0.01, max_area_frac=0.01, footprint=g)
            ids.append(self.store.save_track(self.conn, t))
        with self.conn.cursor() as cur:
            for tid, g in zip(ids, parts):   # each track's part in the latest frame
                cur.execute("""INSERT INTO coronal_hole_regions (frame_id, timestamp, label, track_id, area_frac,
                               lat_deg, lon_deg, carrington_lon, footprint) VALUES (1,%s,1,%s,0.01,-20,0,150,%s)""",
                            (t0.replace(tzinfo=None), tid, fp.encode(g)))
            cur.execute("""INSERT INTO swpc_synoptic_holes (map_id, timestamp, source, number, polarity, confidence,
                           lat_deg, carrington_lon, area_frac, footprint) VALUES (1,%s,'auto',15,NULL,4,-18,164,0.04,%s)""",
                        (t0.replace(tzinfo=None), fp.encode(box(-35, -8, 128, 216) | box(-10, 12, 168, 184))))
        self.assertEqual(self.store.link_swpc(self.conn, t0 - timedelta(days=1)), 1)
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, swpc_number FROM coronal_hole_tracks")
            tracks = cur.fetchall()
            cur.execute("SELECT DISTINCT track_id FROM coronal_hole_regions")
            region_tracks = [r["track_id"] for r in cur.fetchall()]
            cur.execute("SELECT track_id FROM swpc_synoptic_holes")
            ref_track = cur.fetchone()["track_id"]
        oldest = ids[2]   # first seen two days earlier: it keeps its identity
        self.assertEqual(tracks, [{"id": oldest, "swpc_number": 15}])
        self.assertEqual((region_tracks, ref_track), ([oldest], oldest))
        # The surviving track now describes all parts: summed area, one footprint.
        merged = self.store.load_tracks(self.conn, t0 - timedelta(days=3))[0]
        self.assertEqual(fp.cells(merged.footprint), sum(fp.cells(g) for g in parts))
        self.assertAlmostEqual(merged.area_frac, 0.03)


def math_sin(deg):
    import math

    return math.sin(math.radians(deg))


if __name__ == "__main__":
    unittest.main()
