"""Construction closures: select edges, decide which lanes close, apply them, export geometry.

Two application modes:
  runtime — after SUMO starts, closed lanes get `allow=authority` via TraCI. Geometry and
            junction connections are unchanged; vehicles must merge into the open lanes before
            the work zone, which is what the 3D map shows (barrier on the closed lanes).
  static  — a patched copy of the network is written with netconvert (same permissions,
            baked in). Use this for multi-year closures so that the TLS programs and lane
            connections can be re-guessed (`--tls.rebuild`).
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import sumolib

from ..config import Closure, ScenarioCfg, machine_tool
from ..geo import bearing_xy, in_heading_interval

CLOSED_ALLOW = ["authority"]


@dataclass
class LaneClosure:
    closure_id: str
    edge_id: str
    lane_index: int
    lane_id: str
    rule_label: str


def edge_mid_xy(edge) -> tuple[float, float]:
    """Point halfway along the edge shape."""
    from shapely.geometry import LineString
    p = LineString(edge.getShape()).interpolate(0.5, normalized=True)
    return p.x, p.y


def edge_heading(edge) -> float:
    sh = edge.getShape()
    return bearing_xy(sh[0][0], sh[0][1], sh[-1][0], sh[-1][1])


def select_edges(net: sumolib.net.Net, closure: Closure) -> list:
    sel = closure.selector
    rx = re.compile(sel.name_regex) if sel.name_regex else None
    out = []
    for e in net.getEdges(withInternal=False):
        if e.getFunction() == "internal":
            continue
        hit = e.getID() in sel.edges
        if rx is not None and not hit:
            hit = bool(rx.search(e.getName() or "") or rx.search(e.getParam("bridge:name", "") or ""))
        if hit and sel.bbox is not None:
            lon, lat = net.convertXY2LonLat(*edge_mid_xy(e))
            hit = sel.bbox.contains(lon, lat)
        if hit:
            out.append(e)
    return out


def plan_lane_closures(net: sumolib.net.Net, closure: Closure) -> list[LaneClosure]:
    plan = []
    for e in select_edges(net, closure):
        h = edge_heading(e)
        rule = next((r for r in closure.lane_rules if in_heading_interval(h, *r.heading_deg)), None)
        if rule is None:
            continue
        car_lanes = [ln for ln in e.getLanes() if ln.allows("passenger")]
        n = len(car_lanes)
        if rule.keep_lanes >= n:
            continue
        ordered = sorted(car_lanes, key=lambda ln: ln.getIndex())        # index 0 = rightmost
        closed = ordered[rule.keep_lanes:] if rule.keep_side == "right" else ordered[: n - rule.keep_lanes]
        plan += [LaneClosure(closure.id, e.getID(), ln.getIndex(), ln.getID(), rule.label) for ln in closed]
    return plan


def active_plan(net: sumolib.net.Net, sc: ScenarioCfg) -> tuple[list[LaneClosure], list[Closure]]:
    active = [c for c in sc.closures if c.active_on(sc.day)]
    plan = [lc for c in active for lc in plan_lane_closures(net, c)]
    return plan, active


def apply_runtime(traci, plan: list[LaneClosure], closures: list[Closure]) -> None:
    for lc in plan:
        traci.lane.setAllowed(lc.lane_id, CLOSED_ALLOW)
    for c in closures:
        if c.speed_limit_kmh:
            for e in {lc.edge_id for lc in plan if lc.closure_id == c.id}:
                traci.edge.setMaxSpeed(e, c.speed_limit_kmh / 3.6)


def write_static_net(net_file: Path, plan: list[LaneClosure], out_file: Path) -> Path:
    """Patch lane permissions into a copy of the network (plain-xml round trip)."""
    work = out_file.parent / (out_file.stem + "_plain")
    work.mkdir(parents=True, exist_ok=True)
    prefix = work / "p"
    netconvert = str(machine_tool("netconvert"))
    subprocess.run([netconvert, "-s", str(net_file), "--plain-output-prefix", str(prefix)],
                   check=True, capture_output=True)
    patch = work / "closure.edg.xml"
    rows = ["<edges>"]
    for eid in sorted({lc.edge_id for lc in plan}):
        lanes = "".join(f'<lane index="{lc.lane_index}" allow="{" ".join(CLOSED_ALLOW)}"/>'
                        for lc in plan if lc.edge_id == eid)
        rows.append(f'  <edge id="{eid}">{lanes}</edge>')
    rows.append("</edges>")
    patch.write_text("\n".join(rows), encoding="utf-8")
    # drop explicit connections touching closed edges (and the TLS programs that index them) so that
    # netconvert re-guesses lane-to-lane connections into the open lanes only
    import xml.etree.ElementTree as ET
    closed_edges = {lc.edge_id for lc in plan}
    con = ET.parse(f"{prefix}.con.xml")
    # netconvert only guesses connections for edges that have none given, so every connection of
    # an edge feeding a closed edge is dropped as well (its whole fan-out is re-guessed)
    feeders = {c.get("from") for c in con.getroot() if c.tag == "connection" and c.get("to") in closed_edges}
    reguess = closed_edges | feeders
    dropped_tl = set()
    for c in list(con.getroot()):
        if c.tag == "connection" and c.get("from") in reguess:
            con.getroot().remove(c)
    con.write(f"{prefix}.con.xml", encoding="utf-8")
    tll = ET.parse(f"{prefix}.tll.xml")
    for c in tll.getroot():
        if c.tag == "connection" and (c.get("from") in reguess or c.get("to") in closed_edges):
            dropped_tl.add(c.get("tl"))
    for c in list(tll.getroot()):
        if (c.tag == "tlLogic" and c.get("id") in dropped_tl) or (c.tag == "connection" and c.get("tl") in dropped_tl):
            tll.getroot().remove(c)
    tll.write(f"{prefix}.tll.xml", encoding="utf-8")
    cmd = [netconvert, "--node-files", f"{prefix}.nod.xml", "--edge-files", f"{prefix}.edg.xml,{patch}",
           "--connection-files", f"{prefix}.con.xml", "--tllogic-files", f"{prefix}.tll.xml",
           "--output.street-names", "-o", str(out_file)]
    if Path(f"{prefix}.typ.xml").exists():
        cmd += ["--type-files", f"{prefix}.typ.xml"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"netconvert (static closure) failed:\n{r.stderr[-2000:]}")
    return out_file


def export_geojson(net: sumolib.net.Net, plan: list[LaneClosure], path: Path) -> None:
    feats = []
    for lc in plan:
        lane = net.getLane(lc.lane_id)
        coords = [list(net.convertXY2LonLat(x, y)) for x, y in lane.getShape()]
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
                      "properties": {"closure": lc.closure_id, "edge": lc.edge_id, "lane": lc.lane_index,
                                     "rule": lc.rule_label, "width_m": lane.getWidth()}})
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False),
                    encoding="utf-8")
