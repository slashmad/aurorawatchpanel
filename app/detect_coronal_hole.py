"""Coronal hole analysis of SDO/AIA 211 frames (replaces the AIA 193 detector).

Usage (inside the backend image, working directory /app):

    python detect_coronal_hole.py --file /app/data/images/SDO_211/SDO_211_20261128T013222Z.jpg
    python detect_coronal_hole.py --latest
    python detect_coronal_hole.py --backfill --since 2026-11-01 --until 2026-11-28 --every 60
    python detect_coronal_hole.py --rebuild-tracks --since 2026-11-01

Backfill only reads local SDO_211 files; it downloads at most one HMI
magnetogram per hour of data (about 1 MB each) unless --no-hmi is given.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IMAGE_ROOT = Path(os.getenv("AURORA_IMAGE_ROOT", "/app/data/images"))
SOURCE_DIR = IMAGE_ROOT / "SDO_211"
OVERLAY_ROOT = IMAGE_ROOT / "coronal-holes"
OVERLAY_SUBDIR = "211"
OVERLAY_SIZE = 768
FILE_RE = re.compile(r"^SDO_211_(\d{8}T\d{6})Z\.jpg$")
DEFAULT_INTERVAL_MIN = float(os.getenv("CH_INTERVAL_MINUTES", "10"))


def parse_timestamp(name: str) -> datetime | None:
    m = FILE_RE.match(name)
    if not m:
        return None
    return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)


def overlay_relative(ts: datetime) -> str:
    return f"{OVERLAY_SUBDIR}/{ts:%Y/%m/%d}/SDO_211_{ts:%Y%m%dT%H%M%S}Z_ch.jpg"


def write_overlay(img_bgr, det, ts: datetime) -> str:
    import cv2
    from PIL import Image

    import coronal_hole_detection as chd
    from image_labels import draw_label, label_text

    ov = chd.render_overlay(img_bgr, det, OVERLAY_SIZE)
    pil = Image.fromarray(cv2.cvtColor(ov, cv2.COLOR_BGR2RGB))
    draw_label(pil, label_text("SDO/AIA 211", ts), backdrop=True)
    rel = overlay_relative(ts)
    target = OVERLAY_ROOT / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    pil.save(tmp, "JPEG", quality=84, optimize=True, progressive=True)
    tmp.replace(target)
    return rel


def process_file(conn, path: Path, *, use_hmi: bool = True, min_interval_min: float = 0.0,
                 force: bool = False, track: bool = True, log=print) -> int | None:
    """Analyse one AIA 211 file. Returns the frame id, or None when skipped."""
    import cv2

    import coronal_hole_detection as chd
    import coronal_hole_store as store
    from coronal_hole_tracking import RegionObs

    ts = parse_timestamp(path.name)
    if ts is None:
        log(f"[CH] skip {path.name}: not an SDO_211 frame name")
        return None
    if not force and store.frame_exists_near(conn, ts, max(min_interval_min / 2.0, 0.01)):
        return None
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        log(f"[CH] could not read {path}")
        return None
    det = chd.detect(img, ts)
    hmi_ts = None
    if use_hmi and det.regions:
        from hmi_magnetogram import nearest_magnetogram

        mag = nearest_magnetogram(ts, log=log)
        if mag is not None:
            chd.sample_magnetogram(det, mag)
            hmi_ts = mag.timestamp
    overlay = write_overlay(img, det, ts)
    frame_id, region_ids = store.save_frame(conn, det, path.name, overlay, hmi_ts)
    if track and det.quality != "dark" and det.regions:
        obs = [RegionObs(key=rid, carrington_lon=r.carrington_lon, lat_deg=r.lat_deg, lon_deg=r.lon_deg,
                         area_frac=r.area_frac, cm_passage=r.cm_passage, polarity=r.polarity, b_mean_g=r.b_mean_g,
                         footprint=r.footprint)
               for rid, r in zip(region_ids, det.regions)]
        store.track_frame(conn, frame_id, ts, det.carrington_rotation, obs)
        store.link_swpc(conn, ts - timedelta(days=5))
    pol = ", ".join(f"{r.polarity or '?'}{r.area_frac * 100:.1f}%" for r in det.regions) or "none"
    log(f"[CH] {path.name}: quality={det.quality} total={det.total_area_frac * 100:.2f}% "
        f"cm={det.cm_area_frac * 100:.1f}% regions={pol} hmi={'yes' if hmi_ts else 'no'}")
    return frame_id


def list_sources(since: datetime | None, until: datetime | None) -> list[tuple[datetime, Path]]:
    out = []
    with os.scandir(SOURCE_DIR) as it:
        for entry in it:
            ts = parse_timestamp(entry.name)
            if ts is None or (since and ts < since) or (until and ts > until):
                continue
            out.append((ts, Path(entry.path)))
    out.sort()
    return out


def pick_every(files: list[tuple[datetime, Path]], minutes: float) -> list[tuple[datetime, Path]]:
    """One file per `minutes` bucket (the first in each bucket)."""
    chosen, last_bucket = [], None
    step = max(1.0, minutes) * 60.0
    for ts, p in files:
        bucket = int(ts.timestamp() // step)
        if bucket != last_bucket:
            chosen.append((ts, p))
            last_bucket = bucket
    return chosen


def connect():
    import pymysql
    from utils import DB

    return pymysql.connect(**DB)


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise SystemExit(f"Bad date: {s}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--file", type=Path)
    mode.add_argument("--latest", action="store_true")
    mode.add_argument("--backfill", action="store_true")
    mode.add_argument("--rebuild-tracks", action="store_true")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--every", type=float, default=60.0, help="backfill sampling in minutes (default 60)")
    ap.add_argument("--min-interval", type=float, default=DEFAULT_INTERVAL_MIN,
                    help="skip a frame when another analysed frame lies within half this many minutes")
    ap.add_argument("--no-hmi", action="store_true")
    ap.add_argument("--force", action="store_true", help="re-analyse frames that already exist")
    args = ap.parse_args(argv)

    import coronal_hole_store as store

    conn = connect()
    try:
        store.ensure_schema(conn)
        if args.file:
            process_file(conn, args.file, use_hmi=not args.no_hmi, min_interval_min=args.min_interval,
                         force=args.force)
        elif args.latest:
            files = list_sources(datetime.now(timezone.utc) - timedelta(days=2), None)
            if not files:
                print("[CH] no recent SDO_211 frames")
                return 1
            process_file(conn, files[-1][1], use_hmi=not args.no_hmi, min_interval_min=args.min_interval,
                         force=args.force)
        elif args.backfill:
            since = parse_date(args.since) or datetime.now(timezone.utc) - timedelta(days=3)
            until = parse_date(args.until)
            chosen = pick_every(list_sources(since, until), args.every)
            print(f"[CH] backfill {len(chosen)} frames from {since:%Y-%m-%d %H:%M}")
            done = 0
            for _, p in chosen:
                try:
                    if process_file(conn, p, use_hmi=not args.no_hmi, min_interval_min=args.every,
                                    force=args.force, track=False) is not None:
                        done += 1
                except Exception as exc:  # keep going; one bad frame must not stop a backfill
                    print(f"[CH] {p.name} failed: {exc}")
            print(f"[CH] backfill analysed {done} frames")
            store.rebuild_tracks(conn, since)
        else:
            store.rebuild_tracks(conn, parse_date(args.since) or datetime.now(timezone.utc) - timedelta(days=30))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
