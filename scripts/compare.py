"""Compare scenarios across seeds: summary table (markdown + csv) and corridor-speed figure.

python scripts/compare.py schematic_baseline schematic_closure schematic_closure_shift5 --out runs/report
"""
import argparse
import json
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
import sumolib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from sim.config import load_machine, load_region, load_scenario  # noqa: E402
from sim.output.kpi import corridor_edges  # noqa: E402

COLORS = ["#257de0", "#f47230", "#00b894"]      # validated categorical slots 1-3 (light surface)
INK, INK2, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"
DIR_LABEL = {"N": "연구단지 방면 (북행)", "S": "둔산 방면 (남행)"}


def corridor_series(run_dir: Path, edges: pd.DataFrame) -> pd.DataFrame:
    link = pd.read_parquet(run_dir / "link_state.parquet").merge(edges, on="edge_id")
    link = link[link.speed_mps > 0.1]
    link["tt"] = link.length_m / link.speed_mps
    g = link.groupby(["dir", "t_begin"]).agg(L=("length_m", "sum"), tt=("tt", "sum")).reset_index()
    g["kmh"] = g.L / g.tt * 3.6
    return g


def main(ids, out: Path, root: Path | None = None):
    root = root or load_machine().repo
    out = out if out.is_absolute() else root / out
    out.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.family"] = "Noto Sans CJK JP"
    rows, series = [], {}
    for sid in ids:
        sc = load_scenario(root / "configs" / "scenarios" / f"{sid}.yaml")
        region = load_region(root / sc.region)
        net = sumolib.net.readNet(str(root / region.network.net_file))
        edges = corridor_edges(net, region.corridor_edges_regex, bbox=region.corridor_bbox)
        runs = sorted((root / sc.output.dir / sid).glob("seed*"))
        ss = []
        for r in runs:
            k = json.loads((r / "kpi.json").read_text(encoding="utf-8"))
            s = corridor_series(r, edges)
            s["seed"] = k["seed"]
            ss.append(s)
            peak = s[(s.t_begin >= sc.time.begin_s) & (s.t_begin < sc.time.end_s)]
            # peak-window corridor speed = total length / mean per-minute travel time
            pk = peak.groupby("dir").agg(L=("L", "mean"), tt=("tt", "mean"))
            rows.append({"scenario": sid, "seed": k["seed"],
                         "corr_N_kmh": pk.L["N"] / pk.tt["N"] * 3.6, "corr_S_kmh": pk.L["S"] / pk.tt["S"] * 3.6,
                         "car_timeloss_min": k["car_mean_timeloss_min"], "car_duration_min": k["car_mean_duration_min"],
                         "teleports": int(k["sumo_stats"].get("total", 0)),
                         "tashu_rentals": k["tashu"]["rentals"], "tashu_fail_empty": k["tashu"]["fail_empty"],
                         "tashu_fail_rate": k["tashu"]["fail_rate"], "shift_rentals": k["tashu"]["modal_shift_rentals"],
                         "truck_jobs": k["trucks"]["jobs"], "truck_job_min": k["trucks"]["mean_job_min"]})
        series[sid] = (pd.concat(ss), sc)
    per_seed = pd.DataFrame(rows)
    per_seed.to_csv(out / "kpi_per_seed.csv", index=False)
    agg = per_seed.drop(columns="seed").groupby("scenario", sort=False).agg(["mean", "min", "max"])
    agg.to_csv(out / "kpi_summary.csv")

    # ------------------------------------------------------------------ figure
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True, dpi=150)
    for ax, d in zip(axes, ["N", "S"]):
        ends = []
        for (sid, (s, sc)), c in zip(series.items(), COLORS):
            # smooth travel time (not speed) so the line agrees with the table's peak value
            tt = s[s.dir == d].pivot_table(index="t_begin", columns="seed", values="tt")
            L = s[s.dir == d].pivot_table(index="t_begin", columns="seed", values="L")
            roll = lambda v: v.rolling(10, min_periods=1, center=True).mean()   # 10 min = 5 signal cycles
            x = roll(L) / roll(tt) * 3.6
            x = x[(x.index >= sc.time.begin_s) & (x.index < sc.time.end_s)]
            h = (x.index / 3600).to_numpy()
            ax.fill_between(h, x.min(axis=1), x.max(axis=1), color=c, alpha=0.15, lw=0)
            ax.plot(h, x.mean(1), color=c, lw=2, label=sid)
            v = x.mean(axis=1).iloc[-1]
            ends.append([v, v, h[-1]])                      # [label y, value, x]
        ends.sort()
        for i in range(1, len(ends)):                       # keep end labels >= 2.5 km/h apart
            ends[i][0] = max(ends[i][0], ends[i - 1][0] + 2.5)
        for y, v, hx in ends:
            ax.annotate(f"{v:.0f}", (hx, y), xytext=(4, 0), textcoords="offset points", va="center",
                        fontsize=8, color=INK2)
        ax.set_title(DIR_LABEL[d], fontsize=11, color=INK, loc="left")
        ax.set_xlabel("시각", color=INK2, fontsize=9)
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.set_xlim(17, 19.15)
        ax.set_xticks([17, 17.5, 18, 18.5, 19], ["17:00", "17:30", "18:00", "18:30", "19:00"])
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            ax.spines[sp].set_color(GRID)
        ax.tick_params(colors=INK2, labelsize=8)
    axes[0].set_ylabel("회랑 평균 속도 (km/h, 10분 이동평균)", color=INK2, fontsize=9)
    axes[0].set_ylim(0, None)
    names = {"schematic_baseline": "통제 전", "schematic_closure": "통제 후",
             "schematic_closure_shift5": "통제 후 + 전환 5%"}
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, [names.get(l, l) for l in labels], loc="upper right", ncol=3, frameon=False, fontsize=9)
    fig.suptitle("스키매틱 망: 대덕대교네거리~과학공원네거리 회랑 속도 (시드 범위 음영)", x=0.01, ha="left",
                 fontsize=12, color=INK)
    fig.text(0.01, 0.01, "합성 수요·근사 도로망 기반 파이프라인 시험 결과이며 실제 대덕대교 예측이 아님", fontsize=8, color=INK2)
    fig.tight_layout(rect=(0, 0.04, 1, 0.93))
    fig.savefig(out / "corridor_speed.png")
    print(agg.round(2).to_string())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--out", type=Path, default=Path("runs/report"))
    a = ap.parse_args()
    main(a.ids, a.out)
