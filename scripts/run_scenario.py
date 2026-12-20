"""Run scenarios: python scripts/run_scenario.py configs/scenarios/x.yaml [--seeds 1 2] [--jobs 2]"""
import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sim.config import load_machine, load_scenario
from sim.engine.runner import run


def _one(args):
    root, path, seed = args
    return run(path, seed, root)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="+")
    ap.add_argument("--seeds", type=int, nargs="*")
    ap.add_argument("--jobs", type=int, default=1, help="parallel SUMO processes (one core each)")
    a = ap.parse_args()
    root = load_machine().repo
    resolve = lambda p: Path(p) if Path(p).is_absolute() else root / p
    scenarios = [resolve(p) for p in a.scenarios]
    tasks = [(root, p, s) for p in scenarios for s in (a.seeds or load_scenario(p).seeds)]
    if a.jobs > 1:
        with ProcessPoolExecutor(a.jobs) as ex:
            res = list(ex.map(_one, tasks))
    else:
        res = [_one(t) for t in tasks]
    for r in res:
        print(json.dumps({k: r[k] for k in ("scenario", "seed", "corridor_speed_kmh", "tashu", "wall_s")},
                         ensure_ascii=False))
