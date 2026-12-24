"""box-learn-v2 synthetic rows (docs/research/prereg-2026-12-24-box-learn-v2.md section 6; quant ruling 2026-12-24
section 6, generator (a)). Research only, history only.

A synthetic row is a real box break seen on bars that start a few hours later: 4h bars moved by 1, 2 or 3 hours, 1d bars
by 4, 8, 12, 16 or 20. The minutes, prices, paths and costs are the real ones and the candidate, label and feature code
is the real rows' own; only T's own bar clock moves, the higher rungs keep their real bars. No path is resampled and no
price is perturbed. 15m and 1h get none.

The rows are highly correlated with the real ones: they add robustness, never evidence. They carry `synthetic` = True and
enter a fit's loss only (`box_learn_model.cell_weights`); selection, scalers, C_best, early stopping, scoring, controls
and bootstraps read real rows (`box_learn_model.real_rows`). The shift is never a model input.

Every row depends on nothing after its own label horizon, so building once and purging per fold by that horizon gives
the rows a build inside the fold would (tested: cutting every minute after a fold leaves them bit-identical).
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pandas as pd

from goldbot.research import box_learn_candidates as BC
from goldbot.research import box_learn_features as BF
from goldbot.research import box_learn_labels as BL

SHIFTS_H: dict[str, tuple[int, ...]] = {"4h": (1, 2, 3), "1d": (4, 8, 12, 16, 20)}


def _check(tf: str, shift_h: int) -> None:
    if shift_h not in SHIFTS_H.get(tf, ()):
        raise ValueError(f"no synthetic {tf} rows at +{shift_h} h; the card fixes {SHIFTS_H}")


@contextmanager
def _no_market() -> Iterator[None]:
    """Group D left NaN: C5 masks it at every T, and its engine rows know the real bar clock only."""
    old = BF.NO_MARKET
    BF.NO_MARKET = BF.PRIMARY_TFS
    try:
        yield
    finally:
        BF.NO_MARKET = old


def candidates(minutes: pd.DataFrame, tf: str, shift_h: int, lo: pd.Timestamp, hi: pd.Timestamp, *,
               as_of: pd.Timestamp | None = None) -> pd.DataFrame:
    """The breaks of the shifted T bars decided in [lo, hi), with `shift_h` beside the decision columns. `as_of`:
    `box_learn_candidates.build_candidates`'s clock."""
    _check(tf, shift_h)
    return BC.build_candidates(minutes, tf, lo, hi, as_of=as_of, shift_h=shift_h).assign(shift_h=shift_h)


def labels(cands: pd.DataFrame, rows_1m: pd.DataFrame, minutes: pd.DataFrame, spec: BL.LabelSpec, cut: pd.Timestamp,
           shift_h: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    return BL.label_candidates(cands, rows_1m, minutes, spec, cut, shift_h=shift_h)


def rungs(minutes: pd.DataFrame, tf: str, shift_h: int) -> dict[str, BF.RungFrame]:
    """The rung frames of T's ladder, T's own on the shifted clock."""
    _check(tf, shift_h)
    up = [r for r in BF.ladder(tf)[1:] if r is not None]
    own = BF.rung_frame(BC.moved(minutes, -shift_h), tf)
    bars = BC.moved(own.bars, shift_h)
    return {**BF.rung_frames(minutes, up), tf: own._replace(bars=bars.assign(available_utc=bars["visible_at"]))}


def features(cands: pd.DataFrame, minutes: pd.DataFrame, calendar: pd.DataFrame, tf: str, shift_h: int) -> pd.DataFrame:
    """The POOL columns of the synthetic candidates, group D NaN."""
    m = BF._minutes(minutes)
    with _no_market():
        return BF.build_features(cands, m, calendar=calendar, rungs=rungs(m, tf, shift_h))
