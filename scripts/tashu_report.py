"""Data check for real 타슈 files: quality flags, stations in the study bbox, inferred rebalancing.

python scripts/tashu_report.py "data/raw/tashu/*.csv" --region configs/region_daedeok.yaml --out runs/tashu_report
"""
import argparse
import json
from pathlib import Path

from sim.config import load_machine, load_region
from sim.demand.relocation import infer_relocations, relocation_profile
from sim.io.tashu import load_trips, quality_flags, station_master

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pattern")
    ap.add_argument("--region", required=True)
    ap.add_argument("--out", type=Path, default=Path("runs/tashu_report"))
    a = ap.parse_args()
    root = load_machine().repo
    resolve = lambda p: Path(p).expanduser() if Path(p).expanduser().is_absolute() else root / p
    out = resolve(a.out)
    out.mkdir(parents=True, exist_ok=True)
    bb = load_region(resolve(a.region)).bbox
    t = load_trips(str(resolve(a.pattern)))
    q = quality_flags(t)
    st = station_master(t)
    st["in_region"] = [bb.contains(lo, la) for lo, la in zip(st.lon, st.lat)]
    st.to_csv(out / "stations.csv", index=False)
    r = infer_relocations(t)
    r.to_parquet(out / "relocations.parquet")
    relocation_profile(r).to_csv(out / "relocation_profile.csv", index=False)
    summary = {"rows": len(t), "dropped_unparseable": t.attrs.get("dropped_rows", 0),
               "period": [str(t.t_rent.min()), str(t.t_rent.max())], "bikes": int(t.bike_id.nunique()),
               "stations": len(st), "stations_in_region": int(st.in_region.sum()),
               "flag_ops_station": int(q.flag_ops_station.sum()), "flag_too_fast": int(q.flag_too_fast.sum()),
               "flag_zero": int(q.flag_zero.sum()), "relocations": len(r),
               "relocations_likely_maintenance": int(r.likely_maintenance.sum())}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
