"""Coronal hole tracking in Carrington coordinates (pure logic, no I/O).

A track is one coronal hole followed across the disk. A region from a new
frame joins the active track whose footprint it overlaps (coronal_hole_footprint),
so a hole that grows, shrinks or splits keeps its identity while it is visible.
Fragments of one hole join the same track; a region that covers two tracks
merges them. Rows stored without a footprint use a disc of the same area. A
new track looks one rotation back for the track it most likely recurs from.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

import coronal_hole_footprint as fp
from coronal_hole_detection import CARRINGTON_SYNODIC_DAYS, angular_distance_deg

ACTIVE_GAP = timedelta(days=3)        # a track survives data gaps up to this long
RECURRENCE_WINDOW_DAYS = (CARRINGTON_SYNODIC_DAYS - 7.0, CARRINGTON_SYNODIC_DAYS + 7.0)
RECURRENCE_MATCH_DEG = 20.0
SWPC_MATCH_DEG = 15.0
ASSIGN_MIN_SHARE = 0.2     # overlap / smaller footprint needed to continue a track
MERGE_MIN_SHARE = 0.35     # ... needed for one region to merge a second track into the first
SWPC_MIN_SHARE = 0.3       # share of a track (or of the SWPC area) that must coincide


def angular_radius_deg(area_frac: float) -> float:
    """Angular radius of a spherical cap covering `area_frac` of a hemisphere."""
    return math.degrees(math.acos(max(-1.0, min(1.0, 1.0 - max(area_frac, 0.0)))))


@dataclass(eq=False)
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
    footprint: np.ndarray | None = field(default=None, repr=False)       # latest observation
    footprint_prev: np.ndarray | None = field(default=None, repr=False)  # the observation before


@dataclass(eq=False)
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
    footprint: np.ndarray | None = field(default=None, repr=False)


@dataclass
class Assignment:
    region_key: int
    track_index: int                 # index into the returned tracks list


@dataclass
class TrackUpdate:
    tracks: list[TrackState]
    assignments: list[Assignment] = field(default_factory=list)
    new_indices: list[int] = field(default_factory=list)
    merges: list[tuple[int, int]] = field(default_factory=list)   # (absorbed index, surviving index)


def region_grid(reg: RegionObs) -> np.ndarray:
    if reg.footprint is not None and reg.footprint.any():
        return reg.footprint
    return fp.disc(reg.lat_deg, reg.carrington_lon, angular_radius_deg(reg.area_frac))


def track_grid(t: TrackState) -> np.ndarray:
    grids = [g for g in (t.footprint, t.footprint_prev) if g is not None and g.any()]
    if grids:
        return np.logical_or.reduce(grids)
    return fp.disc(t.lat_deg, t.carrington_lon, angular_radius_deg(t.area_frac))


def _preferred(tracks: list[TrackState], indices: list[int]) -> int:
    """The track that keeps its identity in a merge: SWPC-numbered, then oldest."""
    return min(indices, key=lambda i: (tracks[i].swpc_number is None, tracks[i].first_seen,
                                       tracks[i].id is None, tracks[i].id or 0))


def absorb(winner: TrackState, loser: TrackState) -> None:
    """Fold `loser` into `winner` (both describe one hole)."""
    winner.first_seen = min(winner.first_seen, loser.first_seen)
    winner.last_seen = max(winner.last_seen, loser.last_seen)
    winner.max_area_frac = max(winner.max_area_frac, loser.max_area_frac)
    if loser.best_abs_lon < winner.best_abs_lon:
        winner.best_abs_lon, winner.best_frame_id = loser.best_abs_lon, loser.best_frame_id
        winner.cm_passage = loser.cm_passage
        if loser.polarity in ("+", "-"):
            winner.polarity, winner.b_mean_g = loser.polarity, loser.b_mean_g
    if winner.polarity is None:
        winner.polarity, winner.b_mean_g = loser.polarity, loser.b_mean_g
    if winner.previous_track_id is None:
        winner.previous_track_id = loser.previous_track_id
    if winner.swpc_number is None:
        winner.swpc_number, winner.swpc_source = loser.swpc_number, loser.swpc_source
    for attr in ("footprint", "footprint_prev"):
        a, b = getattr(winner, attr), getattr(loser, attr)
        setattr(winner, attr, b if a is None else (a if b is None else a | b))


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
    grids = {i: track_grid(out.tracks[i]) for i in active}
    reach = {i: fp.dilate(g, fp.MATCH_DILATE_CELLS) for i, g in grids.items()}
    per_track: dict[int, list[RegionObs]] = {}
    for reg in sorted(regions, key=lambda r: r.area_frac, reverse=True):
        rg = region_grid(reg)
        size = fp.cells(rg)
        shares = {}
        for i in active:
            share = fp.overlap(rg, reach[i]) / max(1, min(size, fp.cells(grids[i])))
            if share >= ASSIGN_MIN_SHARE:
                shares[i] = share
        if not shares:
            t = TrackState(id=None, first_seen=when, last_seen=when, carrington_lon=reg.carrington_lon,
                           lat_deg=reg.lat_deg, area_frac=reg.area_frac,
                           carrington_rotation=carrington_rotation)
            t.previous_track_id = find_previous_rotation(t, history or [])
            out.tracks.append(t)
            best = len(out.tracks) - 1
            out.new_indices.append(best)
            active.append(best)
            grids[best] = rg
            reach[best] = fp.dilate(rg, fp.MATCH_DILATE_CELLS)
        else:
            best = max(shares, key=shares.get)
            covered = [i for i, sh in shares.items() if i == best or sh >= MERGE_MIN_SHARE]
            if len(covered) > 1:
                best = _preferred(out.tracks, covered)
                for i in covered:
                    if i != best:
                        _merge_in_frame(out, active, grids, reach, per_track, i, best)
        per_track.setdefault(best, []).append(reg)
        out.assignments.append(Assignment(region_key=reg.key, track_index=best))

    for i, regs in per_track.items():
        update_track(out.tracks[i], regs, when, frame_id)
    return out


def _merge_in_frame(out: TrackUpdate, active, grids, reach, per_track, loser: int, winner: int) -> None:
    absorb(out.tracks[winner], out.tracks[loser])
    out.merges.append((loser, winner))
    active.remove(loser)
    grids[winner] = grids[winner] | grids.pop(loser)
    reach[winner] = reach[winner] | reach.pop(loser)
    per_track.setdefault(winner, []).extend(per_track.pop(loser, []))
    for a in out.assignments:
        if a.track_index == loser:
            a.track_index = winner


def set_position(track: TrackState, regs: list[RegionObs]) -> bool:
    """Area-weighted position, area and footprint of all parts seen in one frame."""
    area = sum(r.area_frac for r in regs)
    if area <= 0:
        return False
    sx = sum(math.cos(math.radians(r.carrington_lon)) * r.area_frac for r in regs)
    sy = sum(math.sin(math.radians(r.carrington_lon)) * r.area_frac for r in regs)
    track.carrington_lon = math.degrees(math.atan2(sy, sx)) % 360.0
    track.lat_deg = sum(r.lat_deg * r.area_frac for r in regs) / area
    track.area_frac = area
    track.max_area_frac = max(track.max_area_frac, area)
    track.footprint = np.logical_or.reduce([region_grid(r) for r in regs])
    return True


def update_track(track: TrackState, regs: list[RegionObs], when: datetime, frame_id: int | None = None) -> None:
    previous = track.footprint
    if not set_position(track, regs):
        return
    track.footprint_prev = previous
    area = track.area_frac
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


def swpc_footprint_matches(ref_grid: np.ndarray, map_time: datetime,
                           tracks: list[TrackState]) -> list[TrackState]:
    """Tracks alive around `map_time` that lie inside one SWPC hole area (all its parts)."""
    reach = fp.dilate(ref_grid, fp.MATCH_DILATE_CELLS)
    ref_cells = max(1, fp.cells(ref_grid))
    out = []
    for t in tracks:
        if not (t.first_seen - timedelta(days=1) <= map_time <= t.last_seen + timedelta(days=1)):
            continue
        g = track_grid(t)
        o = fp.overlap(g, reach)
        if o / max(1, fp.cells(g)) >= SWPC_MIN_SHARE or o / ref_cells >= SWPC_MIN_SHARE:
            out.append(t)
    return out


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
