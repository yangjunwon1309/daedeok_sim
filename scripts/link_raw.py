"""Create the read-only data/raw symlinks described in DEV_SPEC §3-1."""
from __future__ import annotations

from pathlib import Path

from sim.config import load_machine


def _one(source: Path, pattern: str, label: str) -> Path:
    matches = sorted(source.glob(pattern))
    if len(matches) != 1:
        raise FileNotFoundError(f"Expected one {label} matching {pattern!r} in {source}; found {len(matches)}")
    return matches[0]


def _link(source: Path, target: Path) -> str:
    source = source.resolve(strict=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        if target.resolve() == source:
            return "already linked"
        target.unlink()
    elif target.exists():
        raise FileExistsError(f"Refusing to replace non-symlink raw input: {target}")
    target.symlink_to(source)
    return "linked"


def main() -> int:
    machine = load_machine()
    source = machine.raw_source_dir
    if not source.is_dir():
        raise FileNotFoundError(f"raw_source_dir is not a directory: {source}; run `bash scripts/find_tools.sh`")
    repo = machine.repo
    raw = repo / "data" / "raw"
    pairs = [
        (_one(source, "south-korea-*.osm.pbf", "OSM extract"), raw / "osm"),
        (_one(source, "*NODELINKDATA*.zip", "standard node-link archive"), raw / "nodelink"),
        (_one(source, "VDS 월별통계*.xls", "DW monthly workbook"), raw / "traffic" / "dw"),
        (_one(source, "대전교통공사*타슈*대여이력*.zip", "Tashu history archive"), raw / "tashu"),
    ]
    vds = sorted(source.glob("TR182100020001-대전시 점유율 데이터*.zip"))
    if len(vds) != 20:
        raise FileNotFoundError(f"Expected 20 VDS day archives in {source}; found {len(vds)}")
    pairs.extend((p, raw / "traffic" / "vds") for p in vds)
    for src, folder in pairs:
        dst = folder / src.name
        print(f"{_link(src, dst):14s} {dst} -> {src.resolve()}")
    print(f"Linked {len(pairs)} source files from {source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
