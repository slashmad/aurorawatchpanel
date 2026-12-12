# routes_coronal_holes.py
"""Coronal hole API backed by the AIA 211 analysis tables (see detect_coronal_hole.py).

`/api/coronal_holes` and `/api/coronal_holes/calendar` keep the field names
the AWP dashboard reads. The legacy 193 table `coronal_holes` is no longer read.
"""
from __future__ import annotations

import math
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Query

from utils import get_db

router = APIRouter()

OVERLAY_URL = "/data/images/coronal-holes/"
SYNOPTIC_URL = "/data/images/Synoptic/"
SOURCE_URL = "/data/images/SDO_211/"
ROTATION_DAYS = 27.2753
HSS_DELAY_DAYS = (2.0, 4.0)
PREDICTION_ROTATIONS = 6
PREDICTION_MIN_AREA = 0.003
GEOEFFECTIVE_LAT = 35.0
# A hole the latest frames miss (it fell just below the detection threshold) stays listed
# while it is still on the visible disk, for at most HOLD_HOURS after it was last seen.
HOLD_HOURS = 48.0
HOLD_MAX_LON = 80.0


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    dt = _utc(dt)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _pct(v) -> float | None:
    return round(float(v) * 100.0, 3) if v is not None else None


def _num(v, nd=2):
    return round(float(v), nd) if v is not None else None


def _parse_at(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return _utc(datetime.fromisoformat(s.replace("Z", "+00:00")))
    except ValueError:
        return None


def _parse_day(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def _month_bounds(month: str | None) -> tuple[datetime, datetime, str] | None:
    now = datetime.now(timezone.utc)
    try:
        y, m = (map(int, month.split("-")) if month else (now.year, now.month))
        first = datetime(y, m, 1, tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    last = first + timedelta(days=monthrange(first.year, first.month)[1])
    return first, last, f"{first.year:04d}-{first.month:02d}"


def _hss(cm: datetime | None) -> tuple[str | None, str | None]:
    cm = _utc(cm)
    if cm is None:
        return None, None
    return _iso(cm + timedelta(days=HSS_DELAY_DAYS[0])), _iso(cm + timedelta(days=HSS_DELAY_DAYS[1]))


def _query(sql: str, params: tuple = ()) -> list[dict]:
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())
    finally:
        conn.close()


def _frame_out(f: dict, now: datetime) -> dict:
    ts = _utc(f["timestamp"])
    return {
        "id": f["id"],
        "timestamp": _iso(ts),
        "age_minutes": round((now - ts).total_seconds() / 60.0, 1) if ts else None,
        "overlay_url": OVERLAY_URL + f["overlay_filename"] if f.get("overlay_filename") else None,
        "source_url": SOURCE_URL + f["filename"] if f.get("filename") else None,
        "quality": f.get("quality"),
        "region_count": int(f.get("region_count") or 0),
        "total_area_pct": _pct(f.get("total_area_frac")),
        "cm_area_pct": _pct(f.get("cm_area_frac")),
        "carrington_rotation": f.get("carrington_rotation"),
        "l0_deg": _num(f.get("l0_deg")),
        "b0_deg": _num(f.get("b0_deg")),
        "hmi_timestamp": _iso(f.get("hmi_timestamp")),
    }


def _region_out(r: dict) -> dict:
    return {
        "label": r["label"],
        "track_id": r.get("track_id"),
        "swpc_number": r.get("swpc_number"),
        "swpc_source": r.get("swpc_source"),
        "swpc_polarity": r.get("swpc_polarity"),
        "swpc_confidence": r.get("swpc_confidence"),
        "previous_track_id": r.get("previous_track_id"),
        "area_pct": _pct(r.get("area_frac")),
        "area_1e9_km2": _num((r.get("area_km2") or 0) / 1e9, 1),
        "lat_deg": _num(r.get("lat_deg"), 1),
        "lon_deg": _num(r.get("lon_deg"), 1),
        "carrington_lon": _num(r.get("carrington_lon"), 1),
        "x_norm": _num(r.get("x_norm"), 4),
        "y_norm": _num(r.get("y_norm"), 4),
        "intensity_ratio": _num(r.get("intensity_ratio"), 3),
        "polarity": r.get("polarity"),
        "b_mean_g": _num(r.get("b_mean_g"), 2),
        "b_abs_mean_g": _num(r.get("b_abs_mean_g"), 2),
        "flux_mx": float(r["flux_mx"]) if r.get("flux_mx") is not None else None,
        "flux_imbalance": _num(r.get("flux_imbalance"), 2),
        # Prefer the track's estimate (taken from its most central view) over this frame's.
        "cm_passage": _iso(r.get("track_cm_passage") or r.get("cm_passage")),
        "hss_start": _hss(r.get("track_cm_passage"))[0] if r.get("track_cm_passage") else _iso(r.get("hss_start")),
        "hss_end": _hss(r.get("track_cm_passage"))[1] if r.get("track_cm_passage") else _iso(r.get("hss_end")),
        # This part's own estimate: a hole in several parts spans a range of passages.
        "part_cm_passage": _iso(r.get("cm_passage")),
        "track_polarity": r.get("track_polarity"),
        "track_b_mean_g": _num(r.get("track_b_mean_g"), 2),
        "geoeffective": bool(r.get("geoeffective")),
        # Not found in this frame: kept from its last detection and rotated to now.
        "held": bool(r.get("held")),
        "last_seen": _iso(r.get("track_last_seen")) if r.get("held") else None,
    }


def _disk_xy(lat: float, lon: float, f: dict) -> tuple[float, float] | None:
    """Normalised image position (origin top-left) of a point on the frame's disk."""
    cx, cy, r, b0 = f.get("disk_cx"), f.get("disk_cy"), f.get("disk_r"), f.get("b0_deg") or 0.0
    if not (cx and cy and r):
        return None
    la, lo, b = math.radians(lat), math.radians(lon), math.radians(b0)
    x = math.cos(la) * math.sin(lo)
    y = math.sin(la) * math.cos(b) - math.cos(la) * math.cos(lo) * math.sin(b)
    # The frames are square and centred on the Sun, so the image spans 2 * centre.
    return (cx + r * x) / (2 * cx + 1), (cy - r * y) / (2 * cy + 1)


def _held_regions(f: dict, regions: list[dict]) -> list[dict]:
    """Recently seen holes missing from frame `f` that are still on its visible disk."""
    l0 = f.get("l0_deg")
    if l0 is None:
        return []
    tracks = {r["track_id"] for r in regions if r.get("track_id") is not None}
    numbers = {r["swpc_number"] for r in regions if r.get("swpc_number") is not None}
    rows = _query("""
        SELECT r.*, t.swpc_number, t.swpc_source, t.swpc_polarity, t.swpc_confidence, t.previous_track_id,
               t.cm_passage AS track_cm_passage, t.polarity AS track_polarity, t.b_mean_g AS track_b_mean_g,
               t.last_seen AS track_last_seen
        FROM coronal_hole_tracks t
        JOIN coronal_hole_regions r ON r.track_id = t.id AND r.timestamp = t.last_seen
        WHERE t.last_seen < %s AND t.last_seen >= %s
        ORDER BY r.area_frac DESC""", (f["timestamp"], f["timestamp"] - timedelta(hours=HOLD_HOURS)))
    out = []
    for r in rows:
        if r["track_id"] in tracks or (r.get("swpc_number") is not None and r["swpc_number"] in numbers):
            continue
        lon = (float(r["carrington_lon"]) - float(l0) + 180.0) % 360.0 - 180.0
        if abs(lon) > HOLD_MAX_LON:
            continue                          # rotated off the visible disk
        xy = _disk_xy(float(r["lat_deg"]), lon, f)
        out.append({**r, "held": True, "lon_deg": lon,
                    "x_norm": xy[0] if xy else None, "y_norm": xy[1] if xy else None})
    return out


def _track_out(t: dict) -> dict:
    hss_start, hss_end = _hss(t.get("cm_passage"))
    lat = t.get("lat_deg")
    return {
        "track_id": t["id"],
        "swpc_number": t.get("swpc_number"),
        "swpc_source": t.get("swpc_source"),
        "swpc_polarity": t.get("swpc_polarity"),
        "swpc_confidence": t.get("swpc_confidence"),
        "previous_track_id": t.get("previous_track_id"),
        "first_seen": _iso(t.get("first_seen")),
        "last_seen": _iso(t.get("last_seen")),
        "carrington_rotation": t.get("carrington_rotation"),
        "carrington_lon": _num(t.get("carrington_lon"), 1),
        "lat_deg": _num(lat, 1),
        "max_area_pct": _pct(t.get("max_area_frac")),
        "polarity": t.get("polarity"),
        "b_mean_g": _num(t.get("b_mean_g"), 2),
        "cm_passage": _iso(t.get("cm_passage")),
        "hss_start": hss_start,
        "hss_end": hss_end,
        "geoeffective": lat is not None and abs(float(lat)) <= GEOEFFECTIVE_LAT,
        "overlay_url": OVERLAY_URL + t["overlay_filename"] if t.get("overlay_filename") else None,
    }


TRACK_SELECT = """
    SELECT t.id, t.first_seen, t.last_seen, t.carrington_rotation, t.carrington_lon, t.lat_deg, t.max_area_frac,
           t.cm_passage, t.polarity, t.b_mean_g, t.previous_track_id, t.swpc_number, t.swpc_source,
           t.swpc_polarity, t.swpc_confidence, f.overlay_filename
    FROM coronal_hole_tracks t
    LEFT JOIN coronal_hole_frames f ON f.id = t.best_frame_id
"""


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------
@router.get("/coronal_holes/latest")
def latest_coronal_holes(at: str | None = None):
    """Newest analysed frame at or before `at` (default now) with per-hole details."""
    now = datetime.now(timezone.utc)
    when = _parse_at(at) or now
    frames = _query("""SELECT * FROM coronal_hole_frames WHERE timestamp <= %s
                       ORDER BY timestamp DESC LIMIT 1""", (_naive(when),))
    swpc = _query("""SELECT timestamp, filename, format FROM swpc_synoptic_maps WHERE timestamp <= %s
                     ORDER BY timestamp DESC LIMIT 1""", (_naive(when),))
    swpc_map = ({"timestamp": _iso(swpc[0]["timestamp"]), "url": SYNOPTIC_URL + swpc[0]["filename"],
                 "format": swpc[0]["format"]} if swpc else None)
    if not frames:
        return {"frame": None, "regions": [], "prev": None, "next": None, "swpc_map": swpc_map}
    f = frames[0]
    regions = _query("""
        SELECT r.*, t.swpc_number, t.swpc_source, t.swpc_polarity, t.swpc_confidence, t.previous_track_id,
               t.cm_passage AS track_cm_passage, t.polarity AS track_polarity, t.b_mean_g AS track_b_mean_g
        FROM coronal_hole_regions r LEFT JOIN coronal_hole_tracks t ON t.id = r.track_id
        WHERE r.frame_id = %s ORDER BY r.area_frac DESC""", (f["id"],))
    regions += _held_regions(f, regions)
    prev = _query("SELECT timestamp FROM coronal_hole_frames WHERE timestamp < %s ORDER BY timestamp DESC LIMIT 1",
                  (f["timestamp"],))
    nxt = _query("SELECT timestamp FROM coronal_hole_frames WHERE timestamp > %s ORDER BY timestamp ASC LIMIT 1",
                 (f["timestamp"],))
    return {
        "frame": _frame_out(f, now),
        "regions": [_region_out(r) for r in regions],
        "prev": _iso(prev[0]["timestamp"]) if prev else None,
        "next": _iso(nxt[0]["timestamp"]) if nxt else None,
        "swpc_map": swpc_map,
    }


@router.get("/coronal_holes")
def list_coronal_holes(
    limit: int = Query(50, ge=1, le=300),
    from_: str = Query(None, alias="from"),
    to: str = Query(None),
    carrington: int = Query(None),
):
    """Analysed frames, newest first (AWP card contract: timestamp, processed_filename, area_fraction, carrington)."""
    sql = "SELECT * FROM coronal_hole_frames WHERE 1=1"
    params: list = []
    d_from, d_to = _parse_day(from_), _parse_day(to)
    if d_from:
        sql += " AND timestamp >= %s"
        params.append(datetime(d_from.year, d_from.month, d_from.day))
    if d_to:
        sql += " AND timestamp < %s"
        params.append(datetime(d_to.year, d_to.month, d_to.day) + timedelta(days=1))
    if carrington:
        sql += " AND carrington_rotation = %s"
        params.append(carrington)
    sql += " ORDER BY timestamp DESC LIMIT %s"
    params.append(limit)
    out = []
    for f in _query(sql, tuple(params)):
        out.append({
            "id": f["id"],
            "timestamp": _iso(f["timestamp"]),
            "filename": f.get("filename"),
            "processed_filename": f.get("overlay_filename"),
            "area_fraction": float(f["total_area_frac"]) if f.get("total_area_frac") is not None else None,
            "cm_area_fraction": float(f["cm_area_frac"]) if f.get("cm_area_frac") is not None else None,
            "carrington": f.get("carrington_rotation"),
            "region_count": int(f.get("region_count") or 0),
            "detected": int(f.get("region_count") or 0) > 0,
            "quality": f.get("quality"),
        })
    return out


@router.get("/coronal_hole_rotations")
def list_rotations():
    rows = _query("""SELECT DISTINCT carrington_rotation FROM coronal_hole_frames
                     WHERE carrington_rotation IS NOT NULL ORDER BY carrington_rotation DESC""")
    return {"rotations": [int(r["carrington_rotation"]) for r in rows]}


@router.get("/coronal_holes/calendar")
def coronal_hole_calendar(month: str = None):
    """Per-day summary for one UTC month (AWP reads days[].date and days[].count)."""
    bounds = _month_bounds(month)
    if bounds is None:
        return {"error": "Invalid month format. Use YYYY-MM"}
    first, last, key = bounds
    rows = _query("""
        SELECT DATE(timestamp) AS d, SUM(region_count > 0) AS cnt, COUNT(*) AS frames,
               MAX(total_area_frac) AS max_area, MAX(cm_area_frac) AS max_cm
        FROM coronal_hole_frames WHERE timestamp >= %s AND timestamp < %s AND quality <> 'dark'
        GROUP BY DATE(timestamp) ORDER BY d""", (_naive(first), _naive(last)))
    thumbs = _query("""
        SELECT DATE(f.timestamp) AS d, f.overlay_filename
        FROM coronal_hole_frames f
        JOIN (SELECT DATE(timestamp) AS d, MAX(cm_area_frac) AS best FROM coronal_hole_frames
              WHERE timestamp >= %s AND timestamp < %s AND quality <> 'dark' GROUP BY DATE(timestamp)) b
          ON DATE(f.timestamp) = b.d AND f.cm_area_frac = b.best
        WHERE f.timestamp >= %s AND f.timestamp < %s""",
        (_naive(first), _naive(last), _naive(first), _naive(last)))
    thumb_by_day: dict[str, str] = {}
    for t in thumbs:
        k = str(t["d"])[:10]
        if t.get("overlay_filename") and k not in thumb_by_day:
            thumb_by_day[k] = OVERLAY_URL + t["overlay_filename"]
    tracks = _query(TRACK_SELECT + " WHERE t.cm_passage >= %s AND t.cm_passage < %s ORDER BY t.cm_passage",
                    (_naive(first - timedelta(days=HSS_DELAY_DAYS[1])), _naive(last)))
    cm_by_day: dict[str, list] = {}
    hss_by_day: dict[str, list] = {}
    for t in tracks:
        item = _track_out(t)
        cm = _utc(t["cm_passage"])
        cm_by_day.setdefault(cm.strftime("%Y-%m-%d"), []).append(item)
        d = (cm + timedelta(days=HSS_DELAY_DAYS[0])).date()
        while d <= (cm + timedelta(days=HSS_DELAY_DAYS[1])).date():
            hss_by_day.setdefault(d.isoformat(), []).append(item["track_id"])
            d += timedelta(days=1)
    stats = {str(r["d"])[:10]: r for r in rows}
    month_days = {(first + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((last - first).days)}
    keys = sorted(month_days & (set(stats) | set(cm_by_day) | set(hss_by_day)))
    days = []
    for k in keys:
        r = stats.get(k) or {}
        days.append({
            "date": k,
            "count": int(r.get("cnt") or 0),
            "frames": int(r.get("frames") or 0),
            "max_area": float(r["max_area"]) if r.get("max_area") is not None else None,
            "max_cm_area": float(r["max_cm"]) if r.get("max_cm") is not None else None,
            "thumbs": [thumb_by_day[k]] if k in thumb_by_day else [],
            "cm_passages": cm_by_day.get(k, []),
            "hss_track_ids": hss_by_day.get(k, []),
        })
    return {"month": key, "days": days}


@router.get("/coronal_holes/grouped")
def list_grouped_holes(month: str = Query(None), rotations: int = Query(PREDICTION_ROTATIONS, ge=1, le=12)):
    """Observed coronal holes (tracks) and recurrence predictions for one month.

    Each observed hole carries its central-meridian passage and the usual
    high-speed-stream window 2-4 days later. Predictions repeat a hole's
    passage every 27.2753 days until a later rotation observed it again.
    """
    bounds = _month_bounds(month)
    if bounds is None:
        return {"error": "Invalid month format. Use YYYY-MM"}
    first, last, key = bounds
    now = datetime.now(timezone.utc)
    window_start = first - timedelta(days=HSS_DELAY_DAYS[1])
    observed_rows = _query(TRACK_SELECT + """ WHERE t.cm_passage >= %s AND t.cm_passage < %s
                           ORDER BY t.cm_passage""", (_naive(window_start), _naive(last)))
    lookback = first - timedelta(days=ROTATION_DAYS * rotations + HSS_DELAY_DAYS[1])
    base_rows = _query(TRACK_SELECT + """ WHERE t.cm_passage >= %s AND t.cm_passage < %s
                       AND t.max_area_frac >= %s ORDER BY t.cm_passage""",
                       (_naive(lookback), _naive(min(last, now)), PREDICTION_MIN_AREA))
    successors = {r["previous_track_id"] for r in _query(
        "SELECT previous_track_id FROM coronal_hole_tracks WHERE previous_track_id IS NOT NULL AND last_seen >= %s",
        (_naive(lookback),))}
    latest = _query("SELECT MAX(timestamp) AS ts FROM coronal_hole_frames")
    observed_until = _utc(latest[0]["ts"]) if latest and latest[0]["ts"] else now

    predictions = []
    for t in base_rows:
        if t["id"] in successors:
            continue  # a later rotation already observed this hole; it predicts onward
        cm = _utc(t["cm_passage"])
        for k in range(1, rotations + 1):
            pred = cm + timedelta(days=ROTATION_DAYS * k)
            if pred <= observed_until:
                continue
            if pred < window_start or pred >= last:
                continue
            hs, he = _hss(pred)
            base = _track_out(t)
            predictions.append({
                **base,
                "predicted": True,
                "rotation_offset": k,
                "ref_cm_passage": base["cm_passage"],
                "cm_passage": _iso(pred),
                "hss_start": hs,
                "hss_end": he,
                "confidence": round(max(0.2, 0.85 - 0.12 * (k - 1)), 2),
            })
    predictions.sort(key=lambda p: p["cm_passage"])
    return {
        "month": key,
        "observed_until": _iso(observed_until),
        "hss_delay_days": list(HSS_DELAY_DAYS),
        "observed": [_track_out(t) for t in observed_rows],
        "predictions": predictions,
    }
