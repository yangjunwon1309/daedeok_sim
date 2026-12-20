"""Observed link counts -> SUMO routes with routeSampler.

python scripts/prepare_counts_demand.py --region configs/region_daedeok.yaml --counts data/raw/traffic/counts.csv \
    --mapping data/processed/link_mapping.csv --day 2026-10-14 --begin 16:30 --end 19:00 --out data/processed/demand
The output fitted.rou.xml is what car_demand.mode=trips points at.
"""
import argparse
from pathlib import Path

import pandas as pd

from sim.config import TimeWindow, load_machine, load_region
from sim.demand.car_demand import from_counts
from sim.engine.runner import ensure_net
from sim.io.traffic_counts import load_counts, to_edge_counts, to_routesampler_xml

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True)
    ap.add_argument("--counts", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--day", required=True)
    ap.add_argument("--begin", default="16:30")
    ap.add_argument("--end", default="19:00")
    ap.add_argument("--out", type=Path, default=Path("data/processed/demand"))
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    root = load_machine().repo
    resolve = lambda p: Path(p) if Path(p).is_absolute() else root / p
    net = ensure_net(load_region(resolve(a.region)), root)
    c = load_counts(resolve(a.counts))
    c = c[c.t_begin.dt.date.astype(str) == a.day]
    m = pd.read_csv(resolve(a.mapping)) if a.mapping else None
    out = resolve(a.out)
    out.mkdir(parents=True, exist_ok=True)
    xml = to_routesampler_xml(to_edge_counts(c, m), a.day, out / "counts.edgedata.xml")
    print(from_counts(net, xml, out, TimeWindow._sec(a.begin), TimeWindow._sec(a.end), a.seed))
