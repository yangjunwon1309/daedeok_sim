"""Build the real SUMO network from an OpenStreetMap extract.

Input: an .osm or .osm.pbf covering Daejeon (e.g. the South Korea extract from Geofabrik,
or an Overpass export of the bbox). .pbf is clipped to the bbox with `osmium` first
(netconvert reads .osm XML only).

Kept OSM tags as edge params (`bridge`, `bridge:name`, `lanes`, ...), so closure selectors can
match `bridge:name=대덕대교` even when the way's `name` is the street name (대덕대로).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from ..config import RegionCfg, machine_tool

NETCONVERT_OPTS = [
    "--geometry.remove", "--ramps.guess", "--junctions.join", "--junctions.corner-detail", "5",
    "--tls.guess-signals", "--tls.discard-simple", "--tls.join", "--tls.default-type", "actuated",
    "--remove-edges.isolated", "--output.street-names", "--output.original-names",
    "--osm.all-attributes", "--osm.extra-attributes", "bridge,bridge:name,lanes,lanes:forward,lanes:backward,ref",
    "--osm.bike-access", "--no-turnarounds.except-deadend",
]


def clip_pbf(pbf: Path, bbox: list[float], out_osm: Path) -> Path:
    osmium = machine_tool("osmium")
    w, s, e, n = bbox
    subprocess.run([str(osmium), "extract", "-b", f"{w},{s},{e},{n}", "--overwrite",
                    "-o", str(out_osm), str(pbf)], check=True)
    return out_osm


def build(region: RegionCfg) -> Path:
    src = Path(region.network.osm_file or "")
    if not src.exists():
        raise FileNotFoundError(f"OSM extract not found: {src}")
    net = Path(region.network.net_file)
    net.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix == ".pbf":
        src = clip_pbf(src, region.bbox.as_list(), net.with_suffix(".clip.osm"))
    w, s, e, n = region.bbox.as_list()
    cmd = [str(machine_tool("netconvert")), "--osm-files", str(src), "-o", str(net),
           "--keep-edges.in-geo-boundary", f"{w},{s},{e},{n}",
           "--keep-edges.by-vclass", ",".join(region.network.vclasses),
           *NETCONVERT_OPTS]
    r = subprocess.run(cmd, capture_output=True, text=True)
    (net.parent / "netconvert.log").write_text(r.stdout + r.stderr, encoding="utf-8")
    if r.returncode:
        raise RuntimeError(f"netconvert failed, see {net.parent / 'netconvert.log'}")
    return net
