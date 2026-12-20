"""Schematic test network around 대덕대교 — for pipeline tests when no OSM extract is available.

Coordinates are hand-placed approximations of the corridor's layout (three river crossings,
a road row on each bank, three zones per bank). It is NOT the real geometry and must not be
used for calibration; the real network comes from `build_osm.py`.

Layout (north up):

        K ──── N_W ───────── N_C ── P_C ── R            north bank zones: K, R, S2
                │  엑스포로(근사)  │                 \\
          만년교(근사)       대덕대교           N_E ── S2
                │                │                │
        S_W ──── S_C ─────────── S_E      둔산대교(근사)   south bank row
         │       │               │
        D_W ──── D_C ─────────── D_E      south zones
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from xml.sax.saxutils import quoteattr

from ..config import machine_tool

NODES = {  # id: (lon, lat, type)
    "D_W": (127.3700, 36.3520, "traffic_light"),
    "D_C": (127.3855, 36.3520, "traffic_light"),
    "D_E": (127.4000, 36.3520, "traffic_light"),
    "S_W": (127.3700, 36.3645, "traffic_light"),
    "S_C": (127.3855, 36.3645, "traffic_light"),   # 대덕대교네거리 (근사)
    "S_E": (127.4000, 36.3645, "traffic_light"),
    "N_W": (127.3700, 36.3710, "traffic_light"),
    "N_C": (127.3855, 36.3700, "traffic_light"),   # 대덕대교 북단 (근사)
    "N_E": (127.4000, 36.3710, "traffic_light"),
    "P_C": (127.3855, 36.3760, "traffic_light"),   # 과학공원네거리 (근사)
    "K":   (127.3580, 36.3710, "priority"),
    "R":   (127.3855, 36.3880, "priority"),
    "S2":  (127.4060, 36.3860, "priority"),
}
# zone stub: (zone node, stub lon, stub lat)
ZONES = {
    "DW": ("D_W", 127.3700, 36.3450), "DC": ("D_C", 127.3855, 36.3450), "DE": ("D_E", 127.4000, 36.3450),
    "K": ("K", 127.3500, 36.3710), "R": ("R", 127.3855, 36.3950), "S2": ("S2", 127.4110, 36.3920),
}
# (a, b, lanes per direction, speed km/h, name, params)
LINKS = [
    ("D_C", "S_C", 4, 60, "대덕대로", {}),
    ("S_C", "N_C", 5, 60, "대덕대로", {"bridge": "yes", "bridge:name": "대덕대교"}),
    ("N_C", "P_C", 5, 60, "대덕대로", {}),
    ("P_C", "R", 4, 60, "대덕대로", {}),
    ("S_W", "N_W", 2, 50, "만년교(근사)", {"bridge": "yes"}),
    ("S_E", "N_E", 3, 60, "둔산대교(근사)", {"bridge": "yes"}),
    ("S_W", "S_C", 3, 60, "둔산대로(근사)", {}),
    ("S_C", "S_E", 3, 60, "둔산대로(근사)", {}),
    ("N_W", "N_C", 3, 60, "엑스포로(근사)", {}),
    ("N_C", "N_E", 3, 60, "엑스포로(근사)", {}),
    ("D_W", "D_C", 3, 60, "남측 간선(근사)", {}),
    ("D_C", "D_E", 3, 60, "남측 간선(근사)", {}),
    ("D_W", "S_W", 3, 60, "만년로(근사)", {}),
    ("D_E", "S_E", 3, 60, "남북 간선(근사)", {}),
    ("N_W", "K", 3, 60, "대학로(근사)", {}),
    ("N_E", "S2", 3, 60, "북동 간선(근사)", {}),
]


def write_plain(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    nod, edg = out_dir / "schematic.nod.xml", out_dir / "schematic.edg.xml"
    lines = ["<nodes>"]
    for nid, (lon, lat, typ) in NODES.items():
        lines.append(f'  <node id="{nid}" x="{lon}" y="{lat}" type="{typ}"/>')
    for z, (_, lon, lat) in ZONES.items():
        lines.append(f'  <node id="z_{z}" x="{lon}" y="{lat}" type="priority"/>')
    lines.append("</nodes>")
    nod.write_text("\n".join(lines), encoding="utf-8")

    def edge(eid, a, b, n, v, name, params, bike=True):
        ps = "".join(f"<param key={quoteattr(k)} value={quoteattr(val)}/>" for k, val in params.items())
        bl = ' bikeLaneWidth="1.5"' if bike else ""          # separate bike lane at index 0
        return (f'  <edge id="{eid}" from="{a}" to="{b}" numLanes="{n}" speed="{v / 3.6:.2f}"{bl} '
                f'name={quoteattr(name)}>{ps}</edge>')

    lines = ["<edges>"]
    for a, b, n, v, name, params in LINKS:
        lines.append(edge(f"{a}__{b}", a, b, n, v, name, params))
        lines.append(edge(f"{b}__{a}", b, a, n, v, name, params))
    for z, (node, _, _) in ZONES.items():
        lines.append(edge(f"in_{z}", f"z_{z}", node, 3, 60, f"zone {z}", {}, bike=False))
        lines.append(edge(f"out_{z}", node, f"z_{z}", 3, 60, f"zone {z}", {}, bike=False))
    lines.append("</edges>")
    edg.write_text("\n".join(lines), encoding="utf-8")
    return nod, edg


def build(net_file: str | Path) -> Path:
    net_file = Path(net_file)
    nod, edg = write_plain(net_file.parent)
    cmd = [str(machine_tool("netconvert")), "--node-files", str(nod), "--edge-files", str(edg), "--proj.utm",
           "--output.street-names", "--tls.default-type", "static", "--tls.cycle.time", "120",
           "--junctions.corner-detail", "5", "--no-turnarounds.except-deadend",
           "-o", str(net_file)]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return net_file
