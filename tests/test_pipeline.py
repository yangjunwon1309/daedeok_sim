from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import sumolib

from sim.config import TashuModelCfg, load_scenario
from sim.demand import relocation, tashu_model
from sim.io.tashu import load_trips, quality_flags, station_master
from sim.network import build_schematic, closures

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "tashu_sample.tsv"


def test_loader_detects_swapped_xy():
    t = load_trips(FIX)
    assert len(t) == 9
    assert t.o_lat.between(36, 37).all() and t.o_lon.between(127, 128).all()   # X좌표 was latitude
    assert t.t_rent.iloc[0] == pd.Timestamp("2026-01-01 05:00")


def test_quality_flags_catch_ops_move():
    q = quality_flags(load_trips(FIX))
    row = q[q.bike_id == "DJ3-6185"].iloc[0]            # 타슈관제센터 -> 용산동, 7 km in 12 min
    assert row.flag_ops_station and row.flag_too_fast
    assert q.flag_any.sum() == 1


def test_local_linear_recovers_profile():
    centers = np.arange(96) * 15 + 7.5
    truth = 1 + np.sin(2 * np.pi * centers / 1440)
    rng = np.random.default_rng(0)
    y = truth + rng.normal(0, 0.1, 96)
    est = tashu_model.local_linear_circular(y, centers, centers, h=45)
    assert np.abs(est - truth).max() < 0.15


@pytest.fixture(scope="module")
def synth():
    p = ROOT / "data" / "raw" / "tashu_synthetic" / "tashu_2026_09_10.csv"
    if not p.exists():
        pytest.skip("run scripts/make_synthetic_tashu.py first")
    return load_trips(p)


def test_model_rates_and_destinations(synth):
    st = station_master(synth)
    m = tashu_model.fit(synth, st, TashuModelCfg(train_months=[9, 10]))
    assert (m.rate >= 0).all()
    np.testing.assert_allclose(m.dest_prob.sum(2), 1.0, atol=1e-9)
    # daily expected rentals ~ observed weekday mean (shrinkage keeps totals)
    wd = synth[synth.t_rent.dt.dayofweek < 5]
    obs = len(wd) / wd.t_rent.dt.date.nunique()
    exp = m.rate.sum() * 5.0                            # 5-min grid, per-minute rates
    assert abs(exp - obs) / obs < 0.1


def test_relocations_and_stock(synth):
    r = relocation.infer_relocations(synth)
    assert len(r) > 0                                   # nightly truck moves in the generator
    assert (r.t_mid.dt.hour.between(0, 6)).mean() > 0.5
    s = relocation.reconstruct_stock(synth, pd.Timestamp("2026-10-15 16:30"))
    assert 0 < s.sum() <= 150                           # 150 bikes in the generator


def test_closure_plan_on_schematic(tmp_path):
    net_file = build_schematic.build(tmp_path / "s.net.xml")
    net = sumolib.net.readNet(str(net_file))
    sc = load_scenario(ROOT / "configs" / "scenarios" / "schematic_closure.yaml")
    plan, active = closures.active_plan(net, sc)
    by_edge = {}
    for lc in plan:
        by_edge.setdefault(lc.edge_id, []).append(lc.lane_index)
    car = lambda e: sorted(l.getIndex() for l in net.getEdge(e).getLanes() if l.allows("passenger"))
    assert sorted(by_edge["S_C__N_C"]) == car("S_C__N_C")[3:]    # 연구단지 방면 5 -> 3, inner lanes closed
    assert sorted(by_edge["N_C__S_C"]) == car("N_C__S_C")[2:]    # 둔산 방면 5 -> 2
    assert len(by_edge["S_C__N_C"]) == 2 and len(by_edge["N_C__S_C"]) == 3
    base = load_scenario(ROOT / "configs" / "scenarios" / "schematic_baseline.yaml")
    assert closures.active_plan(net, base)[0] == []     # 2026-10-14 is before the closure
