"""Configuration schema (region + scenario) and YAML loading.

All times inside the engine are seconds since local midnight of `scenario.date`
(SUMO `begin`/`end` use the same clock), so 17:00 == 61200.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Optional, get_args, get_origin, get_type_hints

import yaml


# --------------------------------------------------------------------------- region
@dataclass
class BBox:
    west: float
    south: float
    east: float
    north: float

    def contains(self, lon: float, lat: float) -> bool:
        return self.west <= lon <= self.east and self.south <= lat <= self.north

    def as_list(self) -> list[float]:
        return [self.west, self.south, self.east, self.north]


@dataclass
class NetworkCfg:
    source: str = "osm"                     # osm | schematic
    osm_file: Optional[str] = None          # .osm / .osm.pbf (pbf needs osmium to clip)
    net_file: str = "data/processed/net/region.net.xml"
    vclasses: list[str] = field(default_factory=lambda: ["passenger", "bicycle", "delivery", "bus"])


@dataclass
class RegionCfg:
    name: str
    bbox: BBox
    network: NetworkCfg
    utm_epsg: int = 32652                   # UTM 52N (SUMO internal projection for Daejeon)
    corridor_edges_regex: str = "대덕대교|대덕대로"   # KPI corridor: 대덕대교네거리~과학공원네거리
    corridor_bbox: Optional[BBox] = None              # edge midpoint must lie inside


@dataclass
class MachineCfg:
    """Local machine paths and resource measurements from configs/machine.yaml."""

    tools: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, Any] = field(default_factory=dict)
    machine: dict[str, Any] = field(default_factory=dict)

    @property
    def repo(self) -> Path:
        value = self.paths.get("repo")
        if not value:
            raise ValueError("configs/machine.yaml is missing paths.repo; run bash scripts/find_tools.sh")
        return Path(value).expanduser()

    @property
    def raw_source_dir(self) -> Path:
        value = self.paths.get("raw_source_dir")
        if not value:
            raise ValueError("configs/machine.yaml is missing paths.raw_source_dir; run bash scripts/find_tools.sh")
        return Path(value).expanduser()


# --------------------------------------------------------------------------- scenario
@dataclass
class TimeWindow:
    begin: str = "17:00"
    end: str = "20:00"
    warmup_min: int = 30                    # simulated before `begin`, excluded from KPIs

    @staticmethod
    def _sec(hhmm: str) -> int:
        h, m = hhmm.split(":")
        return int(h) * 3600 + int(m) * 60

    @property
    def begin_s(self) -> int:
        return self._sec(self.begin)

    @property
    def end_s(self) -> int:
        return self._sec(self.end)

    @property
    def sim_begin_s(self) -> int:
        return self.begin_s - self.warmup_min * 60


@dataclass
class LaneRule:
    """Keeps `keep_lanes` lanes open on matched edges whose heading lies in `heading_deg`.

    heading is the compass bearing of the edge (0 = north, 90 = east), interval may wrap
    (e.g. [315, 45]). `keep_side: right` keeps the rightmost lanes (SUMO lane index 0..k-1)
    and closes the inner/left ones.
    """
    heading_deg: list[float]
    keep_lanes: int
    keep_side: str = "right"
    label: str = ""


@dataclass
class EdgeSelector:
    name_regex: Optional[str] = None        # matches edge name (OSM name) or param bridge:name
    edges: list[str] = field(default_factory=list)
    bbox: Optional[BBox] = None             # edge midpoint must lie inside


@dataclass
class Closure:
    id: str
    selector: EdgeSelector
    lane_rules: list[LaneRule]
    period: list[str]                       # [YYYY-MM-DD, YYYY-MM-DD] inclusive
    mode: str = "runtime"                   # runtime (TraCI lane.setDisallowed) | static (netconvert patch)
    source: str = ""
    speed_limit_kmh: Optional[float] = None

    def active_on(self, day: dt.date) -> bool:
        a, b = (dt.date.fromisoformat(p) for p in self.period)
        return a <= day <= b


@dataclass
class CarDemandCfg:
    mode: str = "trips"                     # trips (SUMO trip/route files) | counts (routeSampler) | synthetic
    files: list[str] = field(default_factory=list)
    counts_csv: Optional[str] = None
    link_mapping_csv: Optional[str] = None
    scale: float = 1.0
    rerouting_probability: float = 0.3
    rerouting_period_s: int = 120


@dataclass
class TashuModelCfg:
    trips_glob: Optional[str] = None
    bin_min: int = 15
    bandwidth_min: float = 45.0
    shrink_k: float = 30.0                  # empirical-Bayes pseudo-count toward district profile
    day_type: str = "weekday"               # weekday | weekend
    train_months: list[int] = field(default_factory=list)   # empty = all months
    season_factor: float = 1.0              # multiplier for the target month (e.g. 2024 Oct->Nov ratio)
    dest_alpha: float = 0.5                 # Dirichlet smoothing mass for destinations
    dest_decay_m: float = 1500.0            # distance-decay length of the destination prior
    inventory_csv: Optional[str] = None     # station stock snapshots (censoring correction)


@dataclass
class RebalancingCfg:
    strategy: str = "B"                     # A none | B greedy deficit | C OR-Tools (hook)
    trucks: int = 1
    interval_min: int = 20
    capacity: int = 15
    stop_s: int = 120
    depot_station: Optional[str] = None


@dataclass
class TashuCfg:
    enabled: bool = True
    model: TashuModelCfg = field(default_factory=TashuModelCfg)
    capacity_default: int = 10
    initial_stock: str = "reconstruct"      # reconstruct (from bike ids) | uniform
    initial_stock_uniform: int = 5
    walk_radius_m: float = 300.0
    walk_speed_mps: float = 1.2
    rebalancing: RebalancingCfg = field(default_factory=RebalancingCfg)


@dataclass
class ModalShiftCfg:
    p: float = 0.0                          # share of eligible car trips moved to Tashu (assumption)
    max_trip_km: float = 5.0
    station_radius_m: float = 400.0


@dataclass
class OutputCfg:
    dir: str = "runs"
    edgedata_period_s: int = 60
    fcd: bool = True                        # object trajectories recorded through libsumo
    fcd_period_s: float = 2.0
    fcd_window: list[str] = field(default_factory=lambda: ["17:30", "17:45"])   # size control
    fcd_bbox: Optional[BBox] = None         # only objects inside (lon/lat)


@dataclass
class ScenarioCfg:
    id: str
    region: str                             # path to region yaml
    date: str
    time: TimeWindow = field(default_factory=TimeWindow)
    seeds: list[int] = field(default_factory=lambda: [1])
    closures: list[Closure] = field(default_factory=list)
    car_demand: CarDemandCfg = field(default_factory=CarDemandCfg)
    tashu: TashuCfg = field(default_factory=TashuCfg)
    modal_shift: ModalShiftCfg = field(default_factory=ModalShiftCfg)
    output: OutputCfg = field(default_factory=OutputCfg)
    step_length: float = 1.0

    @property
    def day(self) -> dt.date:
        return dt.date.fromisoformat(self.date)


# --------------------------------------------------------------------------- loader
def _build(tp: Any, value: Any) -> Any:
    origin = get_origin(tp)
    if value is None:
        return None
    if origin is list:
        (inner,) = get_args(tp)
        return [_build(inner, v) for v in value]
    if origin is not None and type(None) in get_args(tp):          # Optional[X]
        inner = [a for a in get_args(tp) if a is not type(None)][0]
        return _build(inner, value)
    if is_dataclass(tp):
        hints = get_type_hints(tp)
        known = {f.name for f in fields(tp)}
        unknown = set(value) - known
        if unknown:
            raise ValueError(f"{tp.__name__}: unknown keys {sorted(unknown)}")
        return tp(**{k: _build(hints[k], v) for k, v in value.items()})
    return value


def load_region(path: str | Path) -> RegionCfg:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["region"]
    return _build(RegionCfg, raw)


def load_scenario(path: str | Path) -> ScenarioCfg:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["scenario"]
    return _build(ScenarioCfg, raw)


def load_machine(path: str | Path = "configs/machine.yaml") -> MachineCfg:
    """Load local paths; fail with the setup command when machine discovery has not run."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"Machine settings not found: {p}. Run `bash scripts/find_tools.sh` first.")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Could not read machine settings at {p}; rerun `bash scripts/find_tools.sh`: {exc}") from exc
    try:
        return _build(MachineCfg, raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid machine settings at {p}; rerun `bash scripts/find_tools.sh`: {exc}") from exc


def machine_tool(name: str) -> Path:
    """Resolve a discovered executable or tool directory from machine.yaml."""
    machine = load_machine()
    value = machine.tools.get(name)
    if not value:
        raise FileNotFoundError(f"tools.{name} is missing from configs/machine.yaml; run `bash scripts/find_tools.sh`")
    path = Path(str(value)).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Configured tools.{name} path does not exist: {path}; run `bash scripts/find_tools.sh`")
    return path
