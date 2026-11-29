"""Coronal hole tracking in Carrington coordinates (pure logic, no I/O).

A track is one coronal hole followed across the disk. Regions from a new frame
join the nearest active track within a distance that grows with the hole's
size; fragments of one hole may join the same track. A new track looks one
rotation back for the track it most likely recurs from.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from coronal_hole_detection import CARRINGTON_SYNODIC_DAYS, angular_distance_deg

ACTIVE_GAP = timedelta(days=3)        # a track survives data gaps up to this long
BASE_MATCH_DEG = 8.0
MAX_MATCH_DEG = 30.0
RECURRENCE_WINDOW_DAYS = (CARRINGTON_SYNODIC_DAYS - 7.0, CARRINGTON_SYNODIC_DAYS + 7.0)
RECURRENCE_MATCH_DEG = 20.0
SWPC_MATCH_DEG = 15.0


def angular_radius_deg(area_frac: float) -> float:
    """Angular radius of a spherical cap covering `area_frac` of a hemisphere."""
    return math.degrees(math.acos(max(-1.0, min(1.0, 1.0 - max(area_frac, 0.0)))))


@dataclass
class TrackState:
    id: int | None
    first_seen: datetime
    last_seen: datetime
    carrington_lon: float
    lat_deg: float
    area_frac: float                 # area in the latest frame
    max_area_frac: float = 0.0
    best_abs_lon: float = 999.0      # |central-meridian distance| of the best (most central) view
    cm_passage: datetime | None = None
    polarity: str | None = None
    b_mean_g: float | None = None
    previous_track_id: int | None = None
    best_frame_id: int | None = None
    carrington_rotation: int | None = None
    swpc_number: int | None = None
    swpc_source: str | None = None


@dataclass
class RegionObs:
    """Minimal region view used for matching."""
    key: int                         # caller's identifier (region label or row id)
    carrington_lon: float
    lat_deg: float
    lon_deg: float
    area_frac: float
    cm_passage: datetime
    polarity: str | None = None
    b_mean_g: float | None = None


@dataclass
class Assignment:
    region_key: int
    track_index: int                 # index into the returned tracks list


@dataclass
class TrackUpdate:
    tracks: list[TrackState]
    assignments: list[Assignment] = field(default_factory=list)
    new_indices: list[int] = field(default_factory=list)


def match_threshold(region_area: float, track_area: float) -> float:
    return min(MAX_MATCH_DEG, BASE_MATCH_DEG + angular_radius_deg(region_area) + angular_radius_deg(track_area))


def assign_regions(regions: list[RegionObs], tracks: list[TrackState], when: datetime,
                   history: list[TrackState] | None = None, frame_id: int | None = None,
                   carrington_rotation: int | None = None) -> TrackUpdate:
    """Match one frame's regions to active tracks and create tracks for the rest.

    `tracks` holds candidate tracks (callers pass those seen within ACTIVE_GAP);
    `history` holds older tracks for recurrence look-up. Track objects in the
    result are updated in place; new tracks have id None.
    """
    out = TrackUpdate(tracks=list(tracks))
    active = [i for i, t in enumerate(out.tracks)
              if when - ACTIVE_GAP <= t.last_seen <= when + timedelta(minutes=1)]
    per_track: dict[int, list[RegionObs]] = {}
    for reg in sorted(regions, key=lambda r: r.area_frac, reverse=True):
        best, best_d = None, None
        for i in active:
            t = out.tracks[i]
            d = angular_distance_deg(reg.lat_deg, reg.carrington_lon, t.lat_deg, t.carrington_lon)
            if d <= match_threshold(reg.area_frac, t.area_frac) and (best_d is None or d < best_d):
                best, best_d = i, d
        if best is None:
            t = TrackState(id=None, first_seen=when, last_seen=when, carrington_lon=reg.carrington_lon,
                           lat_deg=reg.lat_deg, area_frac=reg.area_frac,
                           carrington_rotation=carrington_rotation)
            t.previous_track_id = find_previous_rotation(t, history or [])
            out.tracks.append(t)
            best = len(out.tracks) - 1
            out.new_indices.append(best)
            active.append(best)
        per_track.setdefault(best, []).append(reg)
        out.assignments.append(Assignment(region_key=reg.key, track_index=best))

    for i, regs in per_track.items():
        update_track(out.tracks[i], regs, when, frame_id)
    return out


def update_track(track: TrackState, regs: list[RegionObs], when: datetime, frame_id: int | None = None) -> None:
    area = sum(r.area_frac for r in regs)
    if area <= 0:
        return
    # Area-weighted position (circular mean for longitude).
    sx = sum(math.cos(math.radians(r.carrington_lon)) * r.area_frac for r in regs)
    sy = sum(math.sin(math.radians(r.carrington_lon)) * r.area_frac for r in regs)
    track.carrington_lon = math.degrees(math.atan2(sy, sx)) % 360.0
    track.lat_deg = sum(r.lat_deg * r.area_frac for r in regs) / area
    track.area_frac = area
    track.max_area_frac = max(track.max_area_frac, area)
    track.last_seen = max(track.last_seen, when)
    track.first_seen = min(track.first_seen, when)
    lon = sum(r.lon_deg * r.area_frac for r in regs) / area
    if abs(lon) < track.best_abs_lon:
        track.best_abs_lon = abs(lon)
        track.best_frame_id = frame_id
        main = max(regs, key=lambda r: r.area_frac)
        track.cm_passage = main.cm_passage
        if main.polarity in ("+", "-"):
            track.polarity = main.polarity
            track.b_mean_g = main.b_mean_g
    elif track.polarity is None:
        main = max(regs, key=lambda r: r.area_frac)
        if main.polarity in ("+", "-"):
            track.polarity = main.polarity
            track.b_mean_g = main.b_mean_g


def find_previous_rotation(track: TrackState, history: list[TrackState]) -> int | None:
    best, best_d = None, None
    for h in history:
        if h.id is None:
            continue
        gap = (track.first_seen - h.last_seen).total_seconds() / 86400.0
        if not (RECURRENCE_WINDOW_DAYS[0] - 14.0 <= gap <= RECURRENCE_WINDOW_DAYS[1]):
            continue
        d = angular_distance_deg(track.lat_deg, track.carrington_lon, h.lat_deg, h.carrington_lon)
        if d <= RECURRENCE_MATCH_DEG and (best_d is None or d < best_d):
            best, best_d = h.id, d
    return best


def match_swpc(lat_deg: float, carrington_lon: float, area_frac: float, map_time: datetime,
               tracks: list[TrackState]) -> TrackState | None:
    """Nearest track alive around `map_time` for an SWPC hole position."""
    best, best_d = None, None
    for t in tracks:
        if not (t.first_seen - timedelta(days=1) <= map_time <= t.last_seen + timedelta(days=1)):
            continue
        d = angular_distance_deg(lat_deg, carrington_lon, t.lat_deg, t.carrington_lon)
        limit = SWPC_MATCH_DEG + angular_radius_deg(max(area_frac, t.max_area_frac))
        if d <= limit and (best_d is None or d < best_d):
            best, best_d = t, d
    return best
