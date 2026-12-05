"""Coronal hole footprints on a Carrington grid (pure functions, no I/O).

A footprint is the set of grid cells a hole covers in Carrington coordinates.
Holes keep their identity by overlapping footprints rather than by centroid
distance, so a hole that grows, shrinks or splits stays one hole. SWPC map
areas use the same grid, so their numbers attach to every part they cover.

Cells are CELL_DEG wide: index = lat_row * LON_CELLS + lon_col, with lat_row 0
at -90 deg and lon_col 0 at Carrington longitude 0.
"""
from __future__ import annotations

import math

import numpy as np

CELL_DEG = 2.0
LAT_CELLS = int(180 / CELL_DEG)
LON_CELLS = int(360 / CELL_DEG)
MATCH_DILATE_CELLS = 2      # 4 deg: differential rotation over a day or two, map drawing offsets


def empty_grid() -> np.ndarray:
    return np.zeros((LAT_CELLS, LON_CELLS), dtype=bool)


def grid_from_latlon(lat_deg, carrington_lon_deg) -> np.ndarray:
    grid = empty_grid()
    lat = np.asarray(lat_deg, dtype=np.float64).ravel()
    lon = np.asarray(carrington_lon_deg, dtype=np.float64).ravel()
    if lat.size == 0:
        return grid
    rows = np.clip(((lat + 90.0) // CELL_DEG).astype(int), 0, LAT_CELLS - 1)
    cols = ((lon % 360.0) // CELL_DEG).astype(int) % LON_CELLS
    grid[rows, cols] = True
    return grid


def dilate(grid: np.ndarray, cells: int = 1) -> np.ndarray:
    """Grow by `cells` in every direction; longitude wraps, latitude does not."""
    out = grid.copy()
    for _ in range(cells):
        g = out.copy()
        g |= np.roll(out, 1, axis=1) | np.roll(out, -1, axis=1)
        g[1:] |= out[:-1]
        g[:-1] |= out[1:]
        g[1:] |= np.roll(out[:-1], 1, axis=1) | np.roll(out[:-1], -1, axis=1)
        g[:-1] |= np.roll(out[1:], 1, axis=1) | np.roll(out[1:], -1, axis=1)
        out = g
    return out


def close(grid: np.ndarray, cells: int = 1) -> np.ndarray:
    """Fill gaps between sampled cells (pixels near the limb spread over several cells)."""
    if not grid.any():
        return grid
    return ~dilate(~dilate(grid, cells), cells)


def disc(lat_deg: float, carrington_lon_deg: float, radius_deg: float) -> np.ndarray:
    """Cells within `radius_deg` of a point (for rows stored without a footprint)."""
    row_lat = -90.0 + CELL_DEG * (np.arange(LAT_CELLS) + 0.5)
    col_lon = CELL_DEG * (np.arange(LON_CELLS) + 0.5)
    p1 = math.radians(lat_deg)
    p2 = np.radians(row_lat)[:, None]
    dl = np.radians(col_lon[None, :] - carrington_lon_deg)
    c = math.sin(p1) * np.sin(p2) + math.cos(p1) * np.cos(p2) * np.cos(dl)
    grid = np.degrees(np.arccos(np.clip(c, -1.0, 1.0))) <= max(radius_deg, CELL_DEG)
    if not grid.any():
        grid = grid_from_latlon([lat_deg], [carrington_lon_deg])
    return grid


def encode(grid: np.ndarray | None) -> str | None:
    """Runs per latitude row: 'row:start-end,start-end;row:...' (end inclusive)."""
    if grid is None or not grid.any():
        return None
    parts = []
    for row in np.nonzero(grid.any(axis=1))[0]:
        cols = np.nonzero(grid[row])[0]
        breaks = np.nonzero(np.diff(cols) > 1)[0]
        starts = np.concatenate(([cols[0]], cols[breaks + 1]))
        ends = np.concatenate((cols[breaks], [cols[-1]]))
        runs = ",".join(f"{s}" if s == e else f"{s}-{e}" for s, e in zip(starts, ends))
        parts.append(f"{row}:{runs}")
    return ";".join(parts)


def decode(text: str | None) -> np.ndarray | None:
    if not text:
        return None
    grid = empty_grid()
    try:
        for part in text.split(";"):
            row, runs = part.split(":")
            r = int(row)
            for run in runs.split(","):
                s, _, e = run.partition("-")
                grid[r, int(s):int(e or s) + 1] = True
    except (ValueError, IndexError):
        return None
    return grid


def cells(grid: np.ndarray | None) -> int:
    return int(grid.sum()) if grid is not None else 0


def overlap(a: np.ndarray, b: np.ndarray) -> int:
    return int(np.count_nonzero(a & b))
