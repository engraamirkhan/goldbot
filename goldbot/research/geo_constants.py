"""geo-v1 loop constants (quant ruling 2026-12-11 on the promotion deadlock: "a frozen LOOP constants record: KILL_E,
KILL_N, KILL_DELTA, REVERT_E (the sim rung), PREQ_MIN_DAYS 20, PREQ_MIN_N 200, MAX_SHADOW_ATTEMPTS 2, and the served
split 0.72/0.20/0.08"; card docs/research/prereg-2026-12-11-geo-v1.md section 11).

One record, one place: the loop (`geo_loop`), the demo reads (`geo_demo`) and serving (`engine.geo_serve`) all read
`LOOP`, and this file is one of `geo_loop.LOOP_FILES`, so any edit here moves loop_sha and needs a new K row. It sits
apart from geo_loop so the engine's import of the served split pulls in nothing but `goldbot.base` (geo_loop imports
LightGBM and the director; an import error there must never reach the order path of any engine).

KILL_E and REVERT_E are the first rung of {20, 25, 30, 40} whose false-alarm Clopper-Pearson upper bound is <= 0.055
in every cell of scripts/research/geo_kill_sim.py (label-blind, 0 K; log sha256 `kill_sim_sha256`).
"""
from __future__ import annotations

from goldbot.base import FrozenRecord


class LoopConstants(FrozenRecord):
    kill_e: float = 20.0               # card section 8: harm e-process against G0 above this suspends (sim rung)
    kill_n: int = 500                  # ... or the mean delta against G0 below kill_delta once this many are in
    kill_delta: float = -0.05
    revert_e: float = 20.0             # forward e-process against the parent above this reverts (sim rung)
    preq_min_days: int = 20            # prequential floors: distinct session days ...
    preq_min_n: int = 200              # ... and decisions, below either the read holds (`prequential:thin`)
    max_shadow_attempts: int = 2       # shadow bootstraps under one K; then "bootstrap NULL (underpowered)"
    model_p: float = 0.72              # the served split (card section 5): model, template 0, a random template
    control_p: float = 0.20
    random_p: float = 0.08
    kill_sim_sha256: str = "b03917f643493402068b871771b28ee0d6e388bbac8449750228c9abfa652e4e"


LOOP = LoopConstants()

__all__ = ["LOOP", "LoopConstants"]
