"""Coronal hole detection on SDO/AIA 211 images.

Pure functions only: no database, network or filesystem side effects at import.

Method (summarised from the CATCH/CHIMERA family of intensity-threshold methods):

1. Locate the solar disk by fitting a circle to the limb.
2. Remove centre-to-limb brightening by dividing by a smooth radial profile of
   the disk median.
3. Two-level threshold relative to the median disk intensity: dark seeds grow
   into a looser mask, which suppresses isolated dark noise.
4. Connected regions above a minimum deprojected area become coronal holes.
5. Pixels are converted to heliographic latitude/longitude with the B0 angle
   and to Carrington longitude with L0; areas are deprojected (1/mu).
6. Optional HMI line-of-sight magnetogram sampling gives the radial field,
   signed flux and polarity of each region.

The thresholds are calibrated for Helioviewer's byte-scaled AIA 211 images and
are heuristics, not a validated science product.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

import coronal_hole_footprint as fp

ALGORITHM_VERSION = "211-v2"   # v2: Carrington footprints per region
SOLAR_RADIUS_KM = 695_700.0
HEMISPHERE_KM2 = 2.0 * math.pi * SOLAR_RADIUS_KM ** 2
# Coronal holes rotate close to the Carrington rate as seen from Earth.
SYNODIC_DEG_PER_DAY = 360.0 / 27.2753
CARRINGTON_SYNODIC_DAYS = 27.2753
# High-speed streams typically reach Earth 2-4 days after central-meridian passage.
HSS_DELAY_DAYS = (2.0, 4.0)
WORK_SIZE = 1024
MU_MIN = 0.3                 # deprojection cap and analysis limit (about 72.5 deg from centre)
ANALYSIS_RADIUS = 0.98       # fraction of the disk radius used for detection (SWPC draws holes to the limb)
SEED_RATIO = 0.38            # seed threshold relative to the corrected disk median
GROW_RATIO = 0.52            # growth threshold relative to the corrected disk median
MAX_REGION_RATIO = 0.40      # a region's mean corrected intensity must stay below this ratio
MIN_DISK_MEDIAN = 15.0       # byte level; darker frames are treated as unusable (eclipse, missing data)
AIA_ARCSEC_PER_PX = 0.6      # Helioviewer serves full-disk AIA frames at the level-1.5 plate scale
AIA_FULL_WIDTH = 4096
EUV_LIMB_PEAK_RATIO = 1.0136 # limb-brightening peak radius / photospheric radius (measured on AIA 211)
MIN_AREA_FRACTION = 0.0015   # minimum region area as a fraction of the solar hemisphere
CLOSE_KERNEL = 5             # px at WORK_SIZE: fills small gaps inside a hole
LINK_KERNEL = 15             # px at WORK_SIZE (~25 Mm): dark areas this close count as one hole, as SWPC draws them
CM_SLICE_DEG = 7.5           # half-width of the central-meridian slice
GEOEFFECTIVE_LAT_DEG = 35.0


# ---------------------------------------------------------------------------
# Solar ephemeris (Meeus, Astronomical Algorithms, chapter 29)
# ---------------------------------------------------------------------------
def julian_day(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() / 86400.0 + 2440587.5


def solar_ephemeris(dt: datetime) -> dict:
    """Return B0, L0 (deg), P (deg) and the Carrington rotation number for an Earth observer."""
    jd = julian_day(dt)
    t = (jd - 2451545.0) / 36525.0
    theta = (jd - 2398220.0) * 360.0 / 25.38
    inc = math.radians(7.25)
    k = 73.6667 + 1.3958333 * (jd - 2396758.0) / 36525.0
    l0_sun = 280.46646 + 36000.76983 * t + 0.0003032 * t * t
    m = math.radians(357.52911 + 35999.05029 * t - 0.0001537 * t * t)
    c = ((1.914602 - 0.004817 * t - 0.000014 * t * t) * math.sin(m)
         + (0.019993 - 0.000101 * t) * math.sin(2 * m)
         + 0.000289 * math.sin(3 * m))
    omega = math.radians(125.04 - 1934.136 * t)
    lam = l0_sun + c - 0.00569 - 0.00478 * math.sin(omega)
    eps = math.radians(23.439291 - 0.0130042 * t + 0.00256 * math.cos(omega))
    lam_k = math.radians(lam - k)
    lam_r = math.radians(lam)
    b0 = math.degrees(math.asin(math.sin(lam_k) * math.sin(inc)))
    eta = math.degrees(math.atan2(-math.sin(lam_k) * math.cos(inc), -math.cos(lam_k)))
    l0 = (eta - theta) % 360.0
    x = math.atan(-math.cos(lam_r) * math.tan(eps))
    y = math.atan(-math.cos(lam_k) * math.tan(inc))
    p = math.degrees(x + y)
    approx = (jd - 2398167.4) / CARRINGTON_SYNODIC_DAYS + 1.0
    rotation = int(round(approx - (1.0 - l0 / 360.0)))
    e = 0.016708634 - 0.000042037 * t
    nu = m + math.radians(c)
    distance_au = 1.000001018 * (1 - e * e) / (1 + e * math.cos(nu))
    return {"b0": b0, "l0": l0, "p": p, "carrington_rotation": rotation,
            "distance_au": distance_au, "semi_diameter_arcsec": 959.63 / distance_au}


# ---------------------------------------------------------------------------
# Disk geometry
# ---------------------------------------------------------------------------
@dataclass
class Disk:
    cx: float
    cy: float
    r: float


def _fit_circle(xs: np.ndarray, ys: np.ndarray) -> Disk:
    a = np.column_stack([xs, ys, np.ones_like(xs)])
    b = xs * xs + ys * ys
    sol, *_ = np.linalg.lstsq(a, b, rcond=None)
    cx, cy = sol[0] / 2.0, sol[1] / 2.0
    r = math.sqrt(max(sol[2] + cx * cx + cy * cy, 1.0))
    return Disk(float(cx), float(cy), float(r))


def estimate_disk(gray: np.ndarray, expected_r: float | None = None) -> Disk:
    """Fit the EUV limb-brightening ring for the centre.

    The radius comes from `expected_r` (the ephemeris) when given, otherwise from
    the fitted ring divided by EUV_LIMB_PEAK_RATIO.
    """
    h, w = gray.shape
    cx0, cy0 = (w - 1) / 2.0, (h - 1) / 2.0
    guess_r = expected_r * EUV_LIMB_PEAK_RATIO if expected_r else 0.40 * w
    img = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), max(1.0, w / 680.0))
    radii = np.arange(0.88 * guess_r, 1.12 * guess_r, 0.5, dtype=np.float32)
    xs, ys = [], []
    for ang in np.linspace(0, 2 * math.pi, 360, endpoint=False):
        px = (cx0 + radii * math.cos(ang)).astype(np.float32).reshape(1, -1)
        py = (cy0 + radii * math.sin(ang)).astype(np.float32).reshape(1, -1)
        prof = cv2.remap(img, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)[0]
        i = int(np.argmax(prof))
        if 0 < i < len(prof) - 1:
            xs.append(float(px[0, i]))
            ys.append(float(py[0, i]))
    fallback_r = expected_r if expected_r else 0.3985 * w
    if len(xs) < 60:
        return Disk(cx0, cy0, fallback_r)
    xs_a, ys_a = np.array(xs), np.array(ys)
    disk = _fit_circle(xs_a, ys_a)
    for _ in range(3):
        res = np.abs(np.hypot(xs_a - disk.cx, ys_a - disk.cy) - disk.r)
        keep = res < max(1.0, 2.5 * float(np.median(res)))
        if keep.sum() < 60:
            break
        xs_a, ys_a = xs_a[keep], ys_a[keep]
        disk = _fit_circle(xs_a, ys_a)
    centred = abs(disk.cx - cx0) <= 0.015 * w and abs(disk.cy - cy0) <= 0.015 * h
    cx, cy = (disk.cx, disk.cy) if centred else (cx0, cy0)
    if expected_r:
        return Disk(cx, cy, float(expected_r))
    r = disk.r / EUV_LIMB_PEAK_RATIO
    if not (0.33 * w < r < 0.45 * w):
        r = fallback_r
    return Disk(cx, cy, float(r))


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------
def disk_coordinates(shape: tuple[int, int], disk: Disk, b0_deg: float) -> dict:
    """Per-pixel normalised disk coordinates, mu and heliographic lat/lon (deg)."""
    h, w = shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    x = (xx - disk.cx) / disk.r
    y = (disk.cy - yy) / disk.r
    rho2 = x * x + y * y
    on = rho2 < 1.0
    mu = np.sqrt(np.clip(1.0 - rho2, 0.0, 1.0))
    b0 = math.radians(b0_deg)
    lat = np.degrees(np.arcsin(np.clip(y * math.cos(b0) + mu * math.sin(b0), -1, 1)))
    lon = np.degrees(np.arctan2(x, mu * math.cos(b0) - y * math.sin(b0)))
    return {"x": x, "y": y, "rho": np.sqrt(rho2), "mu": mu, "on": on, "lat": lat, "lon": lon}


def heliographic_to_disk(lat_deg, lon_deg, b0_deg):
    """Inverse projection: returns normalised x, y and z (z > 0 is the visible side)."""
    lat = np.radians(lat_deg)
    lon = np.radians(lon_deg)
    b0 = math.radians(b0_deg)
    x = np.cos(lat) * np.sin(lon)
    y = np.sin(lat) * math.cos(b0) - np.cos(lat) * np.cos(lon) * math.sin(b0)
    z = np.sin(lat) * math.sin(b0) + np.cos(lat) * np.cos(lon) * math.cos(b0)
    return x, y, z


def angular_distance_deg(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(((lon2 - lon1 + 180.0) % 360.0) - 180.0)
    c = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def circular_mean_deg(values, weights) -> float:
    v = np.radians(np.asarray(values, dtype=np.float64))
    wts = np.asarray(weights, dtype=np.float64)
    return float(math.degrees(math.atan2((np.sin(v) * wts).sum(), (np.cos(v) * wts).sum())) % 360.0)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------
@dataclass
class Region:
    label: int
    pixel_count: int
    area_frac: float           # fraction of the solar hemisphere (deprojected)
    area_km2: float
    disk_frac: float           # projected fraction of the disk
    lat_deg: float
    lon_deg: float             # central-meridian distance, positive west
    carrington_lon: float
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float
    x_norm: float              # centroid in normalised image coordinates (0..1, origin top-left)
    y_norm: float
    intensity_ratio: float     # mean corrected intensity / disk median
    cm_passage: datetime
    hss_start: datetime
    hss_end: datetime
    geoeffective: bool
    b_mean_g: float | None = None
    b_abs_mean_g: float | None = None
    flux_mx: float | None = None
    flux_imbalance: float | None = None
    polarity: str | None = None
    footprint: np.ndarray | None = field(default=None, repr=False)  # Carrington grid (coronal_hole_footprint)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("footprint", None)
        for k in ("cm_passage", "hss_start", "hss_end"):
            d[k] = d[k].isoformat()
        return d


@dataclass
class Detection:
    timestamp: datetime
    disk: Disk
    b0: float
    l0: float
    carrington_rotation: int
    median_intensity: float
    seed_threshold: float
    grow_threshold: float
    total_area_frac: float
    cm_area_frac: float
    regions: list[Region] = field(default_factory=list)
    labels: np.ndarray | None = None      # region label image at WORK_SIZE
    coords: dict | None = None
    quality: str = "ok"                   # ok | dark (unusable frame) | suspect (implausibly large area)


def to_work_gray(image_bgr_or_gray: np.ndarray) -> np.ndarray:
    img = image_bgr_or_gray
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if img.shape[1] != WORK_SIZE:
        img = cv2.resize(img, (WORK_SIZE, int(round(img.shape[0] * WORK_SIZE / img.shape[1]))),
                         interpolation=cv2.INTER_AREA)
    return img


def limb_profile_correction(gray: np.ndarray, coords: dict) -> np.ndarray:
    """Remove centre-to-limb brightening with a robust power law I(mu) = a * mu**-k.

    The fit uses the 60th percentile per annulus, so a large coronal hole or
    active region in one annulus barely moves it.
    """
    mu = coords["mu"]
    on = coords["on"] & (coords["rho"] <= ANALYSIS_RADIUS)
    g = gray.astype(np.float64)
    edges = np.linspace(0.0, ANALYSIS_RADIUS, 31)
    logs_mu, logs_i = [], []
    for a, b in zip(edges[:-1], edges[1:]):
        sel = on & (coords["rho"] >= a) & (coords["rho"] < b)
        if sel.sum() < 20:
            continue
        level = float(np.percentile(g[sel], 60))
        if level <= 1.0:
            continue
        logs_mu.append(math.log(float(np.median(mu[sel]))))
        logs_i.append(math.log(level))
    if len(logs_mu) < 8:
        return g
    slope, _ = np.polyfit(np.array(logs_mu), np.array(logs_i), 1)
    k = float(np.clip(-slope, 0.0, 1.0))
    return g * np.power(np.maximum(mu, MU_MIN), k)


def _components(lab: np.ndarray, n: int):
    """Flat pixel indices of each labelled component 1..n-1 (one sort, no per-label scans)."""
    flat = lab.ravel()
    order = np.argsort(flat, kind="stable")
    bounds = np.searchsorted(flat[order], np.arange(n + 1))
    for i in range(1, n):
        idx = order[bounds[i]:bounds[i + 1]]
        if idx.size:
            yield idx


def detect(image: np.ndarray, timestamp: datetime, *, seed_ratio: float = SEED_RATIO,
           grow_ratio: float = GROW_RATIO, min_area_frac: float = MIN_AREA_FRACTION,
           max_region_ratio: float = MAX_REGION_RATIO, ephemeris: dict | None = None,
           use_ephemeris_radius: bool = True) -> Detection:
    """Detect coronal holes. `use_ephemeris_radius` assumes a full-disk Helioviewer AIA frame."""
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    gray = to_work_gray(image)
    eph = ephemeris or solar_ephemeris(timestamp)
    expected_r = None
    if use_ephemeris_radius:
        expected_r = eph["semi_diameter_arcsec"] / AIA_ARCSEC_PER_PX * gray.shape[1] / AIA_FULL_WIDTH
    disk = estimate_disk(gray, expected_r)
    coords = disk_coordinates(gray.shape, disk, eph["b0"])
    corrected = limb_profile_correction(gray, coords)
    analysis = coords["on"] & (coords["rho"] <= ANALYSIS_RADIUS)
    median = float(np.median(corrected[analysis])) if analysis.any() else 0.0
    seed_t = seed_ratio * median
    grow_t = grow_ratio * median
    if median < MIN_DISK_MEDIAN:
        return Detection(timestamp=timestamp, disk=disk, b0=eph["b0"], l0=eph["l0"],
                         carrington_rotation=eph["carrington_rotation"], median_intensity=median,
                         seed_threshold=seed_t, grow_threshold=grow_t, total_area_frac=0.0,
                         cm_area_frac=0.0, regions=[], labels=np.zeros(gray.shape, np.int32),
                         coords=coords, quality="dark")

    grow = ((corrected < grow_t) & analysis).astype(np.uint8)
    grow = cv2.morphologyEx(grow, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (CLOSE_KERNEL, CLOSE_KERNEL)))
    grow = cv2.morphologyEx(grow, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    grow &= analysis.astype(np.uint8)
    seeds = (corrected < seed_t) & analysis

    n, lab = cv2.connectedComponents(grow, connectivity=8)
    mu = np.maximum(coords["mu"], MU_MIN)
    weight = np.where(analysis, 1.0 / mu, 0.0)
    r2 = disk.r * disk.r
    hemisphere_px = 2.0 * math.pi * r2
    seeds_flat = seeds.ravel()
    weight_flat = weight.ravel()
    corrected_flat = corrected.ravel()

    # 1) Keep dark areas that qualify on their own: seeded, large enough, dark enough on average.
    valid = np.zeros(gray.shape, np.uint8)
    for idx in _components(lab, n):
        if not seeds_flat[idx].any():
            continue
        if float(weight_flat[idx].sum()) / hemisphere_px < min_area_frac:
            continue
        if median and float(corrected_flat[idx].mean() / median) > max_region_ratio:
            continue
        valid.ravel()[idx] = 1
    # 2) Qualifying areas within LINK_KERNEL of each other form one hole (as SWPC draws them).
    #    Rejected dim specks are never pulled in.
    if LINK_KERNEL > 1:
        linked = cv2.dilate(valid, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (LINK_KERNEL, LINK_KERNEL)))
        n, lab = cv2.connectedComponents(linked, connectivity=8)
        lab = np.where(valid > 0, lab, 0)
    else:
        n, lab = cv2.connectedComponents(valid, connectivity=8)

    final = np.zeros(gray.shape, dtype=np.int32)
    regions: list[Region] = []
    for idx in _components(lab, n):
        wsum = float(weight_flat[idx].sum())
        area_frac = wsum / hemisphere_px
        ratio = float(corrected_flat[idx].mean() / median) if median else 1.0
        label = len(regions) + 1
        final.ravel()[idx] = label
        wts = weight_flat[idx]
        lat = coords["lat"].ravel()[idx]
        lon = coords["lon"].ravel()[idx]
        lat_c = float((lat * wts).sum() / wsum)
        lon_c = float((lon * wts).sum() / wsum)
        ys, xs = np.divmod(idx, gray.shape[1])
        cm_passage = timestamp - timedelta(days=lon_c / SYNODIC_DEG_PER_DAY)
        regions.append(Region(
            label=label,
            pixel_count=int(idx.size),
            area_frac=area_frac,
            area_km2=area_frac * HEMISPHERE_KM2,
            disk_frac=float(idx.size / (math.pi * r2)),
            lat_deg=lat_c,
            lon_deg=lon_c,
            carrington_lon=(eph["l0"] + lon_c) % 360.0,
            min_lat=float(lat.min()), max_lat=float(lat.max()),
            min_lon=float(lon.min()), max_lon=float(lon.max()),
            x_norm=float(xs.mean() / gray.shape[1]),
            y_norm=float(ys.mean() / gray.shape[0]),
            intensity_ratio=ratio,
            cm_passage=cm_passage,
            hss_start=cm_passage + timedelta(days=HSS_DELAY_DAYS[0]),
            hss_end=cm_passage + timedelta(days=HSS_DELAY_DAYS[1]),
            geoeffective=abs(lat_c) <= GEOEFFECTIVE_LAT_DEG,
            footprint=fp.close(fp.grid_from_latlon(lat, (eph["l0"] + lon) % 360.0)),
        ))

    regions.sort(key=lambda r: r.area_frac, reverse=True)
    relabel = np.zeros(len(regions) + 1, dtype=np.int32)
    for new, reg in enumerate(regions, start=1):
        relabel[reg.label] = new
        reg.label = new
    final = relabel[final]

    total = float(weight[final > 0].sum() / hemisphere_px)
    slice_mask = analysis & (np.abs(coords["lon"]) <= CM_SLICE_DEG)
    slice_w = float(weight[slice_mask].sum())
    cm_frac = float(weight[slice_mask & (final > 0)].sum() / slice_w) if slice_w else 0.0
    quality = "suspect" if total > 0.35 else "ok"
    return Detection(quality=quality, timestamp=timestamp, disk=disk, b0=eph["b0"], l0=eph["l0"],
                     carrington_rotation=eph["carrington_rotation"], median_intensity=median,
                     seed_threshold=seed_t, grow_threshold=grow_t, total_area_frac=total,
                     cm_area_frac=cm_frac, regions=regions, labels=final, coords=coords)


# ---------------------------------------------------------------------------
# Magnetogram sampling
# ---------------------------------------------------------------------------
@dataclass
class Magnetogram:
    """Line-of-sight field in Gauss with its geometry (FITS conventions)."""
    data: np.ndarray           # row 0 is the bottom row (FITS order)
    timestamp: datetime
    crpix1: float              # 1-based reference pixel of the disk centre
    crpix2: float
    radius_px: float
    crota2: float
    b0: float
    pixel_cm: float            # pixel side at the solar surface, cm


def sample_magnetogram(det: Detection, mag: Magnetogram, *, polarity_min_imbalance: float = 0.15,
                       polarity_min_gauss: float = 1.0) -> None:
    """Fill b_mean_g, b_abs_mean_g, flux_mx, flux_imbalance and polarity for each region."""
    if det.labels is None or det.coords is None:
        return
    dt_days = (det.timestamp - mag.timestamp).total_seconds() / 86400.0
    on = det.labels > 0
    if not on.any():
        return
    lat = det.coords["lat"][on]
    lon = det.coords["lon"][on] - SYNODIC_DEG_PER_DAY * dt_days
    x, y, z = heliographic_to_disk(lat, lon, mag.b0)
    rot = math.radians(mag.crota2)
    # Solar north-up coordinates to detector coordinates (rotate by -CROTA2).
    xr = x * math.cos(rot) + y * math.sin(rot)
    yr = -x * math.sin(rot) + y * math.cos(rot)
    col = np.rint(mag.crpix1 - 1 + xr * mag.radius_px).astype(int)
    row = np.rint(mag.crpix2 - 1 + yr * mag.radius_px).astype(int)
    h, w = mag.data.shape
    valid = (z > MU_MIN) & (col >= 0) & (col < w) & (row >= 0) & (row < h)
    labels = det.labels[on]
    blos = np.full(lat.shape, np.nan)
    blos[valid] = mag.data[row[valid], col[valid]]
    mu = np.where(valid, np.maximum(z, MU_MIN), np.nan)
    br = blos / mu
    work_px_cm = mag.pixel_cm * mag.radius_px / det.disk.r
    area_cm2 = work_px_cm * work_px_cm / mu
    for reg in det.regions:
        sel = (labels == reg.label) & np.isfinite(br)
        if sel.sum() < 10:
            continue
        b = br[sel]
        a = area_cm2[sel]
        flux = float((b * a).sum())
        abs_flux = float((np.abs(b) * a).sum())
        reg.b_mean_g = float((b * a).sum() / a.sum())
        reg.b_abs_mean_g = float((np.abs(b) * a).sum() / a.sum())
        reg.flux_mx = flux
        reg.flux_imbalance = abs(flux) / abs_flux if abs_flux else 0.0
        if reg.flux_imbalance >= polarity_min_imbalance and abs(reg.b_mean_g) >= polarity_min_gauss:
            reg.polarity = "+" if flux > 0 else "-"
        else:
            reg.polarity = "0"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
POLARITY_BGR = {"+": (80, 80, 255), "-": (255, 190, 60), "0": (200, 200, 200), None: (120, 255, 120)}


def render_overlay(image_bgr: np.ndarray, det: Detection, size: int = WORK_SIZE) -> np.ndarray:
    """Colour image at `size` with region contours coloured by polarity."""
    img = image_bgr
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    img = cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)
    if det.labels is None:
        return img
    labels = det.labels
    if labels.shape[0] != size:
        labels = cv2.resize(labels.astype(np.uint16), (size, size), interpolation=cv2.INTER_NEAREST).astype(np.int32)
    thick = max(1, size // 512)
    for reg in det.regions:
        mask = (labels == reg.label).astype(np.uint8)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(img, contours, -1, POLARITY_BGR.get(reg.polarity, POLARITY_BGR[None]), thick, cv2.LINE_AA)
    return img
