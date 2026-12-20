"""Car demand: trip tables, synthetic OD for the schematic net, routeSampler from counts, modal shift.

Trip table schema (one row per car trip):
    veh_id str | depart_s float (seconds of day) | from_edge str | to_edge str
SUMO routes each <trip> at insertion; `device.rerouting` lets a share of drivers re-route
en route when congestion builds (see ScenarioCfg.car_demand).
"""
from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import CarDemandCfg, ModalShiftCfg, machine_tool

# veh/h at profile factor 1.0, schematic net only (zone ids from build_schematic.ZONES)
SCHEMATIC_OD = {
    ("DC", "R"): 900, ("DC", "K"): 400, ("DC", "S2"): 300, ("DW", "K"): 400, ("DW", "R"): 350,
    ("DE", "S2"): 500, ("DE", "R"): 350, ("DW", "S2"): 100, ("DE", "K"): 100,
    ("DW", "DE"): 400, ("K", "S2"): 300,
}
PM_PROFILE = [(16, 0.7), (17, 1.0), (18, 0.9), (19, 0.6)]   # (hour, factor)


def synthetic_schematic(rng: np.random.Generator, t0_s: int, t1_s: int, scale: float = 1.0) -> pd.DataFrame:
    od = dict(SCHEMATIC_OD)
    od.update({(b, a): v for (a, b), v in SCHEMATIC_OD.items()})          # symmetric return flows
    prof = dict(PM_PROFILE)
    rows = []
    for (o, d), vph in od.items():
        for h in range(t0_s // 3600, (t1_s - 1) // 3600 + 1):
            a, b = max(t0_s, h * 3600), min(t1_s, (h + 1) * 3600)
            lam = vph * prof.get(h, 0.5) * scale * (b - a) / 3600
            for t in np.sort(rng.uniform(a, b, rng.poisson(lam))):
                rows.append((t, f"in_{o}", f"out_{d}"))
    df = pd.DataFrame(rows, columns=["depart_s", "from_edge", "to_edge"]).sort_values("depart_s")
    df["veh_id"] = [f"car{i}" for i in range(len(df))]
    return df.reset_index(drop=True)[["veh_id", "depart_s", "from_edge", "to_edge"]]


def read_trip_files(files: list[str], scale: float, rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    for f in files:
        for el in ET.parse(f).getroot():
            if el.tag == "trip":
                rows.append((el.get("id"), float(el.get("depart")), el.get("from"), el.get("to")))
            elif el.tag == "vehicle":
                r = el.find("route")
                if r is not None:
                    edges = r.get("edges").split()
                    rows.append((el.get("id"), float(el.get("depart")), edges[0], edges[-1]))
    df = pd.DataFrame(rows, columns=["veh_id", "depart_s", "from_edge", "to_edge"])
    if scale < 1:
        df = df[rng.uniform(size=len(df)) < scale]
    elif scale > 1:                                                     # replicate with jitter
        extra = df.sample(frac=scale - 1, replace=True, random_state=int(rng.integers(1 << 31)))
        extra = extra.assign(veh_id=extra["veh_id"] + "_x" + pd.Series(range(len(extra)), index=extra.index).astype(str),
                             depart_s=extra["depart_s"] + rng.uniform(-60, 60, len(extra)))
        df = pd.concat([df, extra])
    return df.sort_values("depart_s").reset_index(drop=True)


def from_counts(net_file: Path, counts_xml: Path, out_dir: Path, t0_s: int, t1_s: int, seed: int) -> Path:
    """Candidate routes (randomTrips + duarouter) fitted to edge counts with routeSampler."""
    sumo_tools = machine_tool("sumo_home") / "tools"
    if not (sumo_tools / "randomTrips.py").is_file() or not (sumo_tools / "routeSampler.py").is_file():
        raise FileNotFoundError(f"SUMO tools scripts not found under {sumo_tools}; run `bash scripts/find_tools.sh`")
    out_dir.mkdir(parents=True, exist_ok=True)
    cand = out_dir / "candidates.rou.xml"
    subprocess.run([sys.executable, str(sumo_tools / "randomTrips.py"), "-n", str(net_file), "-r", str(cand),
                    "-b", str(t0_s), "-e", str(t1_s), "-p", "0.5", "--fringe-factor", "10", "--min-distance", "500",
                    "--seed", str(seed), "--validate"], check=True, capture_output=True)
    fitted = out_dir / "fitted.rou.xml"
    subprocess.run([sys.executable, str(sumo_tools / "routeSampler.py"), "-r", str(cand), "-d", str(counts_xml),
                    "-o", str(fitted), "--optimize", "full", "--minimize-vehicles", "1", "--seed", str(seed)],
                   check=True, capture_output=True)
    return fitted


def build_car_trips(cfg: CarDemandCfg, rng: np.random.Generator, t0_s: int, t1_s: int) -> pd.DataFrame:
    if cfg.mode == "synthetic":
        return synthetic_schematic(rng, t0_s, t1_s, cfg.scale)
    if cfg.mode == "trips":
        return read_trip_files(cfg.files, cfg.scale, rng)
    raise ValueError(f"car_demand.mode={cfg.mode!r} is prepared by scripts/prepare_counts_demand.py")


def modal_shift(trips: pd.DataFrame, edge_xy: dict[str, tuple[float, float]], stations: pd.DataFrame,
                cfg: ModalShiftCfg, rng: np.random.Generator, walk_speed: float = 1.2
                ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Move a share p of eligible car trips to Tashu. stations needs columns station_id, x, y (SUMO xy).

    Eligible: origin and destination edges each within `station_radius_m` of a station and the
    straight-line trip length <= max_trip_km. Returns (remaining car trips, tashu requests).
    """
    if cfg.p <= 0 or trips.empty:
        return trips, pd.DataFrame(columns=["t_s", "o_id", "d_id", "source"])
    sx, sy = stations["x"].to_numpy(), stations["y"].to_numpy()

    def nearest(e):
        x, y = edge_xy[e]
        d = np.hypot(sx - x, sy - y)
        k = int(d.argmin())
        return k, d[k], x, y

    shifted, keep = [], np.ones(len(trips), bool)
    for i, r in enumerate(trips.itertuples()):
        if r.from_edge not in edge_xy or r.to_edge not in edge_xy:
            continue
        ko, do, xo, yo = nearest(r.from_edge)
        kd, dd, xd, yd = nearest(r.to_edge)
        if ko == kd or do > cfg.station_radius_m or dd > cfg.station_radius_m:
            continue
        if np.hypot(xd - xo, yd - yo) > cfg.max_trip_km * 1000:
            continue
        if rng.uniform() < cfg.p:
            keep[i] = False
            shifted.append((r.depart_s + do / walk_speed, stations.station_id.iat[ko],
                            stations.station_id.iat[kd], "modal_shift"))
    return (trips[keep].reset_index(drop=True),
            pd.DataFrame(shifted, columns=["t_s", "o_id", "d_id", "source"]))


def write_trips(trips: pd.DataFrame, path: Path, vtype: str = "car") -> Path:
    rows = ["<routes>"]
    for r in trips.itertuples():
        rows.append(f'  <trip id="{r.veh_id}" type="{vtype}" depart="{r.depart_s:.1f}" '
                    f'from="{r.from_edge}" to="{r.to_edge}" departLane="best" departSpeed="max"/>')
    rows.append("</routes>")
    path.write_text("\n".join(rows), encoding="utf-8")
    return path
