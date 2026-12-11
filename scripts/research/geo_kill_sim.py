"""geo-v1 kill and revert threshold simulation (quant ruling 2026-12-11 on the promotion deadlock, "Kill simulation";
card docs/research/prereg-2026-12-11-geo-v1.md section 11). Label-blind and 0 K: synthetic null rows only, no label,
no candidate and no registry row is read.

The kill rule (`geo_demo.kill_rule`) and the auto-revert (`geo_loop.rollback_check`) run sr-v4 rev 9's per-row
empirical-Bernstein e-process (`sr_v4_harm.run_paths`, the same arithmetic) on the model's per-candidate delta. This
script runs the rev 9 false-alarm grid at geo-v1's own rates and horizon and picks the threshold:

* ladder KILL_E in {20, 25, 30, 40}, every rung read on the same paths;
* sources (label-blind): the rev 9 synthetic recipe (`sr_v4_harm.SYNTH`, stationary block bootstrap of a 100k pool)
  and Student t3 scaled to sd 1.2, both clipped to +-10 R;
* dependence: none and day ICC 0.075 at the low rate, day ICC 0.03 at the high rate (the rev 9 envelope);
* rates: Poisson candidates per session day, LOW_RATE 5 and HIGH_RATE 22 (the rev 9 envelope), times the share of
  candidates that become model rows: SHADOW 1.0 (a shadow model scores every GEO candidate) and CHAMPION 0.72 (the
  served split's model branch);
* horizon: at most HORIZON (1,500) model rows; 750 session days; 10,000 replications per cell; seed 20261129.

Pass, per cell, at a rung: the false-alarm Clopper-Pearson 95 % upper bound <= 0.055 at delta 0. KILL_E and REVERT_E
are the first rung that passes every cell; none passing means GEO never sends (SHADOW stays allowed). Reported, not
gating: the false-alarm rate of the card's second kill clause (mean delta below KILL_DELTA once KILL_N rows are in),
read on the same paths at every row from KILL_N to the horizon (an upper bound of the nightly check).

    python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k.txt

The log is deterministic (no clock, no host): its sha256 is the card's pin.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.research import sr_v4_harm as H  # noqa: E402

RUNGS = (20.0, 25.0, 30.0, 40.0)
LOW_RATE, HIGH_RATE = 5.0, 22.0
SHARES = {"shadow": 1.0, "champion": 0.72}
VARIANTS = (("none", 0.0, LOW_RATE), ("icc0.075", 0.075, LOW_RATE), ("icc0.03", 0.03, HIGH_RATE))
SOURCES = ("synthetic", "t3")
HORIZON = 1_500
DAYS = 750
REPS = 10_000
SEED = H.SIM_SEED
FA_MAX = 0.055
KILL_N, KILL_DELTA = 500, -0.05        # the card's second clause, reported only
POOL = 100_000


def _delta_fa(source: str, *, icc: float, rate: float, reps: int, seed: int) -> float:
    """Share of null paths whose running mean is below KILL_DELTA at any row from KILL_N to HORIZON."""
    rng = np.random.default_rng(seed + 1)
    hits = 0
    pool = H.synthetic_d(POOL, np.random.default_rng(seed)) if source == "synthetic" else None
    for lo in range(0, reps, 500):
        r = min(500, reps - lo)
        n = rng.poisson(rate, (r, DAYS))
        total = np.minimum(n.sum(axis=1), HORIZON)
        length = int(total.max())
        if pool is not None:
            v = pool[H._stationary_idx(rng, r, length, len(pool), H.SIM_BLOCK)]
            sd = float(pool.std())
        else:
            v = rng.standard_t(3, (r, length)) * (1.2 / math.sqrt(3.0))
            sd = 1.2
        if icc:
            u = rng.standard_normal((r, DAYS))
            ends = np.cumsum(n, axis=1)
            day_of = np.minimum(np.stack([np.searchsorted(ends[i], np.arange(length), side="right")
                                          for i in range(r)]), DAYS - 1)
            v = math.sqrt(1.0 - icc) * v + math.sqrt(icc) * sd * np.take_along_axis(u, day_of, axis=1)
        v = np.clip(v, -H.CLIP_R, H.CLIP_R)
        mean = np.cumsum(v, axis=1) / np.arange(1, length + 1)
        idx = np.arange(length)[None, :]
        live = (idx >= KILL_N - 1) & (idx < total[:, None])
        hits += int(((mean < KILL_DELTA) & live).any(axis=1).sum())
    return hits / reps


def run(reps: int = REPS, seed: int = SEED) -> dict[str, Any]:
    cells: list[dict[str, Any]] = []
    pool = H.synthetic_d(POOL, np.random.default_rng(seed))
    for mode, share in SHARES.items():
        for source in SOURCES:
            for name, icc, rate in VARIANTS:
                out = H.simulate("boot" if source == "synthetic" else "t3", reps=reps,
                                 source=pool if source == "synthetic" else None, days=DAYS, rate=rate * share,
                                 icc=icc, horizon=HORIZON, seed=seed, fires=RUNGS)
                at = out["at"]
                by = {}
                for i, c in enumerate(RUNGS):
                    k = int((at[:, i] >= 0).sum())
                    by[str(int(c))] = {"k": k, "fa": round(k / reps, 5),
                                       "cp_upper": round(H.clopper_pearson_upper(k, reps), 5)}
                cells.append({"mode": mode, "source": source, "variant": name, "rate": round(rate * share, 3),
                              "icc": icc, "rungs": by,
                              "delta_clause_fa": round(_delta_fa(source, icc=icc, rate=rate * share, reps=reps,
                                                                 seed=seed), 5)})
    passing = [c for c in RUNGS if all(cell["rungs"][str(int(c))]["cp_upper"] <= FA_MAX for cell in cells)]
    return {"spec": "geo-v1 kill/revert threshold sim (quant ruling 2026-12-11)", "label_blind": True, "k": 0,
            "reps": reps, "seed": seed, "days": DAYS, "horizon": HORIZON, "rungs": list(RUNGS), "fa_max": FA_MAX,
            "rates": {"low": LOW_RATE, "high": HIGH_RATE}, "shares": SHARES, "cells": cells,
            "rung": passing[0] if passing else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True, help="where the deterministic sim log is written")
    ap.add_argument("--reps", type=int, default=REPS)
    a = ap.parse_args(argv)
    got = run(a.reps)
    text = json.dumps(got, indent=1, sort_keys=True) + "\n"
    a.log.parent.mkdir(parents=True, exist_ok=True)
    a.log.write_text(text)
    for cell in got["cells"]:
        worst = ", ".join(f"c={c} cp={v['cp_upper']:.4f}" for c, v in cell["rungs"].items())
        print(f"{cell['mode']:9s} {cell['source']:9s} {cell['variant']:9s} rate {cell['rate']:6.2f}: {worst}; "
              f"delta clause FA {cell['delta_clause_fa']:.4f}")
    print(f"rung: {got['rung']}  log {a.log} sha256 {hashlib.sha256(text.encode()).hexdigest()}")
    return 0 if got["rung"] is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
