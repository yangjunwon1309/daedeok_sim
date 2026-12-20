"""Bundle run results for the viewer: runs/report/web/index.html + data.json (fetched by the page).

Web data schema (JSON embedded in the page):
  edges:      [{id, path:[[lon,lat],...], lanes, name}]
  scenarios:  {sid: {label, speed: {edge_id: [km/h per minute | null]}, t0_min,
                     closures: [[[lon,lat],...], ...], stations: [{id,name,lon,lat,stock:[per minute]}],
                     trips: [{type, path:[[lon,lat],...], ts:[s]}]}}
  window:     {anim_t0, anim_t1} seconds of day for the object animation
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import sumolib

from sim.config import TimeWindow, load_machine, load_region, load_scenario

LABELS = {"schematic_baseline": "통제 전", "schematic_closure": "통제 후",
          "schematic_closure_shift5": "통제 후 + 전환 5%"}


def main(ids, seed, anim, out: Path, every: int = 4, root: Path | None = None):
    root = root or load_machine().repo
    out = out if out.is_absolute() else root / out
    a0, a1 = (TimeWindow._sec(x) for x in anim)
    sc0 = load_scenario(root / "configs" / "scenarios" / f"{ids[0]}.yaml")
    region = load_region(root / sc0.region)
    net = sumolib.net.readNet(str(root / region.network.net_file))
    edges = []
    for e in net.getEdges(withInternal=False):
        car = [l for l in e.getLanes() if l.allows("passenger")]
        if not car:
            continue
        mid = car[len(car) // 2]                                  # draw on the carriageway centre
        edges.append({"id": e.getID(), "name": e.getName(), "lanes": len(car),
                      "path": [[round(v, 6) for v in net.convertXY2LonLat(x, y)] for x, y in mid.getShape()]})
    scen = {}
    for sid in ids:
        sc = load_scenario(root / "configs" / "scenarios" / f"{sid}.yaml")
        run = root / sc.output.dir / sid / f"seed{seed}"
        link = pd.read_parquet(run / "link_state.parquet")
        link = link[(link.t_begin >= sc.time.begin_s) & (link.t_end <= sc.time.end_s)]
        t0m = sc.time.begin_s // 60
        nmin = (sc.time.end_s - sc.time.begin_s) // 60
        speed = {}
        for eid, g in link.groupby("edge_id"):
            arr = [None] * nmin
            for r in g.itertuples():
                k = int(r.t_begin // 60 - t0m)
                if 0 <= k < nmin and r.speed_mps > 0:
                    arr[k] = round(r.speed_mps * 3.6, 1)
            speed[eid] = arr
        gj = json.loads((run / "closures.geojson").read_text(encoding="utf-8"))
        clos = [[[round(v, 6) for v in c] for c in f["geometry"]["coordinates"]] for f in gj["features"]]
        st = pd.read_csv(run / "stations.csv")
        stock = pd.read_parquet(run / "tashu_stock.parquet")
        stock = stock[(stock.t_s >= sc.time.begin_s) & (stock.t_s < sc.time.end_s)]
        stations = []
        for r in st.itertuples():
            s = stock[stock.station_id == r.station_id].sort_values("t_s").bikes.tolist()
            stations.append({"id": r.station_id, "name": r.name, "lon": r.lon, "lat": r.lat, "cap": int(r.capacity),
                             "stock": s})
        tr = pd.read_parquet(run / "trajectories.parquet")
        tr = tr[(tr.t_s >= a0) & (tr.t_s < a1) & (((tr.t_s - a0) % every) == 0)].sort_values(["veh_id", "t_s"])
        trips = []
        for vid, g in tr.groupby("veh_id"):
            if len(g) < 2:
                continue
            trips.append({"type": g.type.iat[0],
                          "path": np.round(g[["lon", "lat"]].to_numpy(), 5).tolist(),
                          "ts": (g.t_s - a0).astype(int).tolist()})
        scen[sid] = {"label": LABELS.get(sid, sid), "t0_min": int(t0m), "speed": speed, "closures": clos,
                     "stations": stations, "trips": trips}
        print(sid, "vehicles in animation:", len(trips))
    kp = pd.read_csv(root / "runs" / "report" / "kpi_per_seed.csv")
    kp = kp[kp.scenario.isin(ids)].groupby("scenario").agg(
        corr_N=("corr_N_kmh", "mean"), corr_S=("corr_S_kmh", "mean"), fail=("tashu_fail_rate", "mean"),
        rentals=("tashu_rentals", "mean"), seeds=("seed", "count")).round(3)
    for sid in ids:
        if sid in kp.index:
            scen[sid]["kpi"] = kp.loc[sid].to_dict()
    data = {"edges": edges, "scenarios": scen, "window": {"anim_t0": a0, "anim_t1": a1},
            "note": "스키매틱 망 · 합성 수요 — 파이프라인 시험용, 실제 대덕대교 예측 아님"}
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / "index.html").write_text((root / "viewer" / "index.html").read_text(encoding="utf-8"), encoding="utf-8")
    print(f"wrote {out}/index.html + data.json ({(out / 'data.json').stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--anim", nargs=2, default=["17:30", "17:35"])
    ap.add_argument("--every", type=int, default=4, help="trajectory sample spacing in s (client interpolates)")
    ap.add_argument("--out", type=Path, default=Path("runs/report/web"))
    a = ap.parse_args()
    main(a.ids, a.seed, a.anim, a.out, a.every)
