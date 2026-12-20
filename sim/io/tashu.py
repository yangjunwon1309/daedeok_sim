"""Loader for 대전교통공사 타슈 rental records.

Input columns (Korean, as delivered):
    자전거번호, 대여일시, 대여_대여소ID, 대여_대여소명, 대여_X좌표, 대여_Y좌표, 대여_구, 대여_동,
    대여_대여소주소, 반납일시, 반납_대여소ID, 반납_대여소명, 반납_X좌표, 반납_Y좌표, 반납_구,
    반납_동, 반납_대여소주소, 이용시간(분), 이용거리(km)

NOTE: in the delivered files `X좌표` holds latitude (≈36.3) and `Y좌표` longitude (≈127.3),
the opposite of the usual X=easting convention. `normalize_coords` detects this per file
from the value ranges instead of trusting the column names.

Normalized trip schema (one row per rental):
    bike_id str | t_rent datetime64 | t_return datetime64
    o_id, o_name, o_gu, o_dong str | o_lat, o_lon float
    d_id, d_name, d_gu, d_dong str | d_lat, d_lon float
    dur_min float | dist_km float
"""
from __future__ import annotations

import glob
from pathlib import Path

import numpy as np
import pandas as pd

RAW_TO_NORM = {
    "자전거번호": "bike_id",
    "대여일시": "t_rent",
    "대여_대여소ID": "o_id",
    "대여_대여소명": "o_name",
    "대여_X좌표": "o_x",
    "대여_Y좌표": "o_y",
    "대여_구": "o_gu",
    "대여_동": "o_dong",
    "반납일시": "t_return",
    "반납_대여소ID": "d_id",
    "반납_대여소명": "d_name",
    "반납_X좌표": "d_x",
    "반납_Y좌표": "d_y",
    "반납_구": "d_gu",
    "반납_동": "d_dong",
    "이용시간(분)": "dur_min",
    "이용거리(km)": "dist_km",
}
KOREA_LAT = (33.0, 39.0)
KOREA_LON = (124.0, 132.0)


def _read_any(path: str | Path) -> pd.DataFrame:
    last = None
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return pd.read_csv(path, sep=None, engine="python", encoding=enc, dtype=str)
        except UnicodeDecodeError as e:          # try the next encoding
            last = e
    raise last  # type: ignore[misc]


def normalize_coords(df: pd.DataFrame, prefix: str) -> pd.DataFrame:
    x = pd.to_numeric(df[f"{prefix}_x"], errors="coerce")
    y = pd.to_numeric(df[f"{prefix}_y"], errors="coerce")
    x_is_lat = x.between(*KOREA_LAT).mean() > 0.9 and y.between(*KOREA_LON).mean() > 0.9
    x_is_lon = x.between(*KOREA_LON).mean() > 0.9 and y.between(*KOREA_LAT).mean() > 0.9
    if x_is_lat:
        df[f"{prefix}_lat"], df[f"{prefix}_lon"] = x, y
    elif x_is_lon:
        df[f"{prefix}_lat"], df[f"{prefix}_lon"] = y, x
    else:
        raise ValueError(f"{prefix}: coordinates are neither (lat, lon) nor (lon, lat) in WGS84 range")
    return df.drop(columns=[f"{prefix}_x", f"{prefix}_y"])


def load_trips(pattern: str | Path) -> pd.DataFrame:
    files = sorted(glob.glob(str(pattern)))
    if not files:
        raise FileNotFoundError(pattern)
    frames = []
    for f in files:
        raw = _read_any(f)
        raw.columns = [c.strip() for c in raw.columns]
        missing = set(RAW_TO_NORM) - set(raw.columns)
        if missing:
            raise ValueError(f"{f}: missing columns {sorted(missing)}")
        df = raw[list(RAW_TO_NORM)].rename(columns=RAW_TO_NORM)
        df = normalize_coords(df, "o")
        df = normalize_coords(df, "d")
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    for c in ("t_rent", "t_return"):                      # '2026-01-01 5:00' (hour not zero-padded)
        df[c] = pd.to_datetime(df[c], format="mixed", errors="coerce")
    for c in ("dur_min", "dist_km"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    n0 = len(df)
    df = df.dropna(subset=["t_rent", "t_return", "o_lat", "d_lat"])
    df = df[df["t_return"] >= df["t_rent"]]
    df.attrs["dropped_rows"] = n0 - len(df)
    return df.sort_values("t_rent").reset_index(drop=True)


OPS_STATION_PATTERN = "관제센터|정비|창고"
MAX_PLAUSIBLE_KMH = 30.0


def quality_flags(trips: pd.DataFrame) -> pd.DataFrame:
    """Adds flag columns; does not drop rows. `flag_any` rows should be excluded from demand fitting.

    flag_ops_station  origin or destination is an operations site (e.g. 타슈관제센터)
    flag_too_fast     straight-line distance / duration > 30 km/h (truck move logged as a rental?)
    flag_zero         duration 0 min or same station with < 2 min (undocking retries)
    """
    from ..geo import haversine_m
    t = trips.copy()
    crow_km = haversine_m(t.o_lat, t.o_lon, t.d_lat, t.d_lon) / 1000
    dur_h = (t.t_return - t.t_rent).dt.total_seconds() / 3600
    t["crow_km"] = crow_km
    t["flag_ops_station"] = t.o_name.str.contains(OPS_STATION_PATTERN, na=False) | \
        t.d_name.str.contains(OPS_STATION_PATTERN, na=False)
    t["flag_too_fast"] = (dur_h > 0) & (crow_km / dur_h.where(dur_h > 0) > MAX_PLAUSIBLE_KMH)
    t["flag_zero"] = (dur_h <= 0) | ((t.o_id == t.d_id) & (dur_h < 2 / 60))
    t["flag_any"] = t.flag_ops_station | t.flag_too_fast | t.flag_zero
    return t


def station_master(trips: pd.DataFrame) -> pd.DataFrame:
    """Unique stations seen in the trips (median coordinates, most frequent name)."""
    parts = []
    for p in ("o", "d"):
        s = trips[[f"{p}_id", f"{p}_name", f"{p}_lat", f"{p}_lon", f"{p}_gu", f"{p}_dong"]].copy()
        s.columns = ["station_id", "name", "lat", "lon", "gu", "dong"]
        parts.append(s)
    s = pd.concat(parts)
    agg = s.groupby("station_id").agg(
        name=("name", lambda v: v.mode().iat[0]),
        lat=("lat", "median"),
        lon=("lon", "median"),
        gu=("gu", lambda v: v.mode().iat[0]),
        dong=("dong", lambda v: v.mode().iat[0]),
        n_events=("lat", "size"),
    )
    return agg.reset_index()


def day_type(ts: pd.Series, holidays: set | None = None) -> pd.Series:
    holidays = holidays or set()
    d = ts.dt.date
    weekend = ts.dt.dayofweek >= 5
    hol = d.map(lambda x: x in holidays)
    return np.where(weekend | hol, "weekend", "weekday")
