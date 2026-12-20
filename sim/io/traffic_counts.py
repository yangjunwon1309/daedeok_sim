"""Road traffic observations (교통데이터DW / 대전교통정보 API exports).

Normalized schema (one row per link × interval):
    link_id str      표준링크 ID (or a SUMO edge id when `id_space='sumo'`)
    t_begin datetime interval start (local time)
    t_end   datetime interval end
    volume  float    vehicles in the interval (all lanes, one direction)
    speed_kmh float  space-mean speed, optional

`to_routesampler_xml` aggregates to SUMO edges through the edge↔link mapping and writes the
edgeData-style count file that tools/routeSampler.py expects (`entered` attribute).
Times are written in seconds of day so they line up with the simulation clock.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ALIASES = {
    "link_id": ["link_id", "LINK_ID", "링크ID", "표준링크ID"],
    "t_begin": ["t_begin", "시작시간", "begin"],
    "t_end": ["t_end", "종료시간", "end"],
    "volume": ["volume", "교통량", "통행량"],
    "speed_kmh": ["speed_kmh", "속도", "평균속도"],
}


def load_counts(path: str | Path) -> pd.DataFrame:
    raw = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    cols = {}
    for norm, opts in ALIASES.items():
        hit = next((c for c in opts if c in raw.columns), None)
        if hit is None and norm != "speed_kmh":
            raise ValueError(f"{path}: no column for {norm} (tried {opts})")
        if hit:
            cols[hit] = norm
    df = raw[list(cols)].rename(columns=cols)
    df["t_begin"] = pd.to_datetime(df["t_begin"], format="mixed")
    df["t_end"] = pd.to_datetime(df["t_end"], format="mixed")
    for c in ("volume", "speed_kmh"):
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def to_edge_counts(counts: pd.DataFrame, mapping: pd.DataFrame | None) -> pd.DataFrame:
    """Link counts -> SUMO edge counts. With 1:N mappings the best-scoring link per edge is used."""
    if mapping is None:
        out = counts.rename(columns={"link_id": "edge_id"})
    else:
        best = mapping.sort_values("score", ascending=False).drop_duplicates("edge_id")
        out = counts.merge(best[["edge_id", "link_id"]], on="link_id")
    return out


def to_routesampler_xml(edge_counts: pd.DataFrame, day: str, path: Path) -> Path:
    base = pd.Timestamp(day)
    rows = ["<data>"]
    for (b, e), grp in edge_counts.groupby(["t_begin", "t_end"]):
        rows.append(f'  <interval id="obs" begin="{int((b - base).total_seconds())}" '
                    f'end="{int((e - base).total_seconds())}">')
        for r in grp.itertuples():
            rows.append(f'    <edge id="{r.edge_id}" entered="{r.volume:.0f}"/>')
        rows.append("  </interval>")
    rows.append("</data>")
    path.write_text("\n".join(rows), encoding="utf-8")
    return path
