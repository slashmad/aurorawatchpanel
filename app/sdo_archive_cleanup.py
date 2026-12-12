# app/sdo_archive_cleanup.py
"""Remove SDO frames left on disk for days that already have a timelapse video.

fetch_timelapse.py archives a day as one video per channel and deletes its
frames. Before 2026-12-05 the daily backfill could download a day again after
that, so frames stayed on disk next to a video that is often incomplete.

For each such day (never yesterday or today):
  - the video has at least as many frames as the disk: delete the frames;
  - the disk has more frames: encode a new video from them, replace the old
    one, then delete the frames.

Run on the TrueNAS host from the app folder, like the timelapse job:

    python3 sdo_archive_cleanup.py                    # read-only plan
    python3 sdo_archive_cleanup.py --apply            # do it
    python3 sdo_archive_cleanup.py --apply --channel SDO_211 --until 2026-11-30
"""
import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fetch_timelapse as tl
from utils import log

FFMPEG_IMAGE = "jrottenberg/ffmpeg:4.4-ubuntu"
# A video this small that ffprobe cannot read is a failed run (0 MB files exist).
BROKEN_VIDEO_BYTES = 1_000_000
FRAME_RE = re.compile(r"_(\d{8})T\d{6}Z?(_thumb)?\.jpg$")


class DayPlan(object):
    def __init__(self, channel, day, frames, nbytes, video):
        self.channel = channel
        self.day = day            # "YYYYMMDD"
        self.frames = frames      # frame paths (thumbnails included in `extra`)
        self.extra = []           # thumbnails of that day
        self.nbytes = nbytes
        self.video = video
        self.video_frames = None
        self.action = None        # "delete" | "re-encode" | "skip"


def video_path(channel, day):
    return tl.VIDEO_ROOT / channel / day[:4] / day[4:6] / "{}_{}.mp4".format(channel, day)


def scan_channel(channel, until_day):
    """Days of `channel` before `until_day` that have frames on disk and a video."""
    image_dir = tl.IMAGE_ROOT / channel
    prefix = channel + "_"
    days = {}
    with os.scandir(str(image_dir)) as it:
        for entry in it:
            name = entry.name
            if not name.startswith(prefix) or not name.endswith(".jpg"):
                continue
            m = FRAME_RE.search(name)
            if not m or m.group(1) >= until_day:
                continue
            thumb = m.group(2) is not None
            day = m.group(1)
            plan = days.get(day)
            if plan is None:
                video = video_path(channel, day)
                if not video.exists():
                    days[day] = False
                    continue
                plan = days[day] = DayPlan(channel, day, [], 0, video)
            elif plan is False:
                continue
            if thumb:
                plan.extra.append(Path(entry.path))
            else:
                plan.frames.append(Path(entry.path))
                plan.nbytes += entry.stat().st_size
    return [p for _, p in sorted(days.items()) if p]


def probe_frames(video):
    """Frame count of a video (ffprobe in the same image the timelapse uses)."""
    cmd = ["docker", "run", "--rm", "-v", "{}:/v:ro".format(video.parent.absolute()), "--entrypoint", "ffprobe",
           FFMPEG_IMAGE, "-v", "error", "-select_streams", "v:0", "-count_packets",
           "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", "/v/" + video.name]
    out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return int(out.stdout.decode().strip().splitlines()[0])


def encode(channel, day, target):
    """Encode the day's frames (no thumbnails) with the timelapse settings into `target`."""
    image_dir = tl.IMAGE_ROOT / channel
    cmd = ["docker", "run", "--rm",
           "-v", "{}:/images:ro".format(image_dir.absolute()),
           "-v", "{}:/vacam:rw".format(target.parent.absolute()),
           FFMPEG_IMAGE, "-y", "-framerate", "25", "-pattern_type", "glob",
           "-i", "/images/{}_{}T*Z.jpg".format(channel, day),
           "-c:v", "libx264", "-crf", "26", "-preset", "slow", "-vf", "format=yuv420p",
           "/vacam/" + target.name]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)


def decide(plan, probe=probe_frames):
    try:
        plan.video_frames = probe(plan.video)
    except (subprocess.CalledProcessError, ValueError, IndexError, OSError) as exc:
        if plan.video.stat().st_size < BROKEN_VIDEO_BYTES:
            plan.video_frames = 0      # an unreadable stub: build the video from the frames
        else:
            log("[{}] {}: could not read the video ({}); skipped".format(plan.channel, plan.day, exc))
            plan.action = "skip"
            return plan
    plan.action = "delete" if plan.video_frames >= len(plan.frames) else "re-encode"
    return plan


def apply_plan(plan, probe=probe_frames, encoder=encode):
    """Carry out one day's plan. Returns the number of deleted files."""
    if plan.action == "skip":
        return 0
    if plan.action == "re-encode":
        tmp = plan.video.with_name(plan.video.stem + ".regen.mp4")
        try:
            encoder(plan.channel, plan.day, tmp)
            new_frames = probe(tmp)
        except (subprocess.CalledProcessError, ValueError, IndexError, OSError) as exc:
            log("[{}] {}: re-encode failed ({}); frames kept".format(plan.channel, plan.day, exc))
            if tmp.exists():
                tmp.unlink()
            return 0
        if new_frames < len(plan.frames):
            log("[{}] {}: new video has {} of {} frames; frames kept".format(
                plan.channel, plan.day, new_frames, len(plan.frames)))
            tmp.unlink()
            return 0
        os.replace(str(tmp), str(plan.video))
        log("[{}] {}: video re-encoded ({} -> {} frames)".format(
            plan.channel, plan.day, plan.video_frames, new_frames))
    deleted = 0
    for f in plan.frames + plan.extra:
        try:
            f.unlink()
            deleted += 1
        except OSError as exc:
            log("  could not delete {}: {}".format(f, exc))
    log("[{}] {}: deleted {} files ({:.1f} GB)".format(plan.channel, plan.day, deleted, plan.nbytes / 1e9))
    return deleted


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="re-encode and delete (default: plan only)")
    ap.add_argument("--channel", help="one channel, e.g. SDO_211")
    ap.add_argument("--until", help="only days before this date (YYYY-MM-DD); never later than yesterday")
    args = ap.parse_args(argv)

    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y%m%d")
    until = yesterday
    if args.until:
        until = min(until, args.until.replace("-", ""))
    channels = [args.channel] if args.channel else sorted(c for c in tl.get_all_image_types() if c.startswith("SDO_"))

    total_files = total_bytes = 0
    for channel in channels:
        for plan in scan_channel(channel, until):
            decide(plan)
            print("{:<8} {}  {:>6} frames  {:>6.1f} GB  video {:>6}  -> {}".format(
                channel, plan.day, len(plan.frames), plan.nbytes / 1e9,
                plan.video_frames if plan.video_frames is not None else "?", plan.action), flush=True)
            if plan.action == "skip":
                continue
            total_files += len(plan.frames) + len(plan.extra)
            total_bytes += plan.nbytes
            if args.apply:
                apply_plan(plan)
    verb = "Removed" if args.apply else "Would remove"
    print("{} {} files, {:.1f} GB (days before {}).".format(verb, total_files, total_bytes / 1e9, until))
    return 0


if __name__ == "__main__":
    sys.exit(main())
