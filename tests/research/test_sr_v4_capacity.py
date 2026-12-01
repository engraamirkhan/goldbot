"""sr-v4 Erratum 1 (2026-12-01): the trainer refuses a fit whose c exceeds the floored Riley count on its realised
smallest-fold training design (after the tier drop), before any artifact is written. The frozen sr-v4 v0 (disclosed
over capacity, never refit) is the one spec the refusal does not apply to (`sr_v4.CAPACITY_DISCLOSED`)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.research import sr_v4 as V4
from tests.research.test_sr_v4 import CFG, synth

ROOT = Path(__file__).parents[2]
ARM = "S1A"                                         # frozen c 3
ORDER = ["side", "tsmom_score", "dist_vwap48_atr"]  # c = 3 columns


def _tiers(bad_years: tuple[int, ...]) -> dict[str, str]:
    """Every month of 2009-2018 graded A, the months of `bad_years` F (dropped with their lookback)."""
    return {f"{y}-{m:02d}": ("F" if y in bad_years else "A") for y in range(2009, 2019) for m in range(1, 13)}


@pytest.fixture(scope="module")
def rows() -> pd.DataFrame:
    return synth(ARM, start="2010-01-04", end="2017-12-15", per_day=2)


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_cap_sr_v4_train", ROOT / "scripts" / "research" / "sr_v4_train.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_realised_capacity_is_the_cards_rule_on_the_smallest_fold(rows):
    cap = V4.realised_capacity(rows, ARM, CFG)
    fold = rows[V4.train_mask(rows, V4.FIRST_OOF_YEAR, CFG.embargo_days[ARM])]
    n = V4.n_eff(fold, V4.uniqueness(fold), rho=CFG.rho_u_day[V4.NATIVE_TF[ARM]])
    assert cap["fold_n_eff"] == pytest.approx(n) and cap["fold_rows"] == len(fold)
    assert cap["allowed"] == max(0, int((1 - 430 / n) * (n + 540) // 430)) >= 3      # the untiered fold carries c 3


def test_fit_refuses_c_above_riley_on_the_realised_fold(rows, monkeypatch, tmp_path):
    monkeypatch.setattr(V4, "SPEC_VERSION", "sr-v9-test")                # a future card: nothing disclosed
    V4.check_capacity(rows, ARM, ORDER, CFG)                            # untiered: c 3 fits
    kept, counts = V4.drop_tiered(rows, _tiers((2010, 2011, 2012)))     # the tier drop empties most of the fold
    assert counts["dropped"] > 0
    cap = V4.realised_capacity(kept, ARM, CFG)
    assert cap["allowed"] < len(ORDER)
    with pytest.raises(V4.CapacityExceeded, match="exceeds"):
        V4.check_capacity(kept, ARM, ORDER, CFG)
    with pytest.raises(V4.CapacityExceeded):                             # fit_arm refuses before any statistic
        V4.fit_arm(kept, ARM, ORDER, CFG, k_row={"trial": 1}, live_cost_r=0.08, dc=None,  # type: ignore[arg-type]
                   shift=None, boot=50)

    # the CLI's fit: every arm's capacity is checked before the live costs, the bars or the output are touched
    S = _script()
    out = tmp_path / "fit"
    monkeypatch.setattr(S, "_registry", lambda path: [])
    monkeypatch.setattr(S.V4, "require_k_booked", lambda ref, reg, arms: {a: {"trial": 1} for a in arms})
    inp = SimpleNamespace(meta={}, report={}, dc=None, parity_path=tmp_path / "parity.json", tiers={}, rows=kept)
    monkeypatch.setattr(S, "Inputs", lambda a: inp)
    monkeypatch.setattr(S, "arm_rows", lambda i, arm, bars: (kept, {"order": ORDER}, counts, 0))

    def no_bars(path: str) -> Any:
        raise AssertionError("bars read before the capacity check")
    monkeypatch.setattr(S, "_learn_bars", no_bars)
    a = SimpleNamespace(arms=ARM, k_booked="ref", registry=str(tmp_path / "reg"), live_costs=str(tmp_path / "lc.json"),
                        live_costs_sha="0" * 64, bars="x", out=str(out), shift_sample=10)
    with pytest.raises(V4.CapacityExceeded):
        S.fit(a)
    assert not out.exists()                                             # no artifact written


def test_the_frozen_sr_v4_v0_is_disclosed_not_refused(rows):
    """Erratum 1: sr-v4's served v0 stays frozen over capacity. A re-run of its trainer is not broken by the check:
    the over-capacity is returned (and logged), never raised, for the disclosed spec only."""
    assert V4.SPEC_VERSION == "sr-v4" and "sr-v4" in V4.CAPACITY_DISCLOSED
    kept, _ = V4.drop_tiered(rows, _tiers((2010, 2011, 2012)))
    got = V4.check_capacity(kept, ARM, ORDER, CFG)
    assert got["over"] is True and got["disclosed"] is True and got["allowed"] < 3


def test_capacity_disclosed_passes_only_the_served_c_of_each_arm(rows):
    """Erratum 1 discloses the served (arm, c) tuples, not the spec: the frozen v0 of each arm passes at its own c,
    any other c of the same arm (a refit with more or fewer columns) is refused like any undisclosed fit."""
    assert V4.CAPACITY_DISCLOSED == {"sr-v4": {"Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5,
                                               "S1A": 3, "RBR15": 2}}
    kept, _ = V4.drop_tiered(rows, _tiers((2010, 2011, 2012)))
    assert V4.realised_capacity(kept, ARM, CFG)["allowed"] < 2
    assert V4.check_capacity(kept, ARM, ORDER, CFG)["disclosed"] is True             # S1A served at c 3
    with pytest.raises(V4.CapacityExceeded):                                         # S1A at c 2: not the served fit
        V4.check_capacity(kept, ARM, ORDER[:2], CFG)
    with pytest.raises(V4.CapacityExceeded):                                         # S1A at c 4
        V4.check_capacity(kept, ARM, [*ORDER, "dist_vwap48_atr"], CFG)
