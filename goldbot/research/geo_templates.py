"""geo-v1's eight exit templates (architecture 2026-12-11 reading 2: "G0 is the arm's own bracket. G1..G7 are the
{1.0, 1.5}xATR stop x {1.5, 2.5}R target x {BE@+1R, ATR trail} grid minus the (1.5, 2.5, trail) cell. The hold is the
arm's own, never longer. ATR comes from the decision vector"). One table for history and live: the labeller and the
trainer (`research/geo_labels.py`, `research/geo_v1.py`) replay it through `rl_exits.fixed_template` (`as_dense`), and
the engine's tighten-only `geo-v1` stop-mover (`engine/geo_serve.py`) computes the stop in force with `stop_level_r`,
the same rule bar for bar: "the stop level of bar j comes from bars before j only (trail under the best earlier high,
breakeven once an earlier high reached be_at_r)" (`rl_exits.fixed_template`).

Units: R is the template's own stop distance (stop_atr x ATR; G0: the arm's stop). Pure constants and arithmetic: no
engine, RiskGate or order import (research must stay importable without them).
"""
from __future__ import annotations

import math
from typing import Literal

from goldbot.base import FrozenRecord
from goldbot.research.dense_labels import Template

ATR_COLUMN = "atr14"             # the decision vector's ATR (price units, the arm's timeframe)
BE_AT_R = 1.0                    # break-even once the best earlier excursion reaches +1 R
# signed card amendment (quant LOW 7, 2026-12-11): "Template table with trail at the template's own m·ATR" -- the ATR
# trail sits one template stop (stop_atr x ATR) behind the best earlier excursion, as geo_labels.dense_template replays
# it (G2/G4 at 1.0 ATR, G6 at 1.5 ATR); tests/test_geo_template_parity.py holds the two tables equal
TRAIL_R = 1.0                    # the ATR trail's distance behind the best earlier excursion, in R of the template's stop

Mover = Literal["none", "be", "trail"]


class GeoTemplate(FrozenRecord):
    """One exit template. G0 (`stop_atr` None) is the arm's own bracket: its stop and target, no mover."""
    index: int
    stop_atr: float | None
    target_r: float | None
    mover: Mover = "none"

    @property
    def trail_r(self) -> float | None:
        """The trail distance in R of this template's stop (TRAIL_R: its own m x ATR behind), None without a trail."""
        return TRAIL_R if self.mover == "trail" and self.stop_atr else None


def _grid() -> tuple[GeoTemplate, ...]:
    out = [GeoTemplate(index=0, stop_atr=None, target_r=None)]
    movers: tuple[Mover, ...] = ("be", "trail")
    for stop in (1.0, 1.5):
        for target in (1.5, 2.5):
            for mover in movers:
                if (stop, target, mover) == (1.5, 2.5, "trail"):
                    continue
                out.append(GeoTemplate(index=len(out), stop_atr=stop, target_r=target, mover=mover))
    return tuple(out)


TEMPLATES: tuple[GeoTemplate, ...] = _grid()


def bracket(t: GeoTemplate, *, arm_stop: float, arm_target: float, atr: float | None) -> tuple[float, float] | None:
    """(stop, target) in price units from the entry for template `t`: G0 the arm's own; any other stop_atr x ATR and
    target_r x that stop. None when the ATR is missing, non-finite or not positive (the template cannot be built)."""
    if t.stop_atr is None:
        return float(arm_stop), float(arm_target)
    if atr is None or not math.isfinite(atr) or atr <= 0:
        return None
    stop = float(t.stop_atr) * float(atr)
    return stop, float(t.target_r or 0.0) * stop


def stop_level_r(t: GeoTemplate, best_r: float) -> float:
    """The stop in force, in R from the entry (-1 is the initial stop), after bars whose best favourable excursion was
    `best_r`: `rl_exits.fixed_template`'s rule (trail `best - trail_k`, breakeven 0 once best >= be_at_r), never below
    the initial stop. A ratchet by construction: `best_r` only grows."""
    level = -1.0
    if not math.isfinite(best_r):
        return level
    if t.mover == "trail" and t.trail_r is not None:
        level = max(level, best_r - t.trail_r)
    if t.mover == "be" and best_r >= BE_AT_R:
        level = max(level, 0.0)
    return level


def as_dense(t: GeoTemplate, arm_target_r: float) -> Template:
    """The same template as `dense_labels.Template` in R of its own stop, for `rl_exits.fixed_template`: stop_k 1,
    target_k its target_r (G0: the arm's target / stop), trail_k and be_at_r from its mover."""
    return Template(name=f"G{t.index}", stop_k=1.0,
                    target_k=float(t.target_r) if t.target_r is not None else float(arm_target_r),
                    trail_k=t.trail_r, be_at_r=BE_AT_R if t.mover == "be" else None)


__all__ = ["ATR_COLUMN", "BE_AT_R", "TEMPLATES", "TRAIL_R", "GeoTemplate", "as_dense", "bracket", "stop_level_r"]
