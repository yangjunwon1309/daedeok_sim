"""Tashu demand model: rental intensity λ_s(t) per station and destination choice P(j | i, t).

Rental intensity (rentals per minute) at station s, time of day t, for one day type:

    1. y_{s,b}   = mean rentals in 15-min bin b over the training days of that day type
                   (bins where the station was empty are dropped -> censoring correction)
    2. λ̂_s(t)    = local linear regression of y_{s,·} on circular time, Gaussian kernel h
    3. shrinkage = w_s λ̂_s(t) + (1 - w_s) · (N_s / N_g) λ̂_g(t),  w_s = n_s / (n_s + k)
                   g = the station's 구 (district) profile; k = `shrink_k`
    4. × season_factor for the target month

Destination: Dirichlet-smoothed empirical shares per (origin, 3-hour block) with a
distance-decay prior  π_ij ∝ exp(-d_ij / ℓ), mass α:
    P(j | i, blk) = (c_ij,blk + α π_ij) / (Σ_j c_ij,blk + α)
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..config import TashuModelCfg
from ..geo import haversine_m
from ..io.tashu import day_type

MIN_PER_DAY = 1440
BLOCK_H = 3


def local_linear_circular(y: np.ndarray, centers: np.ndarray, t_eval: np.ndarray,
                          h: float, period: float = MIN_PER_DAY, mask: np.ndarray | None = None) -> np.ndarray:
    """Local linear smoother on a circle. y, centers: (B,), t_eval: (T,), minutes. Returns (T,) >= 0."""
    if mask is None:
        mask = np.isfinite(y)
    yc, xc = y[mask], centers[mask]
    if yc.size == 0:
        return np.zeros_like(t_eval, dtype=float)
    d = (xc[None, :] - t_eval[:, None] + period / 2) % period - period / 2        # signed circular dist
    w = np.exp(-0.5 * (d / h) ** 2)
    s0, s1, s2 = w.sum(1), (w * d).sum(1), (w * d * d).sum(1)
    t0, t1 = (w * yc).sum(1), (w * d * yc).sum(1)
    det = s0 * s2 - s1 * s1
    with np.errstate(invalid="ignore", divide="ignore"):
        est = np.where(det > 1e-9 * np.maximum(s0 * s2, 1e-12), (s2 * t0 - s1 * t1) / det, t0 / s0)
    return np.clip(np.nan_to_num(est), 0.0, None)


@dataclass
class TashuDemandModel:
    stations: pd.DataFrame          # station_id, lat, lon, gu, ...
    t_grid_min: np.ndarray          # (T,) minutes, evaluation grid
    rate: np.ndarray                # (S, T) rentals per minute
    dest_prob: np.ndarray           # (S, n_blocks, S)
    n_train_days: int
    info: dict

    def station_index(self) -> dict[str, int]:
        return {sid: i for i, sid in enumerate(self.stations["station_id"])}

    # ----------------------------------------------------------------- sampling
    def sample_requests(self, rng: np.random.Generator, t0_s: int, t1_s: int,
                        station_ids: list[str] | None = None) -> pd.DataFrame:
        """Inhomogeneous Poisson rental requests in [t0_s, t1_s) (seconds of day), by thinning."""
        idx = self.station_index()
        sel = [idx[s] for s in (station_ids or list(idx)) if s in idx]
        out = []
        tg = self.t_grid_min * 60.0
        for i in sel:
            lam = self.rate[i] / 60.0                         # per second on the grid
            lam_max = lam.max()
            if lam_max <= 0:
                continue
            n = rng.poisson(lam_max * (t1_s - t0_s))
            if n == 0:
                continue
            t = np.sort(rng.uniform(t0_s, t1_s, n))
            keep = rng.uniform(0, lam_max, n) < np.interp(t, tg, lam, period=86400)
            for ti in t[keep]:
                blk = int((ti // 3600) // BLOCK_H)
                j = rng.choice(len(self.stations), p=self.dest_prob[i, blk])
                out.append((ti, self.stations.station_id.iat[i], self.stations.station_id.iat[j]))
        df = pd.DataFrame(out, columns=["t_s", "o_id", "d_id"])
        return df.sort_values("t_s").reset_index(drop=True)


def fit(trips: pd.DataFrame, stations: pd.DataFrame, cfg: TashuModelCfg,
        holidays: set | None = None, empty_mask: pd.DataFrame | None = None) -> TashuDemandModel:
    """Fit the model. `empty_mask`: rows (station_id, date, bin) where the station had 0 bikes."""
    tr = trips.copy()
    tr["day_type"] = day_type(tr["t_rent"], holidays)
    tr = tr[tr["day_type"] == cfg.day_type]
    if cfg.train_months:
        tr = tr[tr["t_rent"].dt.month.isin(cfg.train_months)]
    if tr.empty:
        raise ValueError("no training trips after day-type / month filter")
    tr["date"] = tr["t_rent"].dt.date
    tr["bin"] = (tr["t_rent"].dt.hour * 60 + tr["t_rent"].dt.minute) // cfg.bin_min
    days = sorted(tr["date"].unique())
    n_days, n_bins = len(days), MIN_PER_DAY // cfg.bin_min
    sid = list(stations["station_id"])
    s_index = {s: i for i, s in enumerate(sid)}
    S = len(sid)

    # counts[s, day, bin]
    cnt = np.zeros((S, n_days, n_bins))
    d_index = {d: k for k, d in enumerate(days)}
    g = tr.groupby(["o_id", "date", "bin"]).size()
    for (o, d, b), c in g.items():
        if o in s_index:
            cnt[s_index[o], d_index[d], b] = c
    valid = np.ones_like(cnt, dtype=bool)
    if empty_mask is not None and not empty_mask.empty:
        for r in empty_mask.itertuples():
            if r.station_id in s_index and r.date in d_index:
                valid[s_index[r.station_id], d_index[r.date], int(r.bin)] = False
    with np.errstate(invalid="ignore"):
        y = np.where(valid.sum(1) > 0, (cnt * valid).sum(1) / valid.sum(1), np.nan)   # (S, B)

    centers = (np.arange(n_bins) + 0.5) * cfg.bin_min
    t_grid = np.arange(0, MIN_PER_DAY, 5.0) + 2.5
    raw = np.vstack([local_linear_circular(y[i], centers, t_grid, cfg.bandwidth_min) for i in range(S)])
    raw /= cfg.bin_min                                       # per-bin counts -> per minute

    # district profile + empirical-Bayes shrinkage
    n_s = np.nansum(y, axis=1) * n_days                     # approx. trips over training days
    rate = raw.copy()
    gu = stations["gu"].fillna("?").to_numpy()
    for gname in np.unique(gu):
        m = gu == gname
        prof = raw[m].sum(0)
        tot = prof.sum()
        if tot <= 0:
            continue
        prof_scaled = prof / tot * raw[m].sum(1, keepdims=True)  # same daily total as each station
        w = (n_s[m] / (n_s[m] + cfg.shrink_k))[:, None]
        rate[m] = w * raw[m] + (1 - w) * prof_scaled
    rate *= cfg.season_factor

    # destination model
    lat, lon = stations["lat"].to_numpy(), stations["lon"].to_numpy()
    dist = haversine_m(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    prior = np.exp(-dist / cfg.dest_decay_m)
    prior /= prior.sum(1, keepdims=True)
    n_blocks = 24 // BLOCK_H
    c = np.zeros((S, n_blocks, S))
    tr["blk"] = tr["t_rent"].dt.hour // BLOCK_H
    for (o, b, d), k in tr.groupby(["o_id", "blk", "d_id"]).size().items():
        if o in s_index and d in s_index:
            c[s_index[o], b, s_index[d]] += k
    dest = (c + cfg.dest_alpha * prior[:, None, :]) / (c.sum(2, keepdims=True) + cfg.dest_alpha)

    info = {"n_train_trips": int(len(tr)), "n_days": n_days, "n_stations": S,
            "censored_cells": int((~valid).sum())}
    return TashuDemandModel(stations.reset_index(drop=True), t_grid, rate, dest, n_days, info)
