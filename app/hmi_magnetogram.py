"""Hourly SDO/HMI near-real-time line-of-sight magnetograms from JSOC.

JSOC publishes `hmi.M_720s_nrt` as 1024x1024 Rice-compressed FITS (~1 MB) once
per hour, typically one to two hours behind real time. Files are cached under
`/app/data/hmi/YYYY/MM/DD/` and never deleted by this module.
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from coronal_hole_detection import Magnetogram

JSOC_BASE = "https://jsoc1.stanford.edu/data/hmi/fits"
CACHE_DIR = Path(os.getenv("AURORA_HMI_DIR", "/app/data/hmi"))
USER_AGENT = "aurora-watch-panel/1.0 (coronal hole analysis)"
MAX_OFFSET_HOURS = 3
SOLAR_RADIUS_M = 6.957e8


def file_name(hour: datetime) -> str:
    return f"hmi.M_720s_nrt.{hour:%Y%m%d_%H}0000_TAI.fits"


def relative_path(hour: datetime) -> str:
    return f"{hour:%Y/%m/%d}/{file_name(hour)}"


def candidate_hours(when: datetime, max_offset_hours: int = MAX_OFFSET_HOURS) -> list[datetime]:
    """Whole hours ordered by distance from `when`, never in the future of now."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    base = when.replace(minute=0, second=0, microsecond=0)
    now = datetime.now(timezone.utc)
    hours = []
    for k in range(-max_offset_hours, max_offset_hours + 2):
        h = base + timedelta(hours=k)
        if h <= now:
            hours.append(h)
    hours.sort(key=lambda h: abs((h - when).total_seconds()))
    return hours


def parse_fits(path: Path) -> Magnetogram | None:
    from astropy.io import fits
    import numpy as np

    with fits.open(path, memmap=False) as hdul:
        hdu = hdul[-1]
        hd = hdu.header
        data = np.asarray(hdu.data, dtype=np.float32)
    try:
        t_obs = datetime.strptime(str(hd["T_OBS"])[:19], "%Y.%m.%d_%H:%M:%S").replace(tzinfo=timezone.utc)
        t_obs -= timedelta(seconds=37)  # TAI -> UTC
        cdelt = float(hd["CDELT1"])
        rsun_px = float(hd["RSUN_OBS"]) / cdelt
        dsun = float(hd["DSUN_OBS"])
        mag = Magnetogram(
            data=data, timestamp=t_obs, crpix1=float(hd["CRPIX1"]), crpix2=float(hd["CRPIX2"]),
            radius_px=rsun_px, crota2=float(hd.get("CROTA2", 0.0) or 0.0), b0=float(hd["CRLT_OBS"]),
            pixel_cm=math.radians(cdelt / 3600.0) * (dsun - SOLAR_RADIUS_M) * 100.0,
        )
    except (KeyError, ValueError, TypeError):
        return None
    # Reject frames that are mostly missing on the disk.
    h, w = data.shape
    yy, xx = np.ogrid[:h, :w]
    disk = (xx - (mag.crpix1 - 1)) ** 2 + (yy - (mag.crpix2 - 1)) ** 2 <= (0.95 * mag.radius_px) ** 2
    finite = np.isfinite(data[disk])
    if finite.mean() < 0.9:
        return None
    return mag


def download(hour: datetime, cache_dir: Path, session=None, timeout: int = 60) -> Path | None:
    import requests

    target = cache_dir / relative_path(hour)
    if target.exists() and target.stat().st_size > 0:
        return target
    url = f"{JSOC_BASE}/{relative_path(hour)}"
    s = session or requests
    resp = s.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    if not resp.content.startswith(b"SIMPLE"):
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    tmp.write_bytes(resp.content)
    tmp.replace(target)
    return target


def nearest_magnetogram(when: datetime, cache_dir: Path = CACHE_DIR, *, fetch: bool = True,
                        max_offset_hours: int = MAX_OFFSET_HOURS, log=print) -> Magnetogram | None:
    """Closest usable magnetogram within `max_offset_hours`, from cache or JSOC."""
    for hour in candidate_hours(when, max_offset_hours):
        path = cache_dir / relative_path(hour)
        try:
            if not path.exists():
                if not fetch:
                    continue
                path = download(hour, cache_dir)
                if path is None:
                    continue
            mag = parse_fits(path)
            if mag is not None:
                return mag
        except Exception as exc:  # network or decode failure: try the next hour
            log(f"HMI {hour:%Y-%m-%d %H}h unavailable: {exc}")
    return None
