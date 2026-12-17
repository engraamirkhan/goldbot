"""The account's lot setting against the broker's minimum lot, said at the engine's start (ADR 0125 section 4a; security
review of the DR carrier 2026-12-16).

The box-learn-v1 level-touch rows ask the RiskGate for `EngineConfig.lot` (`level_touch.lot`), and the gate sends a
minimum-lot exploration arm at the broker's minimum only (`exploration_not_min_lot`). With any other lot every one of
their entries is refused, one at a time, after its touch. `check_start` says so once, loudly, when the engine starts
(ERROR log and a journal row); `arm_load:<account>` (ops/checks/entries.py) keeps warning while it lasts. It changes no
order, lot or limit, and never stops the start: the exits must run."""
from __future__ import annotations

import logging
import math
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goldbot.engine.exploration import Exploration
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

REFUSED = "exploration_lot_refused"
UNCHECKED = "exploration_lot_unchecked"


def mismatch(lot: float, volume_min: float) -> bool:
    """The RiskGate would refuse a minimum-lot arm at `lot` (its own 1e-9 tolerance)."""
    return abs(float(lot) - float(volume_min)) > 1e-9


def check_start(eng: Engine, ex: Exploration) -> None:
    """Journal REFUSED (or UNCHECKED when the broker cannot say its minimum) when this book has level-touch arms that
    send at the account's lot: not replay-only, and not a growth arm, which the gate sizes itself. Never raises."""
    from goldbot.engine.level_touch import is_level_rule
    growth = eng.gate.limits.growth_arms
    arms = sorted(a.arm_id for a in ex.arms.values()
                  if is_level_rule(a) and a.spec.control_mode == "broker" and a.arm_id not in growth)
    if not arms:
        return
    row = {"ts": time.time(), "agent": None, "arms": arms, "lot": eng.cfg.lot}
    try:
        volume_min = float(eng.broker.symbol_info(eng.cfg.symbol).volume_min)
        if not (math.isfinite(volume_min) and volume_min > 0):
            raise ValueError("unusable minimum lot")
    except Exception as exc:                        # noqa: BLE001 - reporting only: the start and every exit go on
        log.warning("account lot not checked against the broker's minimum (%s); health checks it once the terms are "
                    "known", type(exc).__name__)
        eng.decisions.append({**row, "action": UNCHECKED, "error": type(exc).__name__})
        return
    if mismatch(eng.cfg.lot, volume_min):
        log.error("the account's lot setting %g is not the broker's minimum lot %g: the RiskGate refuses every entry of "
                  "%s (exploration_not_min_lot). Set `lot` in config/accounts.yaml to the minimum", eng.cfg.lot,
                  volume_min, ", ".join(arms))
        eng.decisions.append({**row, "action": REFUSED, "volume_min": volume_min})
