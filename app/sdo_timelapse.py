# app/sdo_timelapse.py
"""Archive each complete SDO day as one timelapse video per channel.

fetch_images fills every day in its daily backfill, which starts at 02:00 UTC the next
day, and then records the UTC date of that run as `daily.backfill_ymd` in
.sdo_hv_state.json. A day before that date is complete ("sealed"): no backfill downloads
it again. Days older than FALLBACK_SEAL_DAYS count as sealed too, so a disabled or stuck
backfill does not stop the archive.

This service polls for sealed days that still have frames on disk and, per channel and day:

  - no video yet: encode the frames into a video;
  - a readable video with at least as many frames: keep it;
  - otherwise (fewer frames, or unreadable): encode a new video from the frames.

A new video is written to a temporary file, counted with ffprobe and moved into place only
when it holds every frame; only then are the frames deleted. A failure keeps the frames and
the day is tried again after RETRY_HOURS.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils import log

IMAGE_ROOT = Path(os.getenv("AURORA_IMAGE_ROOT", "/app/data/images"))
VIDEO_ROOT = Path(os.getenv("AURORA_TIMELAPSE_ROOT", "/app/data/suvi-timelapse"))
STATE_PATH = IMAGE_ROOT / ".sdo_hv_state.json"
POLL_SECONDS = int(os.getenv("SDO_TIMELAPSE_POLL_SECONDS", "600"))
FALLBACK_SEAL_DAYS = int(os.getenv("SDO_TIMELAPSE_FALLBACK_DAYS", "3"))
RETRY_HOURS = float(os.getenv("SDO_TIMELAPSE_RETRY_HOURS", "24"))
NICE = int(os.getenv("SDO_TIMELAPSE_NICE", "10"))

CHANNEL_PREFIX = "SDO_"
SKIP_DIRS = {"SDO_BATCH"}               # historical archive in year/month folders
FRAME_RE = re.compile(r"(\d{8})T\d{6}Z(_thumb)?\.jpg")
# The settings fetch_timelapse.py has always used, so old and new videos match.
ENCODE_ARGS = ["-c:v", "libx264", "-crf", "26", "-preset", "slow", "-vf", "format=yuv420p"]
FRAMERATE = "25"


@dataclass
class Day:
    channel: str
    day: str                                        # YYYYMMDD
    frames: list[Path] = field(default_factory=list)
    thumbs: list[Path] = field(default_factory=list)
    nbytes: int = 0


def video_path(channel: str, day: str) -> Path:
    return VIDEO_ROOT / channel / day[:4] / day[4:6] / f"{channel}_{day}.mp4"


def channels() -> list[str]:
    try:
        return sorted(d.name for d in IMAGE_ROOT.iterdir()
                      if d.is_dir() and d.name.startswith(CHANNEL_PREFIX) and d.name not in SKIP_DIRS)
    except FileNotFoundError:
        return []


def sealed_before(now: datetime | None = None) -> str:
    """YYYYMMDD: every day before it is complete and may be archived."""
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    cutoff = (today - timedelta(days=FALLBACK_SEAL_DAYS)).strftime("%Y%m%d")
    try:
        done = json.loads(STATE_PATH.read_text(encoding="utf-8")).get("daily.backfill_ymd") or ""
    except (OSError, ValueError):
        done = ""
    return min(max(cutoff, str(done)), today.strftime("%Y%m%d"))


def scan(channel: str, before: str) -> list[Day]:
    """Days of `channel` before `before` that still have frames on disk (one directory pass)."""
    prefix = channel + "_"
    days: dict[str, Day] = {}
    with os.scandir(IMAGE_ROOT / channel) as it:
        for entry in it:
            if not entry.name.startswith(prefix):
                continue
            m = FRAME_RE.fullmatch(entry.name[len(prefix):])
            if not m or m.group(1) >= before:
                continue
            d = days.setdefault(m.group(1), Day(channel, m.group(1)))
            if m.group(2):
                d.thumbs.append(Path(entry.path))
            else:
                d.frames.append(Path(entry.path))
                d.nbytes += entry.stat().st_size
    return [d for _, d in sorted(days.items()) if d.frames]


def count_frames(video: Path) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(video)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return int(out.stdout.decode().split()[0])


def encode(channel: str, day: str, target: Path) -> None:
    pattern = str(IMAGE_ROOT / channel / f"{channel}_{day}T*Z.jpg")
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-framerate", FRAMERATE,
         "-pattern_type", "glob", "-i", pattern, *ENCODE_ARGS, str(target)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)


def existing_frames(video: Path) -> int | None:
    """Frames in the current video: None without one, 0 when it cannot be read."""
    if not video.exists():
        return None
    try:
        return count_frames(video)
    except (subprocess.CalledProcessError, ValueError, IndexError, OSError):
        return 0


def archive_day(d: Day) -> bool:
    """Make sure `d` is in its video, then delete its frames. False keeps everything."""
    video = video_path(d.channel, d.day)
    old = existing_frames(video)
    if old is None or old < len(d.frames):
        tmp = VIDEO_ROOT / ".tmp" / f"{d.channel}_{d.day}.mp4"   # outside the served month folders
        tmp.parent.mkdir(parents=True, exist_ok=True)
        try:
            encode(d.channel, d.day, tmp)
            new = count_frames(tmp)
        except (subprocess.CalledProcessError, ValueError, IndexError, OSError) as exc:
            detail = exc.stderr.decode(errors="replace").strip()[-300:] if getattr(exc, "stderr", None) else exc
            log(f"[{d.channel}] {d.day}: encoding failed ({detail}); frames kept")
            tmp.unlink(missing_ok=True)
            return False
        if new < len(d.frames):
            log(f"[{d.channel}] {d.day}: new video has {new} of {len(d.frames)} frames; frames kept")
            tmp.unlink(missing_ok=True)
            return False
        video.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, video)
        verb = "video made" if old is None else f"video replaced ({old} frames before)"
        log(f"[{d.channel}] {d.day}: {verb}, {new} frames")
    deleted = 0
    for f in d.frames + d.thumbs:
        try:
            f.unlink()
            deleted += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            log(f"[{d.channel}] could not delete {f.name}: {exc}")
    log(f"[{d.channel}] {d.day}: deleted {deleted} frames ({d.nbytes / 1e9:.2f} GB)")
    return True


def run_once(failed: dict[tuple[str, str], float], now: datetime | None = None, clock=time.time) -> int:
    """One pass over every channel. Returns the number of days archived."""
    before = sealed_before(now)
    done = 0
    for channel in channels():
        for d in scan(channel, before):
            key = (channel, d.day)
            if clock() - failed.get(key, float("-inf")) < RETRY_HOURS * 3600:
                continue
            if archive_day(d):
                failed.pop(key, None)
                done += 1
            else:
                failed[key] = clock()
    return done


def main() -> None:
    try:
        os.nice(NICE)                   # encoding is heavy; the fetchers come first
    except OSError:
        pass
    log(f"SDO timelapse: archiving sealed days every {POLL_SECONDS}s from {IMAGE_ROOT} to {VIDEO_ROOT}")
    failed: dict[tuple[str, str], float] = {}
    while True:
        try:
            n = run_once(failed)
            if n:
                log(f"SDO timelapse: {n} day(s) archived")
        except Exception as exc:        # keep the service alive; the next pass retries
            log(f"SDO timelapse: pass failed: {exc}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
