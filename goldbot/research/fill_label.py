"""The fill label v2 (`label_fill_r_v2`, quant review M2 of rl-v1): a closed exploration ledger row's net R from the
broker's fill prices, commission and paid swap, with a missing cost never read as 0.

"rl-v1's KR1, KR2, gap and fill check read `label_fill_r_v2` only. v1 stays for the cohort read"
(prereg-2026-11-30-rl-v1.md section 2). Split out of `rl_reward` (R200 slice B) so the engine's kill rule can read it
without importing the offline reward module; `rl_reward` re-exports `FillNet` and `label_fill_r_v2`, unchanged.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.labels.triple_barrier import SwapSpec, rollover_nights

if TYPE_CHECKING:
    from goldbot.engine.exploration import ExplorationRecord


class FillNet(FrozenRecord):
    """A closed ledger row's fill label v2 in R (`label_fill_r_v2`): `net_r` None when a cost is missing (`flags`)."""
    net_r: float | None
    fill_r: float | None = None
    commission_r: float | None = None
    swap_r: float | None = None
    flags: tuple[str, ...] = ()


def _contract(symbol: str) -> float | None:
    from goldbot.instruments import contract_size
    try:
        return float(contract_size(symbol))
    except (KeyError, OSError, ValueError):
        return None


def _paid_swap_per_oz(rec: ExplorationRecord, oz: float, swap_spec: SwapSpec | None,
                      server_tz: str | None = None) -> tuple[float | None, list[str]]:
    """USD per oz of swap paid (never credited): the broker's booked swap; else 0 when the hold crossed no server
    midnight (no swap is owed, so nothing is missing: quant L4), counted on the spec's server clock or the
    account's (`server_tz`; none known: the rule is not applied, quant G2), weekend midnights included; else imputed from the broker's rate per rollover held (flagged
    `swap_missing`, `swap_imputed`), else None (`swap_missing`)."""
    fx = float(rec.fx_acct_per_usd or 0.0)
    if rec.swap is not None:
        return max(0.0, -float(rec.swap)) / (oz * fx), []
    if rec.exit_utc is None:
        return None, ["swap_missing"]
    entry, exit_ = pd.DatetimeIndex([rec.sent_utc]), pd.DatetimeIndex([rec.exit_utc])
    tz = swap_spec.server_tz if swap_spec is not None else server_tz
    if tz is None:                                  # quant G2: no clock, no zero-night rule (and no rate: NULL)
        return None, ["swap_missing", "clock_unknown"]
    if int(rollover_nights(entry, exit_, tz, 0, seven_night=True)[0]) == 0:
        return 0.0, []
    if swap_spec is None:
        return None, ["swap_missing"]
    nights = int(rollover_nights(entry, exit_, swap_spec.server_tz, swap_spec.triple_weekday,
                                 swap_spec.seven_night)[0])
    rate = float(swap_spec.usd_per_oz(np.array([rec.side]))[0])
    return max(0.0, -rate) * nights, ["swap_missing", "swap_imputed"]


def label_fill_r_v2(rec: ExplorationRecord, *, side: int, stop_dist: float, swap_spec: SwapSpec | None,
                    server_tz: str | None = None) -> FillNet:
    """The fill label v2 (quant review M2): `exploration_obs.label_fill_r`'s net R (fill prices, less commission and
    paid swap per oz at the row's fx and contract size), but a missing cost is never read as 0. A missing commission,
    fx or contract size, or an unreadable fill, is None (flagged); a swap the deals did not book is imputed from the
    broker's rate per rollover held (`swap_missing`, `swap_imputed`), None without one. v1 stays as recorded."""
    if rec.pnl is None or rec.fill_price is None or rec.exit_price is None:
        return FillNet(net_r=None, flags=("pnl_unreadable",))
    contract = _contract(rec.symbol)
    problems = tuple(f for f, bad in (("fx_unknown", not rec.fx_acct_per_usd), ("contract_unknown", not contract),
                                      ("commission_missing", rec.commission is None)) if bad)
    if problems:
        return FillNet(net_r=None, flags=problems)
    assert contract is not None and rec.commission is not None and rec.fx_acct_per_usd is not None
    oz = rec.lots * contract
    fill_r = side * (float(rec.exit_price) - float(rec.fill_price)) / float(stop_dist)
    comm_r = float(rec.commission) / (oz * float(rec.fx_acct_per_usd)) / float(stop_dist)
    swap, flags = _paid_swap_per_oz(rec, oz, swap_spec, server_tz)
    swap_r = None if swap is None else swap / float(stop_dist)
    return FillNet(net_r=None if swap_r is None else fill_r - comm_r - swap_r, fill_r=fill_r, commission_r=comm_r,
                   swap_r=swap_r, flags=tuple(flags))
