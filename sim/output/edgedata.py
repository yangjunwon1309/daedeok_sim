"""Parse SUMO outputs into tables.

link_state schema (edge × interval, from <edgeData>):
    t_begin, t_end (s of day) | edge_id | speed_mps | density_vpkm | entered | left
    sampled_s (vehicle-seconds on the edge) | traveltime_s | waiting_s
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd


def parse_edgedata(path: Path) -> pd.DataFrame:
    rows = []
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag != "interval":
            continue
        b, e = float(el.get("begin")), float(el.get("end"))
        for ed in el.findall("edge"):
            g = ed.get
            rows.append((b, e, g("id"), float(g("speed", "nan")), float(g("density", "nan")),
                         int(float(g("entered", 0))), int(float(g("left", 0))), float(g("sampledSeconds", 0)),
                         float(g("traveltime", "nan")), float(g("waitingTime", 0))))
        el.clear()
    return pd.DataFrame(rows, columns=["t_begin", "t_end", "edge_id", "speed_mps", "density_vpkm", "entered",
                                       "left", "sampled_s", "traveltime_s", "waiting_s"])


def parse_tripinfo(path: Path) -> pd.DataFrame:
    rows = []
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag == "tripinfo":
            g = el.get
            rows.append((g("id"), g("vType"), float(g("depart")), float(g("arrival")), float(g("duration")),
                         float(g("routeLength")), float(g("timeLoss")), float(g("departDelay"))))
            el.clear()
    return pd.DataFrame(rows, columns=["veh_id", "vtype", "depart_s", "arrival_s", "duration_s", "length_m",
                                       "timeloss_s", "depart_delay_s"])


def fcd_table(rows: list, net, bbox=None) -> pd.DataFrame:
    """Trajectory samples: t_s, veh_id, lon, lat, angle (deg, 0=north), speed (m/s), type, lane."""
    from pyproj import Transformer
    df = pd.DataFrame(rows, columns=["t_s", "veh_id", "x", "y", "angle", "speed", "type", "lane"])
    xo, yo = net.getLocationOffset()
    proj = net._location["projParameter"]
    tf = Transformer.from_crs(proj, 4326, always_xy=True)
    df["lon"], df["lat"] = tf.transform(df.x.to_numpy() - xo, df.y.to_numpy() - yo)
    if bbox is not None:
        df = df[df.lon.between(bbox.west, bbox.east) & df.lat.between(bbox.south, bbox.north)]
    return df.drop(columns=["x", "y"])
