"""Synthetic 타슈 rental file in the delivered schema (for pipeline tests only).

Stations (ST9xxx, names marked 가상) sit around the schematic corridor. Bikes are tracked one by
one, so every rental starts where that bike was last returned, and a nightly truck pass moves
bikes between stations (these moves are what relocation.infer_relocations should find).
Like the real file, X좌표 = latitude and Y좌표 = longitude, and hours are not zero-padded.
"""
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from sim.geo import haversine_m
from sim.config import load_machine

# id, name, lon, lat, gu, dong, side (S south bank / N north bank), weight
STATIONS = [
    ("ST9001", "만년동 갑천 둔치(가상)", 127.3862, 36.3648, "서구", "만년동", "S", 1.4),
    ("ST9002", "만년동 상가(가상)", 127.3790, 36.3650, "서구", "만년동", "S", 1.0),
    ("ST9003", "만년동 서측(가상)", 127.3712, 36.3640, "서구", "만년동", "S", 0.8),
    ("ST9004", "둔산동 정부청사(가상)", 127.3860, 36.3530, "서구", "둔산동", "S", 1.6),
    ("ST9005", "둔산동 서측(가상)", 127.3720, 36.3528, "서구", "둔산동", "S", 1.0),
    ("ST9006", "둔산동 동측(가상)", 127.3990, 36.3530, "서구", "둔산동", "S", 1.0),
    ("ST9007", "둔산동 중앙(가상)", 127.3930, 36.3590, "서구", "둔산동", "S", 1.2),
    ("ST9008", "월평동 북측(가상)", 127.3710, 36.3585, "서구", "월평동", "S", 0.7),
    ("ST9101", "도룡동 대덕대교 북단(가상)", 127.3862, 36.3705, "유성구", "도룡동", "N", 1.3),
    ("ST9102", "도룡동 과학공원(가상)", 127.3862, 36.3757, "유성구", "도룡동", "N", 1.5),
    ("ST9103", "도룡동 엑스포로 서측(가상)", 127.3740, 36.3708, "유성구", "도룡동", "N", 0.9),
    ("ST9104", "구성동 KAIST 동측(가상)", 127.3600, 36.3712, "유성구", "구성동", "N", 1.6),
    ("ST9105", "도룡동 연구단지(가상)", 127.3862, 36.3860, "유성구", "도룡동", "N", 1.1),
    ("ST9106", "신성동 동측(가상)", 127.4040, 36.3845, "유성구", "신성동", "N", 0.9),
    ("ST9107", "도룡동 엑스포로 동측(가상)", 127.3990, 36.3712, "유성구", "도룡동", "N", 0.8),
]
CAPACITY = 12
COLS = ["자전거번호", "대여일시", "대여_대여소ID", "대여_대여소명", "대여_X좌표", "대여_Y좌표", "대여_구", "대여_동",
        "대여_대여소주소", "반납일시", "반납_대여소ID", "반납_대여소명", "반납_X좌표", "반납_Y좌표", "반납_구",
        "반납_동", "반납_대여소주소", "이용시간(분)", "이용거리(km)"]


def profile(h: np.ndarray, side: str) -> np.ndarray:
    """Relative rental intensity by hour of day: morning + evening peaks, side-dependent."""
    am = np.exp(-0.5 * ((h - 8.2) / 0.9) ** 2)
    pm = np.exp(-0.5 * ((h - 18.3) / 1.2) ** 2)
    base = 0.15 * ((h > 6) & (h < 23))
    return base + (1.2 * am + 0.6 * pm if side == "S" else 0.5 * am + 1.3 * pm)


def fmt(t: dt.datetime) -> str:
    return f"{t:%Y-%m-%d} {t.hour}:{t:%M}"


def main(out: Path, start: str, end: str, daily_trips: int, n_bikes: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    st = pd.DataFrame(STATIONS, columns=["id", "name", "lon", "lat", "gu", "dong", "side", "w"])
    dist = haversine_m(st.lat.to_numpy()[:, None], st.lon.to_numpy()[:, None],
                       st.lat.to_numpy()[None, :], st.lon.to_numpy()[None, :])
    cross = (st.side.to_numpy()[:, None] != st.side.to_numpy()[None, :])
    attract = st.w.to_numpy()[None, :] * np.exp(-dist / 1800) * np.where(cross, 1.6, 1.0)
    np.fill_diagonal(attract, 0.02)
    P = attract / attract.sum(1, keepdims=True)
    bikes = [f"DJ3-{9000 + i}" for i in range(n_bikes)]
    loc = {b: int(rng.integers(len(st))) for b in bikes}
    free_at = {b: dt.datetime.fromisoformat(start) for b in bikes}
    rows = []
    day = dt.date.fromisoformat(start)
    hours = np.arange(24) + 0.5
    while day <= dt.date.fromisoformat(end):
        f = 0.6 if day.weekday() >= 5 else 1.0
        lam = np.vstack([profile(hours, s) * w for s, w in zip(st.side, st.w)])
        lam = lam / lam.sum() * daily_trips * f
        reqs = []
        for i in range(len(st)):
            for h in range(24):
                for _ in range(rng.poisson(lam[i, h])):
                    reqs.append((dt.datetime.combine(day, dt.time(h)) + dt.timedelta(seconds=float(rng.uniform(0, 3600))), i))
        reqs.sort()
        for t, i in reqs:
            avail = [b for b in bikes if loc[b] == i and free_at[b] <= t]
            if not avail:
                continue                                    # censored demand: station empty
            b = avail[int(rng.integers(len(avail)))]
            j = int(rng.choice(len(st), p=P[i]))
            d_km = max(0.3, dist[i, j] * 1.3 / 1000 + rng.normal(0, 0.1))
            dur = max(3.0, d_km / 0.21 + rng.normal(2, 2))  # ~12.6 km/h
            t_ret = t + dt.timedelta(minutes=dur)
            o, d = st.iloc[i], st.iloc[j]
            rows.append([b, fmt(t), o["id"], o["name"], o.lat, o.lon, o.gu, o.dong, f"대전광역시 {o.gu} {o.dong} (가상)",
                         fmt(t_ret), d["id"], d["name"], d.lat, d.lon, d.gu, d.dong, f"대전광역시 {d.gu} {d.dong} (가상)",
                         int(round(dur)), round(d_km, 1)])
            loc[b], free_at[b] = j, t_ret
        # nightly rebalancing at 02:00-04:00: move bikes from full to empty stations
        counts = pd.Series(loc).value_counts().reindex(range(len(st)), fill_value=0)
        night = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(2))
        for _ in range(8):
            hi, lo = int(counts.idxmax()), int(counts.idxmin())
            if counts[hi] - counts[lo] < 4:
                break
            movers = [b for b in bikes if loc[b] == hi][: (counts[hi] - counts[lo]) // 2]
            for b in movers:
                loc[b], free_at[b] = lo, night + dt.timedelta(minutes=float(rng.uniform(0, 120)))
            counts[hi] -= len(movers)
            counts[lo] += len(movers)
        day += dt.timedelta(days=1)
    out.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=COLS).to_csv(out, index=False, encoding="utf-8-sig")
    print(f"wrote {len(rows)} rentals, {len(st)} stations -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("data/raw/tashu_synthetic/tashu_2026_09_10.csv"))
    ap.add_argument("--start", default="2026-09-01")
    ap.add_argument("--end", default="2026-10-31")
    ap.add_argument("--daily-trips", type=int, default=700)
    ap.add_argument("--bikes", type=int, default=150)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    root = load_machine().repo
    out = a.out if a.out.is_absolute() else root / a.out
    main(out, a.start, a.end, a.daily_trips, a.bikes, a.seed)
