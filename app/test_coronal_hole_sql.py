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
                         area_frac=r.area_frac, cm_passage=r.cm_passage, polarity=r.polarity, b_mean_g=r.b_mean_g)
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


def math_sin(deg):
    import math

    return math.sin(math.radians(deg))


if __name__ == "__main__":
    unittest.main()
