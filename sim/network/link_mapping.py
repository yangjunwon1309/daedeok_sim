"""SUMO edge ↔ 표준노드링크 LINK_ID mapping (geometric matching).

Score for a (SUMO edge e, standard link l) pair within `buffer_m`:
    overlap = length of e inside buffer(l) / length(e)
    angle   = |heading(e) - heading(l)|  (direction must agree, < max_angle_deg)
    score   = overlap * cos(angle)
Each edge keeps every link with score >= min_score (1:N). Rows with score < review_score are
flagged for manual review (typically around junctions).

Standard links are read from any table with columns LINK_ID, F_NODE, T_NODE, LANES, MAX_SPD and
a WGS84 LineString given as `wkt` (convert the MOCT_LINK.shp once with ogr2ogr / QGIS).
"""
from __future__ import annotations

import math

import pandas as pd
import sumolib
from pyproj import Transformer
from shapely import wkt as shp_wkt
from shapely.geometry import LineString
from shapely.strtree import STRtree

from ..geo import bearing_xy


def _heading(ls: LineString) -> float:
    (x0, y0), (x1, y1) = ls.coords[0], ls.coords[-1]
    return bearing_xy(x0, y0, x1, y1)


def match(net: sumolib.net.Net, links: pd.DataFrame, utm_epsg: int = 32652, buffer_m: float = 20.0,
          max_angle_deg: float = 30.0, min_score: float = 0.3, review_score: float = 0.6) -> pd.DataFrame:
    to_utm = Transformer.from_crs(4326, utm_epsg, always_xy=True)
    xoff, yoff = net.getLocationOffset()           # SUMO coords = UTM + offset
    geoms = []
    for w in links["wkt"]:
        g = shp_wkt.loads(w)
        geoms.append(LineString([(x + xoff, y + yoff) for x, y in (to_utm.transform(*c) for c in g.coords)]))
    tree = STRtree(geoms)
    rows = []
    for e in net.getEdges(withInternal=False):
        el = LineString(e.getShape())
        if el.length < 1:
            continue
        he = _heading(el)
        for k in tree.query(el.buffer(buffer_m)):
            lg = geoms[k]
            dang = abs((he - _heading(lg) + 180) % 360 - 180)
            if dang > max_angle_deg:
                continue
            overlap = el.intersection(lg.buffer(buffer_m)).length / el.length
            score = overlap * math.cos(math.radians(dang))
            if score >= min_score:
                rows.append({"edge_id": e.getID(), "link_id": links["LINK_ID"].iat[k], "score": round(score, 3),
                             "edge_lanes": e.getLaneNumber(), "link_lanes": links.get("LANES", pd.Series()).iat[k]
                             if "LANES" in links else None, "review": score < review_score})
    return pd.DataFrame(rows)
