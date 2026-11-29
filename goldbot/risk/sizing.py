"""RiskGate's sizing arithmetic as pure functions (design "Sizing" and "Hard limits"), so the analytics that must agree
with the gate (research/ruin.py, research/min_lot.py) share one copy of it.

This mirrors goldbot/risk/gate.py `RiskGate.check` (the "sizing" block) line for line:
* the model multiplier is clamped to `multiplier_bounds`;
* in the 8% stage (or the supervisor's combined 8% stage) risk per trade is halved AND the multiplier is capped at 0.5,
  so at m = 1 the real risk is a quarter of the normal rate;
* risk per trade x multiplier is capped at `max_risk_per_trade` after the multiplier (clamped, not rejected);
* stop distance = max(stop_atr x ATR, stops level + spread);
* lots = equity x risk x m / (stop distance x contract x fx), rounded down to the lot step, at least the minimum lot, at
  most the maximum; the trade is skipped when the minimum lot would risk more than 1.2x the target, and never more
  than the per-trade maximum (1%) whatever the target.
* fx (BACKLOG 28, ADR 0004 A3) is the account currency per USD of P&L: the stop is a USD amount (XAUUSD P&L is in
  USD), equity is in the deposit currency. 1 on a USD account; the broker's conversion otherwise (`account_fx`).
* Multi-instrument demo (plan 2026-11-02: "P&L currency -> account currency per quote via loss_per_lot, refuse without
  it"): another instrument's stop is in its own price units and its P&L in its profit currency (USDJPY: JPY), so fx
  is the account currency per unit of that currency, always the broker's own figure (`acct_per_quote` of
  `loss_per_lot` over a 1.0 move, `instrument_fx`); without it the entry is refused. `size_lots` is unchanged: its
  `contract_oz` is the instrument's units per lot and its `acct_per_usd` that fx.
RiskGate.check calls these functions for its arithmetic; tests/test_sizing_parity.py runs the gate against them so a
second copy (the analytics) cannot drift.
"""
from __future__ import annotations

import math
from typing import Protocol

from goldbot.base import FrozenRecord

MIN_LOT_TOLERANCE = 1.2      # the minimum lot is used only while it keeps risk within 1.2x the target
SIZE_DOWN_RISK = 0.5         # 8% stage: risk per trade halved
SIZE_DOWN_MULT_CAP = 0.5     # 8% stage: multiplier ceiling
# dp-v1 (prereg-2026-11-29-deep-policy.md section 11, F_MIN; frozen: a change is a new SPEC_VERSION): the smallest
# size fraction a size head may ask for. "f is clamped to [F_MIN 0.25, 1]" (section 2.3, TS HIGH-2)
SIZE_SCALE_MIN = 0.25


class SizingLimits(Protocol):
    """What sizing reads from the limits (gate.RiskLimits has these fields)."""

    @property
    def risk_per_trade(self) -> float: ...
    @property
    def max_risk_per_trade(self) -> float: ...
    @property
    def multiplier_bounds(self) -> tuple[float, float]: ...


class EffectiveRisk(FrozenRecord):
    risk_frac: float          # risk per trade after the stage
    mult: float               # multiplier after the bounds, the stage cap and the hard maximum
    target: float             # risk_frac x mult: the fraction of equity the trade is sized to lose at the stop
    # the minimum lot's 1.2x tolerance never goes above this (design Hard limits: 1% per trade; review LOW-4)
    max_risk: float = math.inf


class LotSize(FrozenRecord):
    lots_raw: float
    lots: float               # unrounded steps x step (the gate reports round(lots, 2))
    realised_risk: float      # lots x stop x contract x fx / equity
    refused: bool             # min_lot_exceeds_risk
    risk_per_lot: float = 0.0  # stop x contract x fx: account currency lost at the stop by one lot


USD_FX_TOLERANCE = 0.01      # a USD account's broker conversion must be 1 within 1%: anything else is not XAUUSD terms


def account_fx(account_currency: str, acct_per_usd: float | None) -> float | None:
    """Account currency per USD of XAUUSD P&L, or None when it is not known (the gate then refuses the entry with
    `fx_conversion_unavailable`; it never guesses). A USD account is 1 by definition, and a broker figure that
    disagrees by more than 1% means the symbol or contract is not what the sizing assumes, so it is refused too. Any
    other currency needs the broker's figure (finite and > 0). A blank currency is never sized: the engine could not
    read the deposit currency, so no conversion is known (October safety batch, LOW)."""
    if not account_currency.strip():
        return None
    fx = float(acct_per_usd) if acct_per_usd is not None and math.isfinite(acct_per_usd) and acct_per_usd > 0 else None
    if account_currency.strip().upper() == "USD":
        return None if fx is not None and abs(fx - 1.0) > USD_FX_TOLERANCE else 1.0
    return fx


def acct_per_quote(loss_per_lot: float | None, contract_size: float) -> float | None:
    """Account currency per unit of the instrument's profit currency, from the broker's `loss_per_lot(symbol, side,
    price, 1.0)` (MT5 order_calc_profit: one lot's loss over a 1.0 price move, account currency) over the contract
    size. None when either is missing, not finite or not positive: the caller then refuses, never guesses."""
    if loss_per_lot is None or not (math.isfinite(loss_per_lot) and loss_per_lot > 0):
        return None
    if not (math.isfinite(contract_size) and contract_size > 0):
        return None
    return float(loss_per_lot) / float(contract_size)


def instrument_fx(account_currency: str, profit_currency: str | None, acct_per_quote: float | None) -> float | None:
    """The conversion a non-XAUUSD instrument is sized with: the broker's figure (`acct_per_quote`), or None (the
    entry is refused, `fx_conversion_unavailable`). Stricter than `account_fx`: no currency is 1 by definition, so a
    USD account trading USDJPY is never sized as if JPY were USD, and an instrument quoted in the account's own
    currency (UK100 on a GBP account) must still read about 1 (within USD_FX_TOLERANCE), which checks the declared
    profit currency and contract against what the broker trades. Unknown currencies are refused."""
    acct = account_currency.strip().upper()
    profit = (profit_currency or "").strip().upper()
    if not acct or not profit:
        return None
    if acct_per_quote is None or not (math.isfinite(acct_per_quote) and acct_per_quote > 0):
        return None
    fx = float(acct_per_quote)
    if acct == profit and abs(fx - 1.0) > USD_FX_TOLERANCE:
        return None
    return fx


def effective_risk(limits: SizingLimits, size_down: bool, mult: float,
                   risk_frac: float | None = None) -> EffectiveRisk:
    """`size_down`: the account is in the 8% stage or the supervisor's combined size-down flag is set (the gate's
    `st.stage == Stage.SIZE_DOWN or st.combined_size_down`). `risk_frac`: the risk per trade before the multiplier
    (the gate's `RiskLimits.risk_for`, dynamic limits); None = `limits.risk_per_trade`. The stage, the multiplier and
    the per-trade maximum apply to it as to the fixed rate ("the multiplier and the 1% hard cap still apply")."""
    lo, hi = limits.multiplier_bounds
    m = min(max(mult, lo), hi)
    if risk_frac is None or not (math.isfinite(risk_frac) and risk_frac > 0):
        risk_frac = limits.risk_per_trade
    if size_down:
        risk_frac *= SIZE_DOWN_RISK
        m = min(m, SIZE_DOWN_MULT_CAP)
    if risk_frac * m > limits.max_risk_per_trade:
        m = limits.max_risk_per_trade / risk_frac
    return EffectiveRisk(risk_frac=risk_frac, mult=m, target=risk_frac * m, max_risk=limits.max_risk_per_trade)


def clamp_size_scale(f: float) -> tuple[float, bool]:
    """dp-v1 G1 (TS HIGH-2): "Before that it checks `math.isfinite(f)`. A non-finite f takes the S1 fallback level
    (f = 1, logged). Then f is clamped to [F_MIN 0.25, 1]." (f, fell_back). `min(max(f, 0), 1)` alone returns NaN for
    a NaN f, so the finite check comes first."""
    if not math.isfinite(f):
        return 1.0, True
    return min(max(f, SIZE_SCALE_MIN), 1.0), False


def scale_lots(sz: LotSize, f: float, *, volume_min: float, volume_step: float, equity: float) -> LotSize:
    """dp-v1 G1: a size fraction applied AFTER `effective_risk` and the lot sizing, "target = min(eff.target,
    eff.target x f)": the raw lots are linear in the target, so this is `size_lots` at that target, floored to the
    step. "S1 cannot size below `volume_min`, so it does nothing on arms already at the minimum lot": a minimum-lot
    trade (or one `size_lots` refused) is returned as it is, and a scaled size never drops below the minimum lot nor
    rises above the unscaled lots, so a scale never turns an allowed order into a refusal. `f` is already clamped
    (`clamp_size_scale`)."""
    if sz.refused or not f < 1.0 or sz.lots <= volume_min + 1e-12:
        return sz
    raw = sz.lots_raw * f
    steps = math.floor(raw / volume_step + 1e-9)
    lots = min(sz.lots, max(volume_min, steps * volume_step))
    return LotSize(lots_raw=raw, lots=lots, realised_risk=lots * sz.risk_per_lot / equity, refused=False,
                   risk_per_lot=sz.risk_per_lot)


def stop_distance(stop_atr: float, atr_usd: float, *, stops_level_points: float = 0.0, spread_points: float = 0.0,
                  point: float = 0.01) -> float:
    """The planned stop in price units, floored at the broker's stops level plus the spread."""
    return max(stop_atr * atr_usd, stops_level_points * point + spread_points * point)


def size_lots(*, equity: float, risk: EffectiveRisk, stop_distance: float, contract_oz: float, volume_min: float,
              volume_step: float, volume_max: float, acct_per_usd: float = 1.0,
              commission_per_oz: float = 0.0) -> LotSize:
    """Lots for a trade sized to lose risk.target x equity (account currency) at `stop_distance` (USD per oz).
    `acct_per_usd` converts the USD stop into the account currency (1 on a USD account; `account_fx`). The products
    keep the pre-conversion operand order (equity x risk_frac x mult, stop x contract, then x fx) so a USD account
    (fx = 1.0, an exact multiply) rounds every boundary case as before. `commission_per_oz` (price units, round trip)
    is part of one lot's risk (demo non-gold fill audit 2026-11-03: the planned risk includes the commission); 0 adds
    an exact 0.0, so every case without it rounds as before."""
    risk_amount = equity * risk.risk_frac * risk.mult
    per_oz = stop_distance + commission_per_oz
    risk_per_lot = per_oz * contract_oz * acct_per_usd
    lots_raw = risk_amount / risk_per_lot
    steps = math.floor(lots_raw / volume_step + 1e-9)   # 0.25 // 0.01 == 24.0 in floats: not here
    lots = max(volume_min, steps * volume_step)
    lots = min(lots, volume_max)
    realised = lots * per_oz * contract_oz * acct_per_usd / equity
    refused = realised > min(MIN_LOT_TOLERANCE * risk.risk_frac * risk.mult, risk.max_risk) and lots_raw < volume_min
    return LotSize(lots_raw=lots_raw, lots=lots, realised_risk=realised, refused=refused, risk_per_lot=risk_per_lot)


def next_stage(stage: str, dd: float, stage1: float, stage2: float, clear: float) -> str:
    """The drawdown stage machine (gate.py `update_stage`) on Stage values: "normal", "size_down", "halted". `dd` is
    1 - equity / closed-balance high-water mark. Halted is sticky (only the owner's re-arm clears it)."""
    if stage == "halted":
        return stage
    if dd >= stage2:
        return "halted"
    if dd >= stage1:
        return "size_down"
    if stage == "size_down" and dd < clear:
        return "normal"
    return stage
