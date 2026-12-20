"""Small geodesy helpers. Web output is always WGS84 lon/lat; SUMO works in projected metres."""
from __future__ import annotations

import math

import numpy as np

R_EARTH = 6_371_008.8


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres. Works on scalars or numpy arrays (broadcasting)."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dphi = p2 - p1
    dlmb = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlmb / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(a))


def bearing_xy(x0: float, y0: float, x1: float, y1: float) -> float:
    """Compass bearing (0 = north, clockwise) of a vector in a projected (east, north) frame."""
    return (math.degrees(math.atan2(x1 - x0, y1 - y0)) + 360.0) % 360.0


def in_heading_interval(h: float, lo: float, hi: float) -> bool:
    """True if bearing h lies in [lo, hi] going clockwise (interval may wrap through 0)."""
    h, lo, hi = h % 360, lo % 360, hi % 360
    return lo <= h <= hi if lo <= hi else (h >= lo or h <= hi)
