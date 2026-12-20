"""One scenario × one seed: build inputs, run libsumo, post-process.

Run directory layout (runs/<scenario>/seed<k>/):
    inputs/   net (patched if static closures), trips.rou.xml, vtypes.add.xml, outputs.add.xml
    raw/      edgedata*.xml, tripinfo.xml, stats.xml (SUMO native)
    link_state.parquet, link_state_bike.parquet, tripinfo.parquet, trajectories.parquet,
    tashu_events.parquet, tashu_stock.parquet, truck_jobs.csv, stations.csv,
    closures.geojson, kpi.json
"""
from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import sumolib

from ..config import RegionCfg, ScenarioCfg, TimeWindow, load_machine, load_region, load_scenario, machine_tool
from ..demand import car_demand, tashu_model
from ..demand.relocation import reconstruct_stock
from ..io.tashu import load_trips, quality_flags, station_master
from ..network import build_osm, build_schematic, closures
from ..output import edgedata, kpi
from .rebalancing import Rebalancer
from .tashu_ops import Station, TashuOps, attach_stations

VTYPES = """<additional>
  <vType id="car" vClass="passenger" speedFactor="normc(1,0.1,0.2,2)" lcStrategic="1.0" lcCooperative="1.0"/>
  <vType id="tashu" vClass="bicycle" maxSpeed="5.0" lcKeepRight="100" lcStrategic="0.5" speedFactor="normc(1,0.15,0.6,1.4)" length="1.8" minGap="0.5">
    <param key="has.rerouting.device" value="false"/></vType>
  <vType id="truck" vClass="delivery" length="6.5" maxSpeed="16.7"><param key="has.rerouting.device" value="false"/></vType>
</additional>"""


def ensure_net(region: RegionCfg, root: Path) -> Path:
    net = root / region.network.net_file
    if net.exists():
        return net
    if region.network.source == "schematic":
        return build_schematic.build(net)
    region.network.net_file = str(net)
    if region.network.osm_file:
        region.network.osm_file = str(root / region.network.osm_file)
    return build_osm.build(region)


def _holidays(root: Path) -> set:
    import datetime as dt
    import yaml
    p = root / "configs" / "holidays_kr.yaml"
    if not p.exists():
        return set()
    return {dt.date.fromisoformat(str(d)) for d in yaml.safe_load(p.read_text(encoding="utf-8"))["holidays"]}


def _initial_stock(sc: ScenarioCfg, trips: pd.DataFrame | None, st: pd.DataFrame, holidays: set) -> dict:
    tcfg = sc.tashu
    if tcfg.initial_stock == "uniform" or trips is None:
        return {s: tcfg.initial_stock_uniform for s in st.station_id}
    days = sorted({d for d in trips.t_rent.dt.date.unique()
                   if d.weekday() < 5 and d not in holidays})[-10:]          # last 10 weekdays
    tod = pd.Timedelta(seconds=sc.time.sim_begin_s)
    snaps = [reconstruct_stock(trips, pd.Timestamp(d) + tod) for d in days]
    mean = pd.concat(snaps, axis=1).fillna(0).mean(axis=1) if snaps else pd.Series(dtype=float)
    return {s: int(round(mean.get(s, 0))) for s in st.station_id}


def run(scenario_path: str | Path, seed: int, root: Path | None = None, log=print) -> dict:
    import libsumo as traci

    root = root or load_machine().repo
    t_wall = time.time()
    sc = load_scenario(scenario_path)
    region = load_region(root / sc.region)
    out = root / sc.output.dir / sc.id / f"seed{seed}"
    (out / "inputs").mkdir(parents=True, exist_ok=True)
    (out / "raw").mkdir(exist_ok=True)
    rng = np.random.default_rng(seed)
    t0, t1, tb = sc.time.sim_begin_s, sc.time.end_s, sc.time.begin_s
    holidays = _holidays(root)

    # ---------------------------------------------------------------- network + closures
    net_file = ensure_net(region, root)
    net = sumolib.net.readNet(str(net_file), withInternal=False)
    plan, active = closures.active_plan(net, sc)
    static = [lc for lc in plan if next(c for c in active if c.id == lc.closure_id).mode == "static"]
    runtime = [lc for lc in plan if lc not in static]
    if static:
        net_file = closures.write_static_net(net_file, static, out / "inputs" / "net_closed.net.xml")
    closures.export_geojson(net, plan, out / "closures.geojson")
    log(f"[{sc.id}] closures active: {[c.id for c in active]} lanes closed: {len(plan)} "
        f"(runtime {len(runtime)}, static {len(static)})")

    # ---------------------------------------------------------------- tashu demand
    trips_hist, requests, st_df = None, pd.DataFrame(columns=["t_s", "o_id", "d_id", "source"]), pd.DataFrame()
    if sc.tashu.enabled and sc.tashu.model.trips_glob:
        trips_hist = load_trips(root / sc.tashu.model.trips_glob)
        q = quality_flags(trips_hist)
        clean = trips_hist[~q.flag_any.to_numpy()]          # ops moves stay in trips_hist for stock reconstruction
        master = station_master(trips_hist)
        st_df = attach_stations(net, master, sc.tashu.capacity_default)
        model = tashu_model.fit(clean, master, sc.tashu.model, holidays)
        model.info["flagged_rows_excluded"] = int(q.flag_any.sum())
        requests = model.sample_requests(rng, t0, t1, list(st_df.station_id))
        requests["source"] = "model"
        stock0 = _initial_stock(sc, trips_hist, st_df, holidays)
        st_df["stock0"] = [min(stock0.get(s, 0), c) for s, c in zip(st_df.station_id, st_df.capacity)]
        log(f"[{sc.id}] tashu: {model.info} stations in net: {len(st_df)} sampled requests: {len(requests)}")

    # ---------------------------------------------------------------- car demand + modal shift
    cars = car_demand.build_car_trips(sc.car_demand, rng, t0, t1)
    n_cars0 = len(cars)
    if sc.modal_shift.p > 0 and not st_df.empty:
        edge_xy = {e.getID(): closures.edge_mid_xy(e) for e in net.getEdges(withInternal=False)}
        cars, shifted = car_demand.modal_shift(cars, edge_xy, st_df, sc.modal_shift, rng, sc.tashu.walk_speed_mps)
        requests = pd.concat([requests, shifted], ignore_index=True)
        log(f"[{sc.id}] modal shift p={sc.modal_shift.p}: {len(shifted)} of {n_cars0} car trips -> tashu")
    car_demand.write_trips(cars, out / "inputs" / "trips.rou.xml")
    (out / "inputs" / "vtypes.add.xml").write_text(VTYPES, encoding="utf-8")
    p = sc.output.edgedata_period_s
    (out / "inputs" / "outputs.add.xml").write_text(
        f'<additional>\n  <edgeData id="all" period="{p}" file="../raw/edgedata.xml" excludeEmpty="true"/>\n'
        f'  <edgeData id="bike" period="{p}" file="../raw/edgedata_bike.xml" vTypes="tashu" excludeEmpty="true"/>\n'
        f'</additional>', encoding="utf-8")

    # ---------------------------------------------------------------- start SUMO
    args = [str(machine_tool("sumo")), "-n", str(net_file), "-r", str(out / "inputs" / "trips.rou.xml"),
            "--additional-files", f"{out / 'inputs' / 'vtypes.add.xml'},{out / 'inputs' / 'outputs.add.xml'}",
            "--begin", str(t0), "--end", str(t1), "--step-length", str(sc.step_length), "--seed", str(seed),
            "--device.rerouting.probability", str(sc.car_demand.rerouting_probability),
            "--device.rerouting.period", str(sc.car_demand.rerouting_period_s),
            "--device.rerouting.adaptation-interval", "10", "--device.rerouting.adaptation-steps", "18",
            "--routing-algorithm", "astar", "--time-to-teleport", "300", "--ignore-route-errors",
            "--tripinfo-output", str(out / "raw" / "tripinfo.xml"),
            "--statistic-output", str(out / "raw" / "stats.xml"),
            "--no-step-log", "--no-warnings", "--duration-log.disable"]
    traci.start(args)
    closures.apply_runtime(traci, runtime, active)

    ops = reb = None
    if not st_df.empty:
        stations = {r.station_id: Station(r.station_id, r.name, r.lat, r.lon, r.x, r.y, r.edge, r.pos,
                                          int(r.capacity), int(r.stock0), int(r.truck_lane))
                    for r in st_df.itertuples()}
        ops = TashuOps(traci, stations, sc.tashu.walk_radius_m, sc.tashu.walk_speed_mps)
        n_req = ops.push_requests(requests)
        depot_sid = sc.tashu.rebalancing.depot_station or st_df.station_id.iat[0]
        reb = Rebalancer(traci, ops, sc.tashu.rebalancing, stations[depot_sid].edge)
        log(f"[{sc.id}] tashu requests queued: {n_req}")

    # ---------------------------------------------------------------- main loop
    fw0, fw1 = (TimeWindow._sec(x) for x in sc.output.fcd_window)
    fcd_every = max(1, int(round(sc.output.fcd_period_s / sc.step_length)))
    fcd_rows, step = [], 0
    t = float(t0)
    while t < t1:
        traci.simulationStep()
        t = traci.simulation.getTime()
        step += 1
        if sc.output.fcd and fw0 <= t < fw1 and step % fcd_every == 0:
            V = traci.vehicle
            for vid in V.getIDList():
                x, y = V.getPosition(vid)
                fcd_rows.append((t, vid, x, y, V.getAngle(vid), V.getSpeed(vid), V.getTypeID(vid), V.getLaneID(vid)))
        if ops is not None:
            arrived = traci.simulation.getArrivedIDList()
            ops.step(t, arrived)
            reb.step(t, set(arrived))
            if int(t) % 60 == 0:
                ops.log_stock(t)
    traci.close()

    # ---------------------------------------------------------------- post-process
    link = edgedata.parse_edgedata(out / "raw" / "edgedata.xml")
    link_bike = edgedata.parse_edgedata(out / "raw" / "edgedata_bike.xml")
    trip = edgedata.parse_tripinfo(out / "raw" / "tripinfo.xml")
    if fcd_rows:
        edgedata.fcd_table(fcd_rows, net, sc.output.fcd_bbox).to_parquet(out / "trajectories.parquet")
    link.to_parquet(out / "link_state.parquet")
    link_bike.to_parquet(out / "link_state_bike.parquet")
    trip.to_parquet(out / "tripinfo.parquet")
    events = ops.events_df() if ops else pd.DataFrame(columns=["t_s", "kind", "bike_vid", "station_id",
                                                               "other_station", "detail"])
    jobs = reb.jobs_table() if reb else []
    if ops:
        events.to_parquet(out / "tashu_events.parquet")
        ops.stock_df().to_parquet(out / "tashu_stock.parquet")
        st_df.to_csv(out / "stations.csv", index=False)
    pd.DataFrame(jobs).to_csv(out / "truck_jobs.csv", index=False)
    stats = {k: v for el in ET.parse(out / "raw" / "stats.xml").getroot() for k, v in el.attrib.items()
             if el.tag in ("vehicles", "teleports")}
    corr = kpi.corridor_edges(net, region.corridor_edges_regex, bbox=region.corridor_bbox)
    bridge = kpi.corridor_edges(net, "대덕대교", bridge_only=True)
    res = kpi.summarize(link, trip, events, jobs, corr, bridge, tb, t1, stats)
    res.update({"scenario": sc.id, "seed": seed, "date": sc.date, "closures": [c.id for c in active],
                "lanes_closed": len(plan), "car_trips_generated": n_cars0, "car_trips_after_shift": len(cars),
                "wall_s": round(time.time() - t_wall, 1)})
    (out / "kpi.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[{sc.id}] done in {res['wall_s']} s -> {out}")
    return res
