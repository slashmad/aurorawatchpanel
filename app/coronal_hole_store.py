"""MariaDB storage for coronal hole frames, regions, tracks and SWPC references.

The legacy `coronal_holes` table (one row per AIA 193 frame) is left untouched
as history; the 211 pipeline writes only to the tables below.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import coronal_hole_footprint as fp
from coronal_hole_detection import ALGORITHM_VERSION, Detection
from coronal_hole_tracking import (ACTIVE_GAP, RegionObs, TrackState, absorb, assign_regions, match_swpc,
                                   set_position, swpc_footprint_matches)

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS coronal_hole_frames (
      id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      timestamp DATETIME NOT NULL,
      source VARCHAR(16) NOT NULL DEFAULT 'SDO_211',
      filename VARCHAR(255) NULL,
      overlay_filename VARCHAR(255) NULL,
      algorithm VARCHAR(16) NULL,
      quality VARCHAR(8) NOT NULL DEFAULT 'ok',
      disk_cx FLOAT NULL, disk_cy FLOAT NULL, disk_r FLOAT NULL,
      b0_deg FLOAT NULL, l0_deg FLOAT NULL, carrington_rotation INT NULL,
      median_intensity FLOAT NULL,
      region_count INT NOT NULL DEFAULT 0,
      total_area_frac FLOAT NULL,
      cm_area_frac FLOAT NULL,
      hmi_timestamp DATETIME NULL,
      created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE KEY ux_chf_ts (timestamp),
      KEY idx_chf_rotation (carrington_rotation)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS coronal_hole_regions (
      id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      frame_id INT NOT NULL,
      timestamp DATETIME NOT NULL,
      label SMALLINT NOT NULL,
      track_id INT NULL,
      area_frac FLOAT NOT NULL, area_km2 DOUBLE NULL, disk_frac FLOAT NULL,
      lat_deg FLOAT NOT NULL, lon_deg FLOAT NOT NULL, carrington_lon FLOAT NOT NULL,
      min_lat FLOAT NULL, max_lat FLOAT NULL, min_lon FLOAT NULL, max_lon FLOAT NULL,
      x_norm FLOAT NULL, y_norm FLOAT NULL, intensity_ratio FLOAT NULL,
      b_mean_g FLOAT NULL, b_abs_mean_g FLOAT NULL, flux_mx DOUBLE NULL,
      flux_imbalance FLOAT NULL, polarity CHAR(1) NULL,
      cm_passage DATETIME NULL, hss_start DATETIME NULL, hss_end DATETIME NULL,
      geoeffective TINYINT(1) NOT NULL DEFAULT 0,
      KEY idx_chr_frame (frame_id),
      KEY idx_chr_ts (timestamp),
      KEY idx_chr_track (track_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS coronal_hole_tracks (
      id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      first_seen DATETIME NOT NULL,
      last_seen DATETIME NOT NULL,
      carrington_rotation INT NULL,
      carrington_lon FLOAT NOT NULL,
      lat_deg FLOAT NOT NULL,
      area_frac FLOAT NULL,
      max_area_frac FLOAT NULL,
      best_abs_lon FLOAT NULL,
      cm_passage DATETIME NULL,
      best_frame_id INT NULL,
      polarity CHAR(1) NULL,
      b_mean_g FLOAT NULL,
      previous_track_id INT NULL,
      swpc_number INT NULL,
      swpc_source VARCHAR(8) NULL,
      swpc_polarity CHAR(1) NULL,
      swpc_confidence TINYINT NULL,
      swpc_map_time DATETIME NULL,
      KEY idx_cht_last (last_seen),
      KEY idx_cht_first (first_seen),
      KEY idx_cht_cm (cm_passage)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS swpc_synoptic_maps (
      id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      timestamp DATETIME NOT NULL,
      filename VARCHAR(255) NOT NULL,
      format VARCHAR(12) NOT NULL,
      disk_cx FLOAT NULL, disk_cy FLOAT NULL, disk_r FLOAT NULL,
      hole_count INT NOT NULL DEFAULT 0,
      created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE KEY ux_ssm_file (filename),
      KEY idx_ssm_ts (timestamp)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS swpc_synoptic_holes (
      id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      map_id INT NULL,
      timestamp DATETIME NOT NULL,
      source VARCHAR(8) NOT NULL,
      number INT NULL,
      polarity CHAR(1) NULL,
      confidence TINYINT NULL,
      ocr_text VARCHAR(64) NULL,
      lat_deg FLOAT NOT NULL,
      lon_deg FLOAT NULL,
      carrington_lon FLOAT NOT NULL,
      area_frac FLOAT NULL,
      track_id INT NULL,
      KEY idx_ssh_ts (timestamp),
      KEY idx_ssh_map (map_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)


def naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# Columns added after the first release (2026-12): Carrington footprints (coronal_hole_footprint).
MIGRATIONS = (
    "ALTER TABLE coronal_hole_regions ADD COLUMN IF NOT EXISTS footprint TEXT NULL",
    "ALTER TABLE coronal_hole_tracks ADD COLUMN IF NOT EXISTS footprint TEXT NULL",
    "ALTER TABLE coronal_hole_tracks ADD COLUMN IF NOT EXISTS footprint_prev TEXT NULL",
    "ALTER TABLE swpc_synoptic_holes ADD COLUMN IF NOT EXISTS footprint TEXT NULL",
)


def ensure_schema(conn) -> None:
    with conn.cursor() as cur:
        for stmt in SCHEMA + MIGRATIONS:
            cur.execute(stmt)


def frame_exists_near(conn, when: datetime, minutes: float) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM coronal_hole_frames WHERE timestamp BETWEEN %s AND %s LIMIT 1",
                    (naive_utc(when - timedelta(minutes=minutes)), naive_utc(when + timedelta(minutes=minutes))))
        return cur.fetchone() is not None


def save_frame(conn, det: Detection, filename: str, overlay_rel: str | None,
               hmi_timestamp: datetime | None, source: str = "SDO_211") -> tuple[int, list[int]]:
    """Insert or replace one frame and its regions. Returns (frame_id, region ids by label order)."""
    ts = naive_utc(det.timestamp)
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM coronal_hole_frames WHERE timestamp=%s", (ts,))
        row = cur.fetchone()
        values = (source, filename, overlay_rel, ALGORITHM_VERSION, det.quality, det.disk.cx, det.disk.cy,
                  det.disk.r, det.b0, det.l0, det.carrington_rotation, det.median_intensity,
                  len(det.regions), det.total_area_frac, det.cm_area_frac, naive_utc(hmi_timestamp))
        if row:
            frame_id = int(row["id"])
            cur.execute(
                """UPDATE coronal_hole_frames SET source=%s, filename=%s, overlay_filename=%s, algorithm=%s,
                   quality=%s, disk_cx=%s, disk_cy=%s, disk_r=%s, b0_deg=%s, l0_deg=%s, carrington_rotation=%s,
                   median_intensity=%s, region_count=%s, total_area_frac=%s, cm_area_frac=%s, hmi_timestamp=%s
                   WHERE id=%s""", values + (frame_id,))
            cur.execute("DELETE FROM coronal_hole_regions WHERE frame_id=%s", (frame_id,))
        else:
            cur.execute(
                """INSERT INTO coronal_hole_frames (source, filename, overlay_filename, algorithm, quality,
                   disk_cx, disk_cy, disk_r, b0_deg, l0_deg, carrington_rotation, median_intensity,
                   region_count, total_area_frac, cm_area_frac, hmi_timestamp, timestamp)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", values + (ts,))
            frame_id = int(cur.lastrowid)
        ids = []
        for r in det.regions:
            cur.execute(
                """INSERT INTO coronal_hole_regions (frame_id, timestamp, label, area_frac, area_km2, disk_frac,
                   lat_deg, lon_deg, carrington_lon, min_lat, max_lat, min_lon, max_lon, x_norm, y_norm,
                   intensity_ratio, b_mean_g, b_abs_mean_g, flux_mx, flux_imbalance, polarity,
                   cm_passage, hss_start, hss_end, geoeffective, footprint)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (frame_id, ts, r.label, r.area_frac, r.area_km2, r.disk_frac, r.lat_deg, r.lon_deg,
                 r.carrington_lon, r.min_lat, r.max_lat, r.min_lon, r.max_lon, r.x_norm, r.y_norm,
                 r.intensity_ratio, r.b_mean_g, r.b_abs_mean_g, r.flux_mx, r.flux_imbalance, r.polarity,
                 naive_utc(r.cm_passage), naive_utc(r.hss_start), naive_utc(r.hss_end), int(r.geoeffective),
                 fp.encode(r.footprint)))
            ids.append(int(cur.lastrowid))
    return frame_id, ids


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------
TRACK_COLUMNS = ("id, first_seen, last_seen, carrington_rotation, carrington_lon, lat_deg, area_frac, "
                 "max_area_frac, best_abs_lon, cm_passage, best_frame_id, polarity, b_mean_g, "
                 "previous_track_id, swpc_number, swpc_source, footprint, footprint_prev")


def _track_from_row(r) -> TrackState:
    return TrackState(
        id=int(r["id"]), first_seen=aware(r["first_seen"]), last_seen=aware(r["last_seen"]),
        carrington_lon=float(r["carrington_lon"]), lat_deg=float(r["lat_deg"]),
        area_frac=float(r["area_frac"] or 0.0), max_area_frac=float(r["max_area_frac"] or 0.0),
        best_abs_lon=float(r["best_abs_lon"]) if r["best_abs_lon"] is not None else 999.0,
        cm_passage=aware(r["cm_passage"]), polarity=r["polarity"],
        b_mean_g=float(r["b_mean_g"]) if r["b_mean_g"] is not None else None,
        previous_track_id=r["previous_track_id"], best_frame_id=r["best_frame_id"],
        carrington_rotation=r["carrington_rotation"], swpc_number=r["swpc_number"], swpc_source=r["swpc_source"],
        footprint=fp.decode(r.get("footprint")), footprint_prev=fp.decode(r.get("footprint_prev")),
    )


def load_tracks(conn, since: datetime, until: datetime | None = None) -> list[TrackState]:
    sql = f"SELECT {TRACK_COLUMNS} FROM coronal_hole_tracks WHERE last_seen >= %s"
    params: list = [naive_utc(since)]
    if until is not None:
        sql += " AND first_seen <= %s"
        params.append(naive_utc(until))
    with conn.cursor() as cur:
        cur.execute(sql + " ORDER BY id", tuple(params))
        return [_track_from_row(r) for r in cur.fetchall()]


def save_track(conn, t: TrackState) -> int:
    values = (naive_utc(t.first_seen), naive_utc(t.last_seen), t.carrington_rotation, t.carrington_lon,
              t.lat_deg, t.area_frac, t.max_area_frac, t.best_abs_lon if t.best_abs_lon < 900 else None,
              naive_utc(t.cm_passage), t.best_frame_id, t.polarity, t.b_mean_g, t.previous_track_id,
              fp.encode(t.footprint), fp.encode(t.footprint_prev))
    with conn.cursor() as cur:
        if t.id is None:
            cur.execute(
                """INSERT INTO coronal_hole_tracks (first_seen, last_seen, carrington_rotation, carrington_lon,
                   lat_deg, area_frac, max_area_frac, best_abs_lon, cm_passage, best_frame_id, polarity,
                   b_mean_g, previous_track_id, footprint, footprint_prev)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", values)
            t.id = int(cur.lastrowid)
        else:
            cur.execute(
                """UPDATE coronal_hole_tracks SET first_seen=%s, last_seen=%s, carrington_rotation=%s,
                   carrington_lon=%s, lat_deg=%s, area_frac=%s, max_area_frac=%s, best_abs_lon=%s,
                   cm_passage=%s, best_frame_id=%s, polarity=%s, b_mean_g=%s, previous_track_id=%s,
                   footprint=%s, footprint_prev=%s WHERE id=%s""", values + (t.id,))
    return t.id


def merge_tracks(conn, winner: TrackState, losers: list[TrackState]) -> None:
    """Fold stored tracks into `winner`: they were one hole. Regions and SWPC links move over."""
    ids = [t.id for t in losers if t.id is not None and t.id != winner.id]
    for t in losers:
        absorb(winner, t)
    if winner.id is None or not ids:
        save_track(conn, winner)
    if not ids:
        return
    marks = ",".join(["%s"] * len(ids))
    with conn.cursor() as cur:
        cur.execute(f"UPDATE coronal_hole_regions SET track_id=%s WHERE track_id IN ({marks})", (winner.id, *ids))
        cur.execute(f"UPDATE swpc_synoptic_holes SET track_id=%s WHERE track_id IN ({marks})", (winner.id, *ids))
        cur.execute(f"UPDATE coronal_hole_tracks SET previous_track_id=%s WHERE previous_track_id IN ({marks})",
                    (winner.id, *ids))
        cur.execute("SELECT swpc_number FROM coronal_hole_tracks WHERE id=%s", (winner.id,))
        row = cur.fetchone()
        if row and row["swpc_number"] is None:
            # Keep the most recent SWPC number among the absorbed tracks.
            cur.execute(f"""UPDATE coronal_hole_tracks w JOIN (
                               SELECT swpc_number, swpc_source, swpc_polarity, swpc_confidence, swpc_map_time
                               FROM coronal_hole_tracks WHERE id IN ({marks}) AND swpc_number IS NOT NULL
                               ORDER BY swpc_map_time DESC LIMIT 1) l
                           SET w.swpc_number=l.swpc_number, w.swpc_source=l.swpc_source,
                               w.swpc_polarity=l.swpc_polarity, w.swpc_confidence=l.swpc_confidence,
                               w.swpc_map_time=l.swpc_map_time
                           WHERE w.id=%s""", (*ids, winner.id))
        cur.execute(f"DELETE FROM coronal_hole_tracks WHERE id IN ({marks})", tuple(ids))
        # Position, area and footprint now cover every part in the latest frame.
        cur.execute("""SELECT id, carrington_lon, lat_deg, lon_deg, area_frac, cm_passage, polarity, b_mean_g,
                       footprint FROM coronal_hole_regions WHERE track_id=%s AND timestamp=%s""",
                    (winner.id, naive_utc(winner.last_seen)))
        set_position(winner, _region_obs(cur.fetchall()))
    save_track(conn, winner)


def track_frame(conn, frame_id: int, when: datetime, carrington_rotation: int | None,
                regions: list[RegionObs]) -> None:
    """Incrementally assign one frame's regions (keys are region row ids) to tracks."""
    when = aware(when)
    active = load_tracks(conn, when - ACTIVE_GAP, when)
    history = [t for t in load_tracks(conn, when - timedelta(days=40), when - ACTIVE_GAP)
               if t.last_seen < when - ACTIVE_GAP]
    upd = assign_regions(regions, active, when, history, frame_id=frame_id,
                         carrington_rotation=carrington_rotation)
    absorbed = {loser for loser, _ in upd.merges}
    for loser, winner in upd.merges:
        survivor = winner
        while survivor in absorbed:   # chained merges within one frame
            survivor = next(w for lo, w in upd.merges if lo == survivor)
        if upd.tracks[loser].id is not None:
            merge_tracks(conn, upd.tracks[survivor], [upd.tracks[loser]])
    touched = {a.track_index for a in upd.assignments}
    for i in touched:
        save_track(conn, upd.tracks[i])
    with conn.cursor() as cur:
        for a in upd.assignments:
            cur.execute("UPDATE coronal_hole_regions SET track_id=%s WHERE id=%s",
                        (upd.tracks[a.track_index].id, a.region_key))


def _region_obs(rows) -> list[RegionObs]:
    return [RegionObs(key=int(r["id"]), carrington_lon=float(r["carrington_lon"]), lat_deg=float(r["lat_deg"]),
                      lon_deg=float(r["lon_deg"]), area_frac=float(r["area_frac"]), cm_passage=aware(r["cm_passage"]),
                      polarity=r["polarity"], b_mean_g=float(r["b_mean_g"]) if r["b_mean_g"] is not None else None,
                      footprint=fp.decode(r.get("footprint")))
            for r in rows]


def rebuild_tracks(conn, since: datetime, log=print) -> int:
    """Recompute tracks from `since` onward (after a backfill wrote frames out of order).

    Tracks that could be affected are deleted and every frame from the earliest
    affected time is replayed in order. SWPC links are re-derived afterwards.
    """
    since = aware(since)
    with conn.cursor() as cur:
        cur.execute("SELECT id, first_seen FROM coronal_hole_tracks WHERE last_seen >= %s",
                    (naive_utc(since - ACTIVE_GAP),))
        rows = cur.fetchall()
        start = min([aware(r["first_seen"]) for r in rows] + [since])
        ids = [int(r["id"]) for r in rows]
        if ids:
            marks = ",".join(["%s"] * len(ids))
            cur.execute(f"UPDATE coronal_hole_regions SET track_id=NULL WHERE track_id IN ({marks})", tuple(ids))
            cur.execute(f"DELETE FROM coronal_hole_tracks WHERE id IN ({marks})", tuple(ids))
            cur.execute(f"UPDATE coronal_hole_tracks SET previous_track_id=NULL WHERE previous_track_id IN ({marks})",
                        tuple(ids))
            cur.execute(f"UPDATE swpc_synoptic_holes SET track_id=NULL WHERE track_id IN ({marks})", tuple(ids))
        cur.execute("""SELECT id, timestamp, carrington_rotation FROM coronal_hole_frames
                       WHERE timestamp >= %s AND quality <> 'dark' ORDER BY timestamp""", (naive_utc(start),))
        frames = cur.fetchall()
    for f in frames:
        with conn.cursor() as cur:
            cur.execute("""SELECT id, carrington_lon, lat_deg, lon_deg, area_frac, cm_passage, polarity, b_mean_g,
                           footprint FROM coronal_hole_regions WHERE frame_id=%s""", (f["id"],))
            regs = _region_obs(cur.fetchall())
        if regs:
            track_frame(conn, int(f["id"]), aware(f["timestamp"]), f["carrington_rotation"], regs)
    log(f"[TRACKS] rebuilt from {start:%Y-%m-%d %H:%M} UTC over {len(frames)} frames")
    link_swpc(conn, start - timedelta(days=2))
    return len(frames)


# ---------------------------------------------------------------------------
# SWPC references
# ---------------------------------------------------------------------------
def link_swpc(conn, since: datetime) -> int:
    """Attach SWPC numbers to tracks. Manual entries win over automatic ones.

    A machine-filled map area (with a footprint) names every track inside it,
    and those tracks merge into one: SWPC draws them as one hole. Entries
    without a footprint (manual links) match the nearest track by position.
    """
    since = aware(since)
    with conn.cursor() as cur:
        cur.execute("""SELECT id, timestamp, source, number, polarity, confidence, lat_deg, carrington_lon, area_frac,
                       footprint FROM swpc_synoptic_holes WHERE timestamp >= %s AND number IS NOT NULL
                       ORDER BY (source='manual'), timestamp""", (naive_utc(since),))
        refs = cur.fetchall()
    if not refs:
        return 0
    tracks = load_tracks(conn, since - timedelta(days=2))
    linked = 0
    for ref in refs:
        when = aware(ref["timestamp"])
        grid = fp.decode(ref.get("footprint"))
        if grid is not None:
            matches = [t for t in swpc_footprint_matches(grid, when, tracks)
                       if t.swpc_source != "manual" or ref["source"] == "manual"]
        else:
            t = match_swpc(float(ref["lat_deg"]), float(ref["carrington_lon"]), float(ref["area_frac"] or 0.0),
                           when, tracks)
            matches = [t] if t is not None and (t.swpc_source != "manual" or ref["source"] == "manual") else []
        if not matches:
            continue
        if len(matches) > 1:
            winner = min(matches, key=lambda t: (t.swpc_number != ref["number"], t.first_seen, t.id))
            losers = [t for t in matches if t is not winner]
            merge_tracks(conn, winner, losers)
            tracks = [t for t in tracks if all(t is not lo for lo in losers)]
            matches = [winner]
        t = matches[0]
        with conn.cursor() as cur:
            cur.execute("UPDATE swpc_synoptic_holes SET track_id=%s WHERE id=%s", (t.id, ref["id"]))
            cur.execute("""UPDATE coronal_hole_tracks SET swpc_number=%s, swpc_source=%s, swpc_polarity=%s,
                           swpc_confidence=%s, swpc_map_time=%s WHERE id=%s""",
                        (ref["number"], ref["source"], ref["polarity"], ref["confidence"], ref["timestamp"], t.id))
        t.swpc_source = ref["source"]
        t.swpc_number = ref["number"]
        linked += 1
    return linked
