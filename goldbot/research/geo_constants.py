"""geo-v1 loop constants (quant ruling 2026-12-11 on the promotion deadlock: "a frozen LOOP constants record: KILL_E,
KILL_N, KILL_DELTA, REVERT_E (the sim rung), PREQ_MIN_DAYS 20, PREQ_MIN_N 200, MAX_SHADOW_ATTEMPTS 2, and the served
split 0.72/0.20/0.08"; card docs/research/prereg-2026-12-11-geo-v1.md section 10a).

One record, one place: the loop (`geo_loop`), the demo reads (`geo_demo`) and serving (`engine.geo_serve`) all read
`LOOP`, and this file is one of `geo_loop.LOOP_FILES`, so any edit here moves loop_sha and needs a new K row. It sits
apart from geo_loop so the engine's import of the served split pulls in nothing but `goldbot.base` (geo_loop imports
LightGBM and the director; an import error there must never reach the order path of any engine).

KILL_E and REVERT_E are the first rung of {20, 25, 30, 40} whose false-alarm Clopper-Pearson upper bound is <= 0.055
in every cell of the first sim. KILL_Z (quant S6 ruling Q1) is the first rung of {3.0, 3.25, 3.5} at which the UNION
(kill: e-process or the day-clustered bound; revert, champion cells: e against the parent or the bound from 200) passes
every cell of scripts/research/geo_kill_sim.py (label-blind, 0 K; log sha256 `kill_sim_sha256`).
"""
from __future__ import annotations

from goldbot.base import FrozenRecord


class LoopConstants(FrozenRecord):
    kill_e: float = 20.0               # card section 8: harm e-process against G0 above this suspends (sim rung)
    kill_n: int = 500                  # ... or, once this many are in, the mean delta against G0 below kill_delta
    kill_delta: float = -0.05          # AND below 0 by kill_z day-clustered standard errors (quant S6 ruling Q1)
    kill_z: float = 3.0                # the first rung of {3.0, 3.25, 3.5} whose union sim passes every cell
    revert_e: float = 20.0             # forward e-process against the parent above this reverts (sim rung)
    revert_min_n: int = 200            # ... or the same day-clustered bound on the champion's own rows from 200
    preq_min_days: int = 20            # prequential floors: distinct session days ...
    preq_min_n: int = 200              # ... and decisions, below either the read holds (`prequential:thin`)
    max_shadow_attempts: int = 2       # shadow bootstraps under one K; then "bootstrap NULL (underpowered)"
    rate_days: int = 20                # rate tripwire: the first this many session days of GEO decisions ...
    rate_max: float = 22.0             # ... averaging above this many a day hold GEO to G0 until the sim is rerun
    model_p: float = 0.72              # the served split (card section 5): model, template 0, a random template
    control_p: float = 0.20
    random_p: float = 0.08
    kill_sim_sha256: str = "cf0fb2dd657020e498b1d007e8310fc0272f9edd14e36d7ca7d1d2c45182c721"   # v2: the union sim


LOOP = LoopConstants()

__all__ = ["LOOP", "LoopConstants"]
