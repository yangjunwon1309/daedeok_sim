"""Scenario KPIs.

Corridor speed for a direction and interval is the space-mean speed over the corridor edges:
    v = Σ_e L_e / Σ_e (L_e / v_e)        (harmonic, length weighted)
using only edges with vehicles in that interval. Hourly values average the per-minute
travel times (not speeds), i.e. v_hour = Σ L / mean_t Σ (L / v_e(t)).
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
import sumolib

from ..network.closures import edge_heading, edge_mid_xy
from ..geo import in_heading_interval


def corridor_edges(net: sumolib.net.Net, regex: str, bridge_only: bool = False, bbox=None) -> pd.DataFrame:
    rx = re.compile(regex)
    rows = []
    for e in net.getEdges(withInternal=False):
        if bbox is not None:
            if not bbox.contains(*net.convertXY2LonLat(*edge_mid_xy(e))):
                continue
        bname = e.getParam("bridge:name", "") or ""
        if bridge_only and not rx.search(bname):
            continue
        if not bridge_only and not (rx.search(e.getName() or "") or rx.search(bname)):
            continue
        h = edge_heading(e)
        d = "N" if in_heading_interval(h, 270, 90) else "S"
        rows.append((e.getID(), e.getLength(), d, e.getSpeed()))
    return pd.DataFrame(rows, columns=["edge_id", "length_m", "dir", "vmax_mps"])


def corridor_speed(link: pd.DataFrame, edges: pd.DataFrame, t0: float, t1: float) -> pd.DataFrame:
    m = link.merge(edges, on="edge_id")
    m = m[(m.t_begin >= t0) & (m.t_end <= t1) & (m.speed_mps > 0.1)]
    m["tt"] = m.length_m / m.speed_mps
    m["hour"] = (m.t_begin // 3600).astype(int)
    per_t = m.groupby(["dir", "hour", "t_begin"]).agg(L=("length_m", "sum"), tt=("tt", "sum"))
    hourly = per_t.groupby(["dir", "hour"]).agg(L=("L", "mean"), tt=("tt", "mean"))
    hourly["speed_kmh"] = hourly.L / hourly.tt * 3.6
    return hourly[["speed_kmh"]].reset_index()


def summarize(link: pd.DataFrame, trip: pd.DataFrame, events: pd.DataFrame, jobs: list[dict],
              corr: pd.DataFrame, bridge: pd.DataFrame, t0: float, t1: float, stats: dict) -> dict:
    cars = trip[(trip.vtype == "car") & (trip.depart_s >= t0) & (trip.depart_s < t1)]
    out = {
        "cars_completed": int(len(cars)),
        "car_mean_duration_min": round(cars.duration_s.mean() / 60, 2) if len(cars) else None,
        "car_mean_timeloss_min": round(cars.timeloss_s.mean() / 60, 2) if len(cars) else None,
        "car_mean_depart_delay_min": round(cars.depart_delay_s.mean() / 60, 2) if len(cars) else None,
        "sumo_stats": stats,
    }
    for name, edges in (("corridor", corr), ("bridge", bridge)):
        sp = corridor_speed(link, edges, t0, t1)
        out[f"{name}_speed_kmh"] = {f"{r.dir}@{r.hour:02d}h": round(r.speed_kmh, 1) for r in sp.itertuples()}
        e_all = link.merge(edges, on="edge_id")
        e_all = e_all[(e_all.t_begin >= t0) & (e_all.t_end <= t1)]
        out[f"{name}_entered_vph"] = {d: round(g.groupby("edge_id").entered.sum().max() / ((t1 - t0) / 3600), 0)
                                      for d, g in e_all.groupby("dir")}
    ev = events[(events.t_s >= t0) & (events.t_s < t1)]
    k = ev.kind.value_counts().to_dict()
    req_final = k.get("rent", 0) + k.get("fail_empty", 0)
    out["tashu"] = {
        "rentals": int(k.get("rent", 0)), "fail_empty": int(k.get("fail_empty", 0)),
        "redirect_empty": int(k.get("redirect_empty", 0)), "overflow_returns": int(k.get("overflow", 0)),
        "fail_rate": round(k.get("fail_empty", 0) / req_final, 4) if req_final else None,
        "modal_shift_rentals": int(((ev.kind == "rent") & (ev.detail == "modal_shift")).sum()),
    }
    bikes = trip[trip.vtype == "tashu"]
    out["tashu"]["ride_mean_min"] = round(bikes.duration_s.mean() / 60, 2) if len(bikes) else None
    out["trucks"] = {"jobs": len(jobs), "bikes_moved": int(sum(j["bikes"] for j in jobs)),
                     "km": round(sum(j["km"] for j in jobs), 2),
                     "mean_job_min": round(np.nanmean([(j["t_drop"] - j["t_dispatch"]) / 60 for j in jobs
                                                       if j["t_drop"] == j["t_drop"]]), 1)
                     if any(j["t_drop"] == j["t_drop"] for j in jobs) else None}
    return out
