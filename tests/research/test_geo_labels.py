"""geo-v1 labels (architecture plan 2026-12-11 §2, §6): net R of every candidate under the eight exit templates, and
MFE/MAE in R, replayed on bars with rl_exits. Synthetic bars only: no history file is read here."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from goldbot.labels.excursion import Excursion, bar_prices, exit_bar_extremes
from goldbot.research import geo_labels as GL
from goldbot.research import rl_exits as X
from goldbot.research.history_rows import WindowBreach
from goldbot.research.rl_sim import SimCosts
from goldbot.research.windows import HoldoutSealed

W2 = SimCosts.w2()
HOLD_S = 24 * 3600


def _bars(start: str, path: list[tuple[float, float, float, float]], entry: float = 1500.0,
          risk: float = 2.0) -> pd.DataFrame:
    """1h bars from `start` whose OHLC is `path` in R of `risk` from `entry` (zero spread: bid = ask = mid)."""
    ts = pd.date_range(start, periods=len(path), freq="1h", tz="UTC")
    px = np.array(path, dtype=float) * risk + entry
    out = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(hours=1)})
    for i, k in enumerate(("open", "high", "low", "close")):
        out[f"bid_{k}"] = px[:, i]
        out[f"ask_{k}"] = px[:, i]
    return out


def _walk(n: int, seed: int = 0) -> list[tuple[float, float, float, float]]:
    c = np.cumsum(np.random.default_rng(seed).normal(0, 0.25, n))
    o = np.r_[0.0, c[:-1]]
    return [(float(a), float(max(a, b) + 0.1), float(min(a, b) - 0.1), float(b)) for a, b in zip(o, c, strict=True)]


def _entries(bars: pd.DataFrame, *, side: int = 1, entry: float = 1500.0, risk: float = 2.0, target_r: float = 2.0,
             atr: float = 1.0) -> pd.DataFrame:
    dec = pd.Timestamp(bars["ts_utc"].iloc[0])
    end = dec + pd.Timedelta(seconds=60) + pd.Timedelta(seconds=HOLD_S)
    return pd.DataFrame({"candidate_id": ["c0"], "side": [side], "decision_utc": [dec], "max_hold_s": [HOLD_S],
                         "horizon_end_utc": [end], "label_exit_utc": [end], "entry_price": [entry],
                         "stop_dist": [risk], "target_dist": [target_r * risk], "atr14_pct": [atr / entry],
                         "usable": [True]})


def test_template_g0_equals_the_arms_own_bracket_replay():
    """G0 is the arm's own bracket (stop d0, target target_dist, the arm's hold): its net R is rl_exits' fixed exit at
    that stop and target, a separate replay path (`_bar` / `rollout`)."""
    for seed in range(6):
        bars = _bars("2014-03-04 01:00", _walk(30, seed))
        for side in (1, -1):
            ent = _entries(bars, side=side, target_r=1.5)
            got = GL.template_labels(ent, bars, costs=W2)
            ep = X.episodes_from_bars(ent.rename(columns={"entry_price": "entry", "stop_dist": "risk_usd"}), bars,
                                      costs=W2)[0]
            want = X.fixed_exit(ep, X.RlSpec(stop_r=1.0, target_r=1.5), costs=W2)
            assert got["net_G0"].iloc[0] == pytest.approx(want, abs=1e-12)


def test_the_g_templates_are_the_frozen_atr_grid_and_the_hold_is_the_arms_own():
    assert [t.name for t in GL.TEMPLATES] == [f"G{i}" for i in range(8)]
    grid = {(t.stop_atr, t.target_r, t.exit) for t in GL.TEMPLATES[1:]}
    full = {(s, r, e) for s in (1.0, 1.5) for r in (1.5, 2.5) for e in ("be", "trail")}
    assert grid == full - {(1.5, 2.5, "trail")}
    ent = _entries(_bars("2014-03-04 01:00", _walk(30)), atr=1.0)             # ATR 1 = 0.5 d0
    np.testing.assert_allclose(GL.stop_d0(ent)[0], [1.0, 0.5, 0.5, 0.5, 0.5, 0.75, 0.75, 0.75])


def test_a_bar_touching_stop_and_target_is_a_stop():
    """A bar whose range reaches both the stop and the target is a stop (dense_labels' first passage convention)."""
    bars = _bars("2014-03-04 01:00", [(0.0, 0.5, -0.2, 0.2), (0.2, 2.5, -1.2, 0.0)] + [(0.0, 0.1, -0.1, 0.0)] * 30)
    got = GL.template_labels(_entries(bars, target_r=2.0), bars, costs=W2)
    ep = X.episodes_from_bars(_entries(bars).rename(columns={"entry_price": "entry", "stop_dist": "risk_usd"}),
                              bars, costs=W2)[0]
    stop_cost = float(W2.exit_cost_r(np.array([ep.k]), np.array([True]))[0])
    assert got["net_G0"].iloc[0] == pytest.approx(-1.0 - stop_cost - float(ep.swap_r[:2].sum()), abs=1e-12)
    assert got["g0_exit"].iloc[0] == "stop"


@pytest.mark.parametrize(("start", "error"), [("2009-12-30 01:00", WindowBreach), ("2018-01-02 01:00", WindowBreach),
                                             ("2025-10-06 01:00", HoldoutSealed)])
def test_rows_outside_learn_raise(start: str, error: type[Exception]):
    """Learn 2010-17 only; a holdout row is refused as the holdout first."""
    bars = _bars(start, _walk(30))
    with pytest.raises(error):
        GL.template_labels(_entries(bars), bars, costs=W2)


def test_rows_without_the_seal_columns_raise():
    bars = _bars("2014-03-04 01:00", _walk(30))
    with pytest.raises(WindowBreach):
        GL.template_labels(_entries(bars).drop(columns=["label_exit_utc"]), bars, costs=W2)


def _excursion_reference(bars: pd.DataFrame, side: int, entry: float, risk: float, exit_bar: int, exit_price: float,
                         barrier: str) -> dict[str, float]:
    ts = pd.DatetimeIndex(bars["ts_utc"])
    ex = Excursion.start(entry, ts[0])
    for j in range(exit_bar + 1):
        fav, adv = bar_prices(side, bars.iloc[j])
        if j == exit_bar:
            fav, adv = exit_bar_extremes(side, fav, adv, exit_price, barrier)
        ex.fold(side, adv, ts[j], fav, ts[j])
    s = ex.summary(side, entry, entry - side * risk)
    return {"mfe_r": float(s["mfe_r"]), "mae_r": float(s["mae_r"])}


@pytest.mark.parametrize(("path", "side", "exit_bar", "exit_r", "barrier"), [
    ([(0.0, 0.8, -0.3, 0.6), (0.6, 0.7, -0.6, -0.4), (-0.4, 0.2, -1.4, -1.1)] + [(0.0, 0.1, -0.1, 0.0)] * 30,
     1, 2, -1.0, "stop"),
    ([(0.0, 0.4, -0.7, 0.1), (0.1, 2.3, 0.0, 1.9)] + [(0.0, 0.1, -0.1, 0.0)] * 30, 1, 1, 2.0, "target"),
    ([(0.0, 0.6, -0.5, 0.3)] * 24, 1, 23, 0.3, "time"),
    ([(0.0, 0.3, -0.9, -0.6), (-0.6, 0.0, -2.4, -2.2)] + [(0.0, 0.1, -0.1, 0.0)] * 30, -1, 1, -2.0, "target"),
])
def test_mfe_mae_match_labels_excursion(path: list[tuple[float, float, float, float]], side: int, exit_bar: int,
                                        exit_r: float, barrier: str):
    """MFE/MAE in R are labels.excursion's convention over the G0 trade (stop first on the exit bar; a stop exit counts
    the adverse side to the stop and none of the bar's favourable side; a target exit the favourable side to the
    target). For the short the path is in price R, so its oriented target (+2 R) is the price at -2 R."""
    entry, risk = 1500.0, 2.0
    bars = _bars("2014-03-04 01:00", path, entry, risk)
    got = GL.template_labels(_entries(bars, side=side, target_r=2.0), bars, costs=W2)
    want = _excursion_reference(bars, side, entry, risk, exit_bar, entry + exit_r * risk, barrier)
    assert got["g0_exit"].iloc[0] == barrier
    assert got["mfe_r"].iloc[0] == pytest.approx(want["mfe_r"], abs=1e-12)
    assert got["mae_r"].iloc[0] == pytest.approx(want["mae_r"], abs=1e-12)


def test_a_row_without_a_bar_in_its_hold_is_kept_unlabelled_and_aligned():
    bars = _bars("2014-03-04 01:00", _walk(30))
    ent = pd.concat([_entries(bars), _entries(bars).assign(candidate_id="late",
                                                           decision_utc=pd.Timestamp("2014-03-20", tz="UTC"),
                                                           horizon_end_utc=pd.Timestamp("2014-03-21 00:01", tz="UTC"),
                                                           label_exit_utc=pd.Timestamp("2014-03-21 00:01", tz="UTC"))],
                    ignore_index=True)
    got = GL.template_labels(ent, bars, costs=W2)
    assert list(got["replayed"]) == [True, False]
    assert np.isfinite(got.loc[0, GL.NET_COLS]).all() and got.loc[1, GL.NET_COLS].isna().all()


def test_the_labels_module_imports_nothing_on_the_order_path():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(GL.__file__)).read_text())
    names = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any(m.startswith(("goldbot.engine", "goldbot.execution", "goldbot.risk", "goldbot.ops",
                                 "goldbot.api", "goldbot.telegram")) for m in names)


def test_the_trail_is_the_templates_own_stop_multiple():
    """Quant LOW 7: an ATR-trail template trails at its own stop multiple (G2 at 1.0 ATR, G6 at 1.5 ATR)."""
    by = {t.name: t for t in GL.TEMPLATES}
    g2, g6 = GL.dense_template(by["G2"], 0.5, 2.0), GL.dense_template(by["G6"], 0.5, 2.0)
    assert g2 is not None and g6 is not None
    assert g2.trail_k == pytest.approx(0.5) and g6.trail_k == pytest.approx(0.75)
    assert g6.stop_k == pytest.approx(0.75) and g6.be_at_r is None
