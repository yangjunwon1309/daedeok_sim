"""Use bike ids (자전거번호) to (a) infer past rebalancing and (b) reconstruct station stock.

For each bike, sort rentals by time. Between return k (station r_k, time a_k) and rental k+1
(station s_{k+1}, time b_{k+1}):
    r_k == s_{k+1}  -> the bike waited at r_k during [a_k, b_{k+1})
    r_k != s_{k+1}  -> it was moved (truck / maintenance) at an unknown time in [a_k, b_{k+1})

Stock of station s at time t is then bracketed:
    lower(t) = bikes certainly at s (waiting intervals, or relocation gaps where it has not
               left yet under the 'late' assumption is NOT counted)
    mid(t)   = moves assumed to happen at the gap midpoint
Bikes that never appear in the data (in the depot, broken) are invisible to this method.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def bike_gaps(trips: pd.DataFrame) -> pd.DataFrame:
    t = trips.sort_values(["bike_id", "t_rent"])
    nxt = t.groupby("bike_id").shift(-1)
    gaps = pd.DataFrame({
        "bike_id": t["bike_id"],
        "from_station": t["d_id"],
        "t_free": t["t_return"],
        "to_station": nxt["o_id"],
        "t_next": nxt["t_rent"],
    }).dropna(subset=["to_station"])
    gaps = gaps[gaps["t_next"] >= gaps["t_free"]]
    gaps["moved"] = gaps["from_station"] != gaps["to_station"]
    return gaps.reset_index(drop=True)


def infer_relocations(trips: pd.DataFrame, max_gap_h: float = 72.0) -> pd.DataFrame:
    """Relocation events with their time window; very long gaps (repairs) are flagged."""
    g = bike_gaps(trips)
    r = g[g["moved"]].copy()
    r["gap_h"] = (r["t_next"] - r["t_free"]).dt.total_seconds() / 3600
    r["likely_maintenance"] = r["gap_h"] > max_gap_h
    r["t_mid"] = r["t_free"] + (r["t_next"] - r["t_free"]) / 2
    return r.reset_index(drop=True)


def relocation_profile(reloc: pd.DataFrame) -> pd.DataFrame:
    """Removals / drop-offs per station and hour of day (midpoint assumption), excluding repairs."""
    r = reloc[~reloc["likely_maintenance"]]
    h = r["t_mid"].dt.hour
    out = pd.concat([
        pd.DataFrame({"station_id": r["from_station"], "hour": h, "removed": 1, "added": 0}),
        pd.DataFrame({"station_id": r["to_station"], "hour": h, "removed": 0, "added": 1}),
    ])
    return out.groupby(["station_id", "hour"])[["removed", "added"]].sum().reset_index()


def reconstruct_stock(trips: pd.DataFrame, at: pd.Timestamp, assumption: str = "mid") -> pd.Series:
    """Estimated bikes per station at instant `at`. assumption: 'lower' | 'mid'."""
    g = bike_gaps(trips)
    live = g[(g["t_free"] <= at) & (g["t_next"] > at)]
    stay = live[~live["moved"]]
    counts = stay.groupby("from_station").size()
    mv = live[live["moved"]]
    if assumption == "mid" and not mv.empty:
        mid = mv["t_free"] + (mv["t_next"] - mv["t_free"]) / 2
        before = mv[mid > at].groupby("from_station").size()           # not yet moved
        after = mv[mid <= at].groupby("to_station").size()              # already delivered
        counts = counts.add(before, fill_value=0).add(after, fill_value=0)
    return counts.astype(int).rename("bikes")


def empty_bins(trips: pd.DataFrame, bin_min: int, stations: list[str], days: list) -> pd.DataFrame:
    """(station_id, date, bin) cells where reconstructed stock (lower bound) is 0 for the whole bin.

    Uses the lower bound so that only bins we are sure were empty are censored.
    Cost is O(days × bins × gaps) -> intended for the study area only.
    """
    rows = []
    g = bike_gaps(trips)
    g = g[g["from_station"].isin(stations) & ~g["moved"]]
    for d in days:
        base = pd.Timestamp(d)
        for b in range(1440 // bin_min):
            t0 = base + pd.Timedelta(minutes=b * bin_min)
            t1 = t0 + pd.Timedelta(minutes=bin_min)
            present = g[(g["t_free"] < t1) & (g["t_next"] > t0)]["from_station"].unique()
            for s in set(stations) - set(present):
                rows.append((s, d, b))
    return pd.DataFrame(rows, columns=["station_id", "date", "bin"])
