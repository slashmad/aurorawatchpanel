# app/lyckebo_label_batch.py
"""Burn the date and time into Lyckebo frames saved before the fetcher labelled them.

The fetcher labels a new frame with the web server's upload time. For older frames the
file's modification time stands in for it: the fetcher saved each frame within a minute of
the upload. When that time is more than 30 minutes from the camera's own name (frames
fetched later in a catch-up), the name read as Swedish time is used instead.

Each frame is rewritten in place with the same JPEG quality and modification time, and its
thumbnail is made again. A JPEG comment marks a labelled frame, so a second run skips it.
Frames named at or after --before (the first one the new fetcher labelled) are never touched.

Run inside the Lyckebo container:

    docker compose exec fetch_images_lyckebo python lyckebo_label_batch.py --before 20261212T133834
    docker compose exec fetch_images_lyckebo python lyckebo_label_batch.py --before 20261212T133834 --apply
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from io import BytesIO
from pathlib import Path

from PIL import Image

import fetch_images_lyckebo as ly

MARK = b"aurora-label:v1"
NAME_RE = re.compile(r"_(\d{8}T\d{6})Z\.jpg$")


def frames(before: str):
    """(path, YYYYMMDDTHHMMSS) of every full-size frame named before `before`, oldest first."""
    out = []
    for path in ly.BASE_DIR.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]/*.jpg"):
        m = NAME_RE.search(path.name)
        if m and m.group(1) < before:
            out.append((path, m.group(1)))
    return sorted(out, key=lambda x: x[1])


def label_time(path: Path, stamp: str) -> datetime:
    # The name holds the camera's clock; parse it the way the fetcher parses remote names.
    named = datetime.strptime(stamp, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    saved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return ly.capture_time(format_datetime(saved, usegmt=True), named)


def label_one(path: Path, stamp: str) -> bool:
    """Label one frame. False when it already carries the label."""
    st = path.stat()
    with Image.open(path) as im:
        if im.info.get("comment") == MARK:
            return False
        im = im.convert("RGB")
    when = label_time(path, stamp)
    ly.draw_label(im, ly.label_for(when), backdrop=True)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=90, optimize=True, progressive=True, comment=MARK)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(buf.getvalue())
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, path)
    thumb = path.parent / "thumbs" / f"{path.stem}_thumb{path.suffix}"
    if not thumb.exists():
        thumb = path.parent / "thumbs" / path.name
    if thumb.exists():
        ly.create_thumbnail(path, thumb, max_width=ly.THUMB_WIDTH, quality=ly.THUMB_QUALITY)
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", required=True, help="first frame the fetcher labelled, YYYYMMDDTHHMMSS")
    ap.add_argument("--apply", action="store_true", help="rewrite the frames (default: list only)")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many frames")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"\d{8}T\d{6}", args.before):
        ap.error("--before must look like 20261212T133834")

    todo = frames(args.before)
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(todo)} frames before {args.before} in {ly.BASE_DIR}", flush=True)
    if not args.apply:
        for path, stamp in todo[:3] + todo[-3:]:
            print(f"  {path.name}: {ly.label_for(label_time(path, stamp))}")
        print("List only; add --apply to label them.")
        return 0
    done = skipped = failed = 0
    for i, (path, stamp) in enumerate(todo, 1):
        try:
            if label_one(path, stamp):
                done += 1
            else:
                skipped += 1
        except Exception as exc:                # one bad file must not stop the batch
            failed += 1
            print(f"  {path.name}: {exc}", flush=True)
        if i % 1000 == 0:
            print(f"{i}/{len(todo)}: {done} labelled, {skipped} already labelled, {failed} failed", flush=True)
    print(f"Done: {done} labelled, {skipped} already labelled, {failed} failed.", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
