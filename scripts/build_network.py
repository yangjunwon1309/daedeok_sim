"""Build the SUMO network for a region: python scripts/build_network.py configs/region_daedeok.yaml"""
import sys
from pathlib import Path

from sim.config import load_machine, load_region
from sim.engine.runner import ensure_net

if __name__ == "__main__":
    root = load_machine().repo
    region_path = Path(sys.argv[1])
    print(ensure_net(load_region(region_path if region_path.is_absolute() else root / region_path), root))
