# app/fetch_timelapse.py

import json
import os
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from utils import log
import sys

# Sökvägar
IMAGE_ROOT = Path("data/images")
VIDEO_ROOT = Path("data/suvi-timelapse")
# fetch_images records the UTC date of its daily backfill run here; the run on day D+1
# fills day D. Making D's video earlier would delete frames the backfill still downloads.
STATE_PATH = IMAGE_ROOT / ".sdo_hv_state.json"
WAIT_HOURS = float(os.getenv("TIMELAPSE_WAIT_HOURS", "12"))
WAIT_POLL_SECONDS = 300


def daily_backfill_done(day, today=None):
    """True when fetch_images has finished backfilling `day` (or there is nothing to wait for)."""
    today = today or datetime.now(timezone.utc).date()
    if day + timedelta(days=1) < today:
        return True                      # an older day: its backfill ran long ago
    try:
        done = json.loads(STATE_PATH.read_text(encoding="utf-8")).get("daily.backfill_ymd")
    except (OSError, ValueError):
        return True                      # no fetch_images state to wait for
    return not done or done >= (day + timedelta(days=1)).strftime("%Y%m%d")


def wait_for_daily_backfill(day, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + WAIT_HOURS * 3600
    if daily_backfill_done(day):
        return True
    log(f"Waiting for the SDO daily backfill of {day} before making videos (up to {WAIT_HOURS:g} h)")
    while not daily_backfill_done(day):
        if clock() >= deadline:
            log(f"Daily backfill of {day} not finished after {WAIT_HOURS:g} h; making videos anyway")
            return False
        sleep(WAIT_POLL_SECONDS)
    log(f"Daily backfill of {day} finished")
    return True

def generate_timelapse_for_date(date: date, image_dir: Path, video_dir: Path, image_prefix: str, ffmpeg_image: str = "jrottenberg/ffmpeg:4.4-ubuntu") -> Path:
    date_str = date.strftime("%Y%m%d")
    pattern = f"{image_prefix}{date_str}T*.jpg"
    output_file = video_dir / f"{image_prefix}{date_str}.mp4"
    video_dir.mkdir(parents=True, exist_ok=True)
    image_files = sorted(image_dir.glob(pattern))
    if not image_files:
        log(f"[{image_prefix.rstrip('_')}] No matching images: {image_dir}/{pattern}")
        return None

    cmd = [
        "docker", "run", "--rm",
        "-v", f"{image_dir.absolute()}:/images:ro",
        "-v", f"{video_dir.absolute()}:/vacam:rw",
        ffmpeg_image,
        "-framerate", "25",
        "-pattern_type", "glob",
        "-i", f"/images/{pattern}",
        "-c:v", "libx264",
        "-crf", "26",
        "-preset", "slow",
        "-vf", "format=yuv420p",
        f"/vacam/{output_file.name}"
    ]
    log(f"[{image_prefix.rstrip('_')}] Creating timelapse: {' '.join(str(x) for x in cmd)}")
    try:
        subprocess.run(cmd, check=True)
        log(f"[{image_prefix.rstrip('_')}] Timelapse created: {output_file}")
        # Delete all matching frames after successful timelapse creation (handles files added during ffmpeg run)
        deleted = 0
        for img in image_dir.glob(pattern):
            try:
                img.unlink()
                deleted += 1
            except Exception as e:
                log(f"  Could not delete {img}: {e}")
        log(f"[{image_prefix.rstrip('_')}] Deleted {deleted} frames for {pattern}")
    except subprocess.CalledProcessError as err:
        log(f"[{image_prefix.rstrip('_')}] Error in ffmpeg, images saved for troubleshooting.")
        return None
    return output_file

EXCLUDED_FOLDERS = {"synoptic", "coronal-holes", "lyckebocam"}
def get_all_image_types():
    allowed_prefixes = ("SUVI_", "SDO_")
    out = []
    for d in IMAGE_ROOT.iterdir():
        if not d.is_dir():
            continue
        name = d.name
        if name.lower() in EXCLUDED_FOLDERS:
            continue
        if name.startswith(allowed_prefixes):
            out.append(name)
    return out

if __name__ == '__main__':
    # Usage: python3 fetch_timelapse.py YYYY-MM-DD [<image_type>]
    if len(sys.argv) < 2 or len(sys.argv) > 3:
        log("Usage: fetch_timelapse.py YYYY-MM-DD [<image_type>]")
        sys.exit(1)

    date_obj = date.fromisoformat(sys.argv[1])
    y, m = date_obj.strftime("%Y"), date_obj.strftime("%m")

    # Hantera prefix/kanal
    if len(sys.argv) == 3:
        types = [sys.argv[2]]
    else:
        types = get_all_image_types()

    if any(t.startswith("SDO_") for t in types):
        wait_for_daily_backfill(date_obj)

    for img_type in types:
        image_dir = IMAGE_ROOT / img_type
        if not image_dir.exists():
            log(f"Image dir {image_dir} does not exist, skipping.")
            continue
        # Skapa output-mapp per år/månad och kanal
        video_dir = VIDEO_ROOT / img_type / y / m
        prefix = img_type + "_"
        out = generate_timelapse_for_date(date_obj, image_dir, video_dir, prefix)
        if out:
            log(f"[{prefix.rstrip('_')}] Created timelapse: {out}")
        else:
            log(f"[{prefix.rstrip('_')}] No timelapse made (missing images).")
