"""Tashu station operations inside the libsumo loop.

Each rental request (t_s, o_id, d_id) is served at the origin if a bike is docked; otherwise the
rider walks to the nearest station within `walk_radius_m` that still has bikes (one retry
chain, stations already tried are skipped) or gives up (`fail_empty`). Served rentals become
SUMO vehicles of vType `tashu` (vClass bicycle) routed origin edge -> destination edge, so
bikes share the road with cars and see the same closures. On arrival the bike docks at the
destination, or at the nearest station with a free dock (`overflow`).

Event log schema: t_s, kind, bike_vid, station_id, other_station, detail
kinds: rent, return, redirect_empty, fail_empty, overflow, no_route, same_edge
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import sumolib


@dataclass
class Station:
    sid: str
    name: str
    lat: float
    lon: float
    x: float
    y: float
    edge: str
    pos: float
    capacity: int
    stock: int
    truck_lane: int = 0


def attach_stations(net: sumolib.net.Net, stations: pd.DataFrame, capacity_default: int,
                    max_dist_m: float = 150.0) -> pd.DataFrame:
    """Snap stations to the nearest edge that has a lane for bicycles and a lane for delivery trucks."""
    rows = []
    for r in stations.itertuples():
        x, y = net.convertLonLat2XY(r.lon, r.lat)
        best = None
        for lane, dist in net.getNeighboringLanes(x, y, max_dist_m):
            e = lane.getEdge()
            lanes = e.getLanes()
            if e.getFunction() == "internal" or not (any(l.allows("bicycle") for l in lanes)
                                                       and any(l.allows("delivery") for l in lanes)):
                continue
            if e.getID().startswith(("in_", "out_")):           # schematic zone stubs
                continue
            if best is None or dist < best[1]:
                best = (e, dist)
        if best is None:
            continue
        e = best[0]
        pos, _ = e.getLanes()[0].getClosestLanePosAndDist((x, y))
        L = e.getLength()
        truck_lane = next(l.getIndex() for l in e.getLanes() if l.allows("delivery"))
        rows.append({**r._asdict(), "x": x, "y": y, "edge": e.getID(), "truck_lane": truck_lane,
                     "pos": float(np.clip(pos, min(5.0, L / 3), max(L - 5.0, L * 2 / 3))),
                     "capacity": int(getattr(r, "capacity", capacity_default) or capacity_default),
                     "snap_m": best[1]})
    return pd.DataFrame(rows).drop(columns=["Index"], errors="ignore")


@dataclass
class TashuOps:
    traci: object
    stations: dict[str, Station]
    walk_radius_m: float = 300.0
    walk_speed: float = 1.2
    events: list = field(default_factory=list)
    stock_log: list = field(default_factory=list)
    _queue: list = field(default_factory=list)           # heap of (t, seq, o_id, d_id, tried, source)
    _bikes: dict = field(default_factory=dict)           # vid -> (o_id, d_id, t_rent)
    _seq: int = 0
    _delayed_returns: list = field(default_factory=list)

    def __post_init__(self):
        ids = list(self.stations)
        self._ids = ids
        self._xy = np.array([[self.stations[s].x, self.stations[s].y] for s in ids])

    # ------------------------------------------------------------------ requests
    def push_requests(self, req: pd.DataFrame) -> int:
        n = 0
        for r in req.itertuples():
            if r.o_id in self.stations and r.d_id in self.stations:
                self._push(r.t_s, r.o_id, r.d_id, (), getattr(r, "source", "model"))
                n += 1
        return n

    def _push(self, t, o, d, tried, source):
        heapq.heappush(self._queue, (t, self._seq, o, d, tried, source))
        self._seq += 1

    def _log(self, t, kind, vid, s, other="", detail=""):
        self.events.append((t, kind, vid, s, other, detail))

    def _nearest(self, sid: str, ok) -> tuple[str, float] | None:
        st = self.stations[sid]
        d = np.hypot(self._xy[:, 0] - st.x, self._xy[:, 1] - st.y)
        for k in np.argsort(d):
            if d[k] > self.walk_radius_m:
                return None
            cand = self._ids[k]
            if cand != sid and ok(cand):
                return cand, float(d[k])
        return None

    # ------------------------------------------------------------------ step
    def step(self, t: float, arrived: list[str]) -> None:
        tr = self.traci
        while self._queue and self._queue[0][0] <= t:
            _, _, o, d, tried, source = heapq.heappop(self._queue)
            st = self.stations[o]
            if st.stock > 0:
                self._rent(t, o, d, source)
            else:
                alt = self._nearest(o, lambda s: self.stations[s].stock > 0 and s not in tried)
                if alt is None:
                    self._log(t, "fail_empty", "", o, d, source)
                else:
                    self._log(t, "redirect_empty", "", o, alt[0], f"{alt[1]:.0f}m")
                    self._push(t + alt[1] / self.walk_speed, alt[0], d, tried + (o,), source)
        while self._delayed_returns and self._delayed_returns[0][0] <= t:
            _, vid, d = heapq.heappop(self._delayed_returns)
            self._dock(t, vid, d)
        for vid in arrived:
            if vid in self._bikes:
                self._dock(t, vid, self._bikes[vid][1])

    def _rent(self, t, o, d, source):
        tr = self.traci
        so, sd = self.stations[o], self.stations[d]
        vid = f"bike_{self._seq}_{o}"
        self._seq += 1
        so.stock -= 1
        self._bikes[vid] = (o, d, t)
        self._log(t, "rent", vid, o, d, source)
        if so.edge == sd.edge:
            dist = abs(sd.pos - so.pos) + 1.0
            heapq.heappush(self._delayed_returns, (t + dist / 4.0, vid, d))
            self._log(t, "same_edge", vid, o, d)
            return
        route = tr.simulation.findRoute(so.edge, sd.edge, vType="tashu")
        if not route.edges:
            self._log(t, "no_route", vid, o, d)
            heapq.heappush(self._delayed_returns, (t + 1, vid, o))     # bike stays at origin
            self._bikes[vid] = (o, o, t)
            return
        rid = f"r_{vid}"
        tr.route.add(rid, list(route.edges))
        tr.vehicle.add(vid, rid, typeID="tashu", depart="now", departPos=f"{so.pos:.1f}",
                       arrivalPos=f"{sd.pos:.1f}", departLane="0", departSpeed="0")

    def _dock(self, t, vid, d):
        o, _, t_rent = self._bikes.pop(vid, (None, d, t))
        st = self.stations[d]
        if st.stock < st.capacity:
            st.stock += 1
            self._log(t, "return", vid, d, o or "", f"{t - t_rent:.0f}s")
            return
        alt = self._nearest(d, lambda s: self.stations[s].stock < self.stations[s].capacity)
        target = alt[0] if alt else d
        self.stations[target].stock += 1
        self._log(t, "overflow", vid, d, target, "redocked" if alt else "over_capacity")

    def log_stock(self, t: float) -> None:
        for s in self.stations.values():
            self.stock_log.append((t, s.sid, s.stock))

    def events_df(self) -> pd.DataFrame:
        return pd.DataFrame(self.events, columns=["t_s", "kind", "bike_vid", "station_id", "other_station", "detail"])

    def stock_df(self) -> pd.DataFrame:
        return pd.DataFrame(self.stock_log, columns=["t_s", "station_id", "bikes"])
