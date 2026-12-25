"""box-learn-v2 round 2 diagnostics (scripts/research/box_learn_diagnostics.py): made-up rows only."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.research import box_learn_labels as BL
from goldbot.research import box_learn_model as BM

ROOT = Path(__file__).resolve().parents[1]
SPEC = BL.LabelSpec()
ATR, MID = 4.0, 1000.0


@pytest.fixture(scope="module")
def D() -> ModuleType:
    s = importlib.util.spec_from_file_location("box_learn_diagnostics",
                                               ROOT / "scripts" / "research" / "box_learn_diagnostics.py")
    assert s and s.loader
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)
    return mod


def made(n: int = 40) -> tuple[pd.DataFrame, np.ndarray, pd.DataFrame, pd.DataFrame]:
    ids = np.array([f"e{i}" for i in range(n)])
    day = pd.date_range("2012-01-02", periods=n, freq="7D")
    fr = pd.DataFrame({"idx": np.arange(n), "tf": "15m", "tpl": 0, "kept": True, "best": np.linspace(0.1, 1.0, n),
                       "side": np.where(np.arange(n) % 2, 1, -1), "year": 2012, "week": day.strftime("%G%V"),
                       "day": day.strftime("%Y%m%d")})
    fr.loc[0, "kept"] = False
    e, s, x = BM.TEMPLATES[0]
    stop = np.arange(n) % 2 == 0
    swap, rt = np.where(stop, 0.0, 0.3), 0.1
    over = np.where(stop, SPEC.overshoot_bp * 1e-4 * MID, 0.0)
    gross = np.linspace(-3, 3, n)
    cost = rt + over + swap
    lab = pd.DataFrame({"event_id": ids, "entry": e, "stop": s, "exit": x, "status": BL.OK, "stop_dist": 2.0,
                        "exit_reason": np.where(stop, "stop", "time"), "nights": (~stop).astype(int),
                        "gross_usd": gross, "cost_usd": cost, "swap_usd": swap, "net_usd": gross - cost,
                        "net_atr": (gross - cost) / ATR})
    lab.loc[1, "status"] = BL.NO_RETEST
    lab.loc[1, ["gross_usd", "cost_usd", "swap_usd", "net_usd", "net_atr"]] = 0.0
    return fr, ids, lab, pd.DataFrame({"event_id": ids, "entry": e, "entry_mid": MID})


def test_cost_parts_add_up_and_an_unfilled_decision_is_zero(D: ModuleType) -> None:
    k = D.trades(*made(), SPEC)
    assert len(k) == 39 and int(k["filled"].sum()) == 38                # e0 skipped, e1 unfilled
    f = k[k["filled"]]
    np.testing.assert_allclose(f["round_trip"], 0.1 / ATR)
    np.testing.assert_allclose(f.loc[f["exit_reason"] == "stop", "overshoot"], SPEC.overshoot_bp * 1e-4 * MID / ATR)
    np.testing.assert_allclose(f.loc[f["exit_reason"] == "time", "overshoot"], 0.0)
    np.testing.assert_allclose(f["gross"] - f["round_trip"] - f["overshoot"] - f["swap"], f["net"])
    assert k.loc[~k["filled"], "net"].tolist() == [0.0]


def test_a_missing_label_or_a_broken_net_is_refused(D: ModuleType) -> None:
    fr, ids, lab, ent = made()
    with pytest.raises(SystemExit, match="no scored label"):
        D.trades(fr, ids, lab.iloc[:-1], ent, SPEC)
    with pytest.raises(SystemExit, match="no scored label"):
        D.trades(fr, ids, lab.assign(status=lab["status"].where(lab.index != 5, BL.TRUNCATED)), ent, SPEC)
    lab["gross_usd"] += 0.5
    with pytest.raises(SystemExit, match="is not the net"):
        D.trades(fr, ids, lab, ent, SPEC)


@pytest.mark.parametrize("status", [BL.NO_BAR, BL.STOP_NOT_BEYOND, BL.NA_STOP])
def test_a_decision_that_never_became_a_trade_counts_zero(D: ModuleType, status: str) -> None:
    fr, ids, lab, ent = made()
    lab.loc[5, "status"] = status
    lab.loc[5, ["gross_usd", "cost_usd", "swap_usd", "net_usd", "net_atr"]] = np.nan
    k = D.trades(fr, ids, lab, ent, SPEC)
    assert len(k) == 39 and int(k["filled"].sum()) == 37 and k.loc[k["event_id"] == "e5", "net"].tolist() == [0.0]


def test_the_recorded_verdict_must_be_reproduced(D: ModuleType) -> None:
    k = D.trades(*made(), SPEC)
    f = k[k["filled"]]
    cell = {"filled_kept_n": 38, "kept_atr": f["net"].mean(), "net_usd_per_trade": f["net_usd"].mean(),
            "cost_r": (f["cost_usd"] / 2.0).mean()}
    D.check(k, cell, "x")
    with pytest.raises(SystemExit, match="kept_atr"):
        D.check(k, {**cell, "kept_atr": cell["kept_atr"] + 1e-6}, "x")


def test_report_orders_deciles_and_covers_each_trade_once(D: ModuleType) -> None:
    r = D.report(D.trades(*made(), SPEC), BM.FROZEN)
    assert sum(d["n"] for d in r["deciles"]) == 39 and len(r["deciles"]) == 10
    assert r["deciles"][-1]["predicted"] > r["deciles"][0]["predicted"] and r["upper_minus_lower"] > 0
    assert sum(x["share"] for x in r["exit"].values()) == pytest.approx(1.0)
    assert r["past_rollover"] == pytest.approx(19 / 38)                  # e1, a time exit, was not filled
    assert sum(x["n"] for x in r["side"].values()) == sum(x["n"] for x in r["year"].values()) == 38


def test_gate_failed_cells_are_never_scored(D: ModuleType) -> None:
    v = {"cells": {"C0/nn": {"15m": {"kept_atr": None}, "1h": {"kept_atr": -0.1}}, "C1/lightgbm": {"1d": {"kept_atr": 0.0}}}}
    assert D.scored_cells(v) == [("C0/nn", "1h"), ("C1/lightgbm", "1d")]


def test_only_the_scored_cells_events_reach_the_label_query(D: ModuleType) -> None:
    nn = pd.DataFrame({"idx": [0, 1, 2], "tf": ["15m", "1h", "1h"], "kept": [True, True, False]})
    lgb = pd.DataFrame({"idx": [3], "tf": ["4h"], "kept": [True]})
    ids = np.array(["nn15", "nn1h", "skipped", "lgb4h"])
    assert D.kept_ids({"C0/nn": nn, "C1/lightgbm": lgb}, [("C0/nn", "1h"), ("C1/lightgbm", "4h")], ids) == ["lgb4h", "nn1h"]


def test_the_ranking_split_does_not_compare_years(D: ModuleType) -> None:
    k = D.trades(*made(), SPEC)
    late = (np.arange(len(k)) >= 20)                                 # a fold with higher predictions and better trades
    k["year"], k["net"] = np.where(late, 2013, 2012), np.where(late, 1.0, -1.0)
    assert D.report(k, BM.FROZEN)["upper_minus_lower"] == pytest.approx(0.0, abs=0.06)


def cell(diff: float, gross: float, swap: float = 0.1, roll: float = 0.5, stop: float = 0.5) -> dict[str, Any]:
    return {"upper_minus_lower": diff, "cost": {"gross": {"mean": gross}, "swap": {"mean": swap}}, "past_rollover": roll,
            "exit": {"stop": {"share": stop}}}


def test_the_fixed_readings(D: ModuleType) -> None:
    def read(**k: Any) -> dict[str, bool]:
        base = {tf: cell(-0.1, -0.1) for tf in ("15m", "1h", "4h")}
        return dict(D.readings({f"C1/lightgbm/{tf}": x for tf, x in {**base, **k}.items()}))
    assert read() == {"stop_ranking": True, "stop_gross": True, "drop_c3": False, "c2_weakened": False}
    assert not read(**{"4h": cell(0.1, -0.1)})["stop_ranking"] and not read(**{"4h": cell(-0.1, 0.1)})["stop_gross"]
    assert read(**{"15m": cell(0.1, 0.1, swap=0.03)})["drop_c3"] and read(**{"15m": cell(0.1, 0.1, roll=0.09)})["drop_c3"]
    assert read(**{"15m": cell(0.1, 0.1, stop=0.29)})["c2_weakened"]
