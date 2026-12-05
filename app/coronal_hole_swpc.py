"""Official SWPC coronal hole numbers from the Solar Synoptic Map.

SWPC publishes the map only as a scanned drawing. A coronal hole is labelled
with its number, a polarity sign underneath and the analyst's confidence 1-4
("14 / +/4"). Machine-drawn maps fill holes in black with typed white labels;
those are read automatically (tesseract). Hand-drawn pencil maps cannot be read
reliably, so their numbers are entered with the `link` command. Each stored
number keeps its source: 'auto' or 'manual'.

    python coronal_hole_swpc.py ingest --file /app/data/images/Synoptic/Synoptic_20261127T220108Z.jpg
    python coronal_hole_swpc.py ingest-dir --since 2026-11-01
    python coronal_hole_swpc.py tracks --days 5
    python coronal_hole_swpc.py link --track 123 --number 14 [--polarity +] [--confidence 4]
"""
from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

import coronal_hole_footprint as fp
from coronal_hole_detection import solar_ephemeris

SYNOPTIC_DIR = Path(os.getenv("AURORA_IMAGE_ROOT", "/app/data/images")) / "Synoptic"
FILE_RE = re.compile(r"^Synoptic_(\d{8}T\d{6})Z\.jpg$")
DARK_LEVEL = 70
MIN_BLOB_DISK_FRAC = 0.0008


@dataclass
class SwpcHole:
    number: int | None
    polarity: str | None
    confidence: int | None
    ocr_text: str
    x: float          # normalised disk coordinates, solar north up, west positive
    y: float
    disk_frac: float
    footprint: np.ndarray | None = None   # Carrington grid of the whole drawn area


@dataclass
class SwpcMap:
    timestamp: datetime
    filename: str
    format: str       # filled | handdrawn | unknown
    disk: tuple[float, float, float] | None
    holes: list[SwpcHole]


def find_disk(gray: np.ndarray) -> tuple[float, float, float] | None:
    h, w = gray.shape
    scale = 1000.0 / w
    small = cv2.resize(gray, (1000, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    circles = cv2.HoughCircles(blur, cv2.HOUGH_GRADIENT, dp=1.5, minDist=500, param1=80, param2=40,
                               minRadius=int(0.27 * 1000), maxRadius=int(0.33 * 1000))
    if circles is None:
        return None
    x, y, r = circles[0][0]
    return float(x / scale), float(y / scale), float(r / scale)


def filled_blobs(gray: np.ndarray, disk: tuple[float, float, float]):
    """Large solid black areas inside the disk (machine-filled coronal holes)."""
    cx, cy, r = disk
    h, w = gray.shape
    yy, xx = np.ogrid[:h, :w]
    inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= (r * 1.005) ** 2
    dark = ((gray < DARK_LEVEL) & inside).astype(np.uint8)
    k = max(5, int(round(r / 140.0)) | 1)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(dark, 8)
    blobs = []
    for i in range(1, n):
        frac = stats[i, cv2.CC_STAT_AREA] / (math.pi * r * r)
        if frac >= MIN_BLOB_DISK_FRAC:
            blobs.append((lab == i, frac, cent[i]))
    return blobs


def parse_label(text: str) -> tuple[int | None, str | None, int | None]:
    """'14\\n+/4' -> (14, '+', 4); a polar hole '+/4' has no number."""
    number = polarity = confidence = None
    for line in [ln.strip().replace(" ", "") for ln in text.splitlines() if ln.strip()]:
        m = re.fullmatch(r"([+-])/?([1-4])?", line)
        if m:
            polarity = m.group(1)
            confidence = int(m.group(2)) if m.group(2) else None
            continue
        # OCR drops a thin minus sign and reads the slash as '1': "-/3" becomes "13".
        # The confidence is still usable; the polarity stays unknown (HMI supplies it).
        m = re.fullmatch(r"[1/]([1-4])", line)
        if m and number is not None and confidence is None:
            confidence = int(m.group(1))
            continue
        m = re.fullmatch(r"(\d{1,3})", line)
        if m and number is None:
            number = int(m.group(1))
    return number, polarity, confidence


def ocr_blob_label(gray: np.ndarray, mask: np.ndarray, tesseract: str = "tesseract") -> str:
    """Read white text enclosed by a filled blob."""
    filled = mask.astype(np.uint8)
    contours, _ = cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull = np.zeros_like(filled)
    cv2.drawContours(hull, contours, -1, 1, thickness=cv2.FILLED)
    text_px = (hull > 0) & (gray > 180)
    ys, xs = np.nonzero(text_px)
    if xs.size < 30:
        return ""
    pad = 12
    x0, x1 = max(0, xs.min() - pad), min(gray.shape[1], xs.max() + pad)
    y0, y1 = max(0, ys.min() - pad), min(gray.shape[0], ys.max() + pad)
    crop = np.where(text_px[y0:y1, x0:x1], 0, 255).astype(np.uint8)
    ok, png = cv2.imencode(".png", crop)
    if not ok:
        return ""
    try:
        res = subprocess.run([tesseract, "stdin", "stdout", "--psm", "6", "-c",
                              "tessedit_char_whitelist=0123456789+-/"],
                             input=png.tobytes(), capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout.decode("utf-8", "replace").strip()


def parse_map(path: Path, when: datetime | None = None, ocr=ocr_blob_label) -> SwpcMap:
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if when is None:
        m = FILE_RE.match(path.name)
        when = (datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
                if m else datetime.now(timezone.utc))
    if gray is None:
        return SwpcMap(when, path.name, "unknown", None, [])
    disk = find_disk(gray)
    if disk is None:
        return SwpcMap(when, path.name, "unknown", None, [])
    cx, cy, r = disk
    holes = []
    for mask, frac, (bx, by) in filled_blobs(gray, disk):
        text = ocr(gray, mask)
        number, polarity, confidence = parse_label(text)
        holes.append(SwpcHole(number, polarity, confidence, text[:64], (bx - cx) / r, (cy - by) / r, float(frac),
                              blob_footprint(mask, disk, when)))
    return SwpcMap(when, path.name, "filled" if holes else "handdrawn", disk, holes)


def _heliographic(x, y, when: datetime):
    """Normalised disk x (west) and y (north) to (lat, central-meridian lon, Carrington lon).

    The drawing is oriented with solar north up (verified against AIA 211 on 2026-11-27/28).
    """
    eph = solar_ephemeris(when)
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    rho2 = np.minimum(x * x + y * y, 0.999)
    z = np.sqrt(1.0 - rho2)
    b0 = math.radians(eph["b0"])
    lat = np.degrees(np.arcsin(np.clip(y * math.cos(b0) + z * math.sin(b0), -1.0, 1.0)))
    lon = np.degrees(np.arctan2(x, z * math.cos(b0) - y * math.sin(b0)))
    return lat, lon, (eph["l0"] + lon) % 360.0, z


def blob_footprint(mask: np.ndarray, disk: tuple[float, float, float], when: datetime) -> np.ndarray:
    cx, cy, r = disk
    ys, xs = np.nonzero(mask)
    step = max(1, xs.size // 200_000)      # a dense sample is plenty for 2-degree cells
    lat, _, carr, _ = _heliographic((xs[::step] - cx) / r, (cy - ys[::step]) / r, when)
    return fp.close(fp.grid_from_latlon(lat, carr))


def hole_position(hole: SwpcHole, when: datetime) -> tuple[float, float, float, float]:
    """(lat, central-meridian lon, Carrington lon, hemisphere area fraction) of the label centroid."""
    lat, lon, carr, z = _heliographic(hole.x, hole.y, when)
    return float(lat), float(lon), float(carr), hole.disk_frac / (2.0 * max(float(z), 0.3))


def store_map(conn, smap: SwpcMap) -> int:
    from coronal_hole_store import naive_utc

    with conn.cursor() as cur:
        cur.execute("SELECT id FROM swpc_synoptic_maps WHERE filename=%s", (smap.filename,))
        row = cur.fetchone()
        disk = smap.disk or (None, None, None)
        if row:
            map_id = int(row["id"])
            cur.execute("""UPDATE swpc_synoptic_maps SET timestamp=%s, format=%s, disk_cx=%s, disk_cy=%s,
                           disk_r=%s, hole_count=%s WHERE id=%s""",
                        (naive_utc(smap.timestamp), smap.format, *disk, len(smap.holes), map_id))
            cur.execute("DELETE FROM swpc_synoptic_holes WHERE map_id=%s AND source='auto'", (map_id,))
        else:
            cur.execute("""INSERT INTO swpc_synoptic_maps (timestamp, filename, format, disk_cx, disk_cy, disk_r,
                           hole_count) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (naive_utc(smap.timestamp), smap.filename, smap.format, *disk, len(smap.holes)))
            map_id = int(cur.lastrowid)
        for h in smap.holes:
            lat, lon, carr, area = hole_position(h, smap.timestamp)
            cur.execute("""INSERT INTO swpc_synoptic_holes (map_id, timestamp, source, number, polarity, confidence,
                           ocr_text, lat_deg, lon_deg, carrington_lon, area_frac, footprint)
                           VALUES (%s,%s,'auto',%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (map_id, naive_utc(smap.timestamp), h.number, h.polarity, h.confidence, h.ocr_text,
                         lat, lon, carr, area, fp.encode(h.footprint)))
    return map_id


def ingest(conn, path: Path, log=print) -> SwpcMap:
    import coronal_hole_store as store

    smap = parse_map(path)
    store_map(conn, smap)
    store.link_swpc(conn, smap.timestamp - timedelta(days=2))
    numbered = ", ".join(f"{h.number}{h.polarity or ''}" for h in smap.holes if h.number) or "none"
    log(f"[SWPC] {path.name}: format={smap.format} holes={len(smap.holes)} numbered={numbered}")
    return smap


def link_manual(conn, track_id: int, number: int, polarity: str | None, confidence: int | None) -> None:
    import coronal_hole_store as store

    with conn.cursor() as cur:
        cur.execute("SELECT last_seen, lat_deg, carrington_lon, max_area_frac FROM coronal_hole_tracks WHERE id=%s",
                    (track_id,))
        t = cur.fetchone()
        if not t:
            raise SystemExit(f"Track {track_id} not found")
        cur.execute("""INSERT INTO swpc_synoptic_holes (map_id, timestamp, source, number, polarity, confidence,
                       lat_deg, lon_deg, carrington_lon, area_frac, track_id)
                       VALUES (NULL,%s,'manual',%s,%s,%s,%s,NULL,%s,%s,%s)""",
                    (t["last_seen"], number, polarity, confidence, t["lat_deg"], t["carrington_lon"],
                     t["max_area_frac"], track_id))
    store.link_swpc(conn, store.aware(t["last_seen"]) - timedelta(days=1))


def print_tracks(conn, days: float) -> None:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with conn.cursor() as cur:
        cur.execute("""SELECT id, first_seen, last_seen, lat_deg, carrington_lon, max_area_frac, polarity, b_mean_g,
                       cm_passage, swpc_number, swpc_source FROM coronal_hole_tracks WHERE last_seen >= %s
                       ORDER BY max_area_frac DESC""", (since.replace(tzinfo=None),))
        for r in cur.fetchall():
            b = f"{r['b_mean_g']:+.1f} G" if r["b_mean_g"] is not None else "-"
            swpc = f"CH {r['swpc_number']} ({r['swpc_source']})" if r["swpc_number"] else "-"
            print(f"track {r['id']:>5}  lat {r['lat_deg']:+6.1f}  carr {r['carrington_lon']:6.1f}  "
                  f"area {r['max_area_frac'] * 100:5.2f}%  pol {r['polarity'] or '?'} {b:>8}  "
                  f"CM {r['cm_passage']}  seen {r['first_seen']} .. {r['last_seen']}  SWPC {swpc}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest")
    p.add_argument("--file", type=Path, required=True)
    p = sub.add_parser("ingest-dir")
    p.add_argument("--since", required=True)
    p = sub.add_parser("tracks")
    p.add_argument("--days", type=float, default=5.0)
    p = sub.add_parser("link")
    p.add_argument("--track", type=int, required=True)
    p.add_argument("--number", type=int, required=True)
    p.add_argument("--polarity", choices=["+", "-"])
    p.add_argument("--confidence", type=int, choices=[1, 2, 3, 4])
    args = ap.parse_args(argv)

    import coronal_hole_store as store
    from detect_coronal_hole import connect, parse_date

    conn = connect()
    try:
        store.ensure_schema(conn)
        if args.cmd == "ingest":
            ingest(conn, args.file)
        elif args.cmd == "ingest-dir":
            since = parse_date(args.since)
            for f in sorted(SYNOPTIC_DIR.glob("Synoptic_*.jpg")):
                m = FILE_RE.match(f.name)
                if m and datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) >= since:
                    ingest(conn, f)
        elif args.cmd == "tracks":
            print_tracks(conn, args.days)
        else:
            link_manual(conn, args.track, args.number, args.polarity, args.confidence)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
