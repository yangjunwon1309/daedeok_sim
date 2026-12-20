"""Rebalancing trucks that drive in the same SUMO traffic (and so are slowed by the closure).

Strategy A: none.
Strategy B (greedy): every `interval_min`, each idle truck takes the emptiest station
    (stock <= low * capacity) and the nearest station with surplus (stock >= high * capacity),
    drives depot/last position -> surplus (stop, pick) -> deficit (stop, drop).
Strategy C: OR-Tools pickup-and-delivery VRP over all deficits — hook only (`plan_c`), not yet
    implemented; raises NotImplementedError so a run never silently falls back to B.

Job log schema: job_id, truck, t_dispatch, t_pick, t_drop, from_station, to_station, bikes, km
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..config import RebalancingCfg
from .tashu_ops import TashuOps

LOW, HIGH = 0.2, 0.6


@dataclass
class Job:
    job_id: str
    truck: int
    vid: str
    pick: str
    drop: str
    t_dispatch: float
    n_target: int
    phase: str = "to_pick"                 # to_pick -> to_drop -> done
    carried: int = 0
    t_pick: float = float("nan")
    t_drop: float = float("nan")
    km: float = 0.0


@dataclass
class Rebalancer:
    traci: object
    ops: TashuOps
    cfg: RebalancingCfg
    depot_edge: str
    jobs: list = field(default_factory=list)
    _active: dict = field(default_factory=dict)         # truck -> Job
    _last_edge: dict = field(default_factory=dict)
    _next_t: float = -1.0
    _n: int = 0

    def step(self, t: float, arrived: set) -> None:
        if self.cfg.strategy == "A":
            return
        if self.cfg.strategy == "C":
            raise NotImplementedError("strategy C (OR-Tools VRP) is a planned extension, see module doc")
        for truck, job in list(self._active.items()):
            self._advance(t, truck, job, arrived)
        if t >= self._next_t:
            self._next_t = t + self.cfg.interval_min * 60
            for truck in range(self.cfg.trucks):
                if truck not in self._active:
                    self._dispatch(t, truck)

    # ------------------------------------------------------------------ planning
    def _dispatch(self, t: float, truck: int) -> None:
        st = self.ops.stations
        busy = {j.pick for j in self._active.values()} | {j.drop for j in self._active.values()}
        fill = {s: v.stock / max(v.capacity, 1) for s, v in st.items() if s not in busy}
        deficits = sorted((f, s) for s, f in fill.items() if f <= LOW)
        if not deficits:
            return
        drop = deficits[0][1]
        surplus = [s for s, f in fill.items() if f >= HIGH and s != drop]
        if not surplus:
            return
        dx, dy = st[drop].x, st[drop].y
        pick = min(surplus, key=lambda s: np.hypot(st[s].x - dx, st[s].y - dy))
        want = int(round(0.5 * st[drop].capacity)) - st[drop].stock
        give = st[pick].stock - int(round(0.5 * st[pick].capacity))
        n = max(1, min(self.cfg.capacity, want, give))
        start = self._last_edge.get(truck, self.depot_edge)
        tr = self.traci
        leg1 = tr.simulation.findRoute(start, st[pick].edge, vType="truck").edges
        leg2 = tr.simulation.findRoute(st[pick].edge, st[drop].edge, vType="truck").edges
        if not leg1 or not leg2:
            return
        edges = list(leg1) + list(leg2[1:])
        vid = f"truck{truck}_{self._n}"
        self._n += 1
        tr.route.add(f"r_{vid}", edges)
        tr.vehicle.add(vid, f"r_{vid}", typeID="truck", depart="now", departLane="best")
        tr.vehicle.setStop(vid, st[pick].edge, pos=st[pick].pos, laneIndex=st[pick].truck_lane, duration=self.cfg.stop_s)
        tr.vehicle.setStop(vid, st[drop].edge, pos=st[drop].pos, laneIndex=st[drop].truck_lane, duration=self.cfg.stop_s)
        job = Job(f"job{self._n}", truck, vid, pick, drop, t, n)
        self._active[truck] = job
        self.jobs.append(job)

    def _advance(self, t: float, truck: int, job: Job, arrived: set) -> None:
        tr = self.traci
        if job.vid in arrived:
            job.phase = "done"
            self._last_edge[truck] = self.ops.stations[job.drop].edge
            del self._active[truck]
            return
        try:                                                   # not yet inserted -> unknown to TraCI
            job.km = tr.vehicle.getDistance(job.vid) / 1000
            if not tr.vehicle.isStopped(job.vid):
                return
            edge = tr.vehicle.getRoadID(job.vid)
        except Exception:
            return
        st = self.ops.stations
        if job.phase == "to_pick" and edge == st[job.pick].edge:
            k = min(job.n_target, st[job.pick].stock)
            st[job.pick].stock -= k
            job.carried, job.t_pick, job.phase = k, t, "to_drop"
        elif job.phase == "to_drop" and edge == st[job.drop].edge:
            room = st[job.drop].capacity - st[job.drop].stock
            k = min(job.carried, max(room, 0))
            st[job.drop].stock += k
            st[job.pick].stock += job.carried - k             # leftovers counted back (simplification)
            job.t_drop, job.phase = t, "dropped"

    def jobs_table(self) -> list[dict]:
        return [{"job_id": j.job_id, "truck": j.truck, "t_dispatch": j.t_dispatch, "t_pick": j.t_pick,
                 "t_drop": j.t_drop, "from_station": j.pick, "to_station": j.drop, "bikes": j.carried,
                 "km": round(j.km, 3)} for j in self.jobs]
