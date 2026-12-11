"""geo-v1 kill and revert false-alarm simulation (quant rulings 2026-12-11: the promotion deadlock "Kill simulation",
and S6 Q1 "union sim"; card docs/research/prereg-2026-12-11-geo-v1.md sections 8, 10 and 10a). Label-blind and 0 K:
synthetic null rows only, no label, candidate or registry row is read.

What is simulated is exactly what runs nightly:

* kill (every model-branch row of the procedure, shadow rows included): the sr-v4 rev 9 per-row empirical-Bernstein
  harm e-process against G0 above KILL_E (20, `sr_v4_harm.run_paths`), OR kill clause 2 read at each session-day end
  (the job runs nightly): n >= KILL_N (500), mean < KILL_DELTA (-0.05 R) and mean + KILL_Z x SE_day < 0, SE_day the
  day-clustered standard error (`geo_loop.day_bound` / `bound_trips`, the same arithmetic; a test holds them equal);
* revert (the champion's own rows since its pointer row; champion cells only): the e-process against the parent above
  REVERT_E (20) on an independent null path (the value against the parent is not the value against G0; independent
  paths make the union's false-alarm rate the larger one), OR revert clause 2: the same bound from REVERT_MIN_N (200).

Grid (rev 9's envelope): sources the rev 9 synthetic block-bootstrap recipe and Student t3 at sd 1.2, both clipped to
+-10 R; dependence none and day ICC 0.075 at LOW_RATE 5 candidates a session day, day ICC 0.03 at HIGH_RATE 22; row
shares SHADOW 1.0 (a shadow scores every GEO candidate) and CHAMPION 0.72 (the split's model branch); horizon 1,500
model rows over 750 session days; 10,000 replications a cell; seed 20261129. Optional `--rate` cells add measured
candidate rates (the card's rate tripwire reruns this at the measured rate).

Pass at a KILL_Z rung of {3.0, 3.25, 3.5}: the union's false-alarm Clopper-Pearson 95 % upper bound <= 0.055 in EVERY
cell (kill in every cell, revert in every champion cell). KILL_Z is the first passing rung; none passing: GEO never
sends (SHADOW stays allowed).

    python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k-v2.txt

The log is deterministic (no clock, no host): its sha256 is pinned as `geo_constants.LOOP.kill_sim_sha256`.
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
from goldbot.research.geo_constants import LOOP  # noqa: E402

Z_LADDER = (3.0, 3.25, 3.5)
E_FIRE = 20.0                        # KILL_E = REVERT_E (the first sim, rung 20 of {20, 25, 30, 40})
LOW_RATE, HIGH_RATE = 5.0, 22.0
SHARES = {"shadow": 1.0, "champion": 0.72}
VARIANTS = (("none", 0.0, LOW_RATE), ("icc0.075", 0.075, LOW_RATE), ("icc0.03", 0.03, HIGH_RATE))
SOURCES = ("synthetic", "t3")
HORIZON = 1_500
DAYS = 750
REPS = 10_000
SEED = H.SIM_SEED
FA_MAX = 0.055
POOL = 100_000
CHUNK = 500


def paths(rng: np.random.Generator, source: str, pool: np.ndarray, *, reps: int, rate: float, icc: float
          ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(v (reps, L) null rows, n (reps, DAYS) rows per session day, total (reps,) rows used): `sr_v4_harm.simulate`'s
    recipe with the day counts kept."""
    n = rng.poisson(rate, (reps, DAYS))
    total = np.minimum(n.sum(axis=1), HORIZON)
    length = max(int(total.max()), 1)
    if source == "synthetic":
        src = pool - pool.mean()
        v = src[H._stationary_idx(rng, reps, length, len(src), H.SIM_BLOCK)]
        sd = float(src.std())
    else:
        v = rng.standard_t(3, (reps, length)) * (1.2 / math.sqrt(3.0))
        sd = 1.2
    if icc:
        u = rng.standard_normal((reps, DAYS))
        ends = np.cumsum(n, axis=1)
        day_of = np.minimum(np.stack([np.searchsorted(ends[i], np.arange(length), side="right")
                                      for i in range(reps)]), DAYS - 1)
        v = math.sqrt(1.0 - icc) * v + math.sqrt(icc) * sd * np.take_along_axis(u, day_of, axis=1)
    return np.clip(v, -H.CLIP_R, H.CLIP_R), n, total


def day_end_trips(v: np.ndarray, n: np.ndarray, total: np.ndarray, *, n_min: int, zs: tuple[float, ...],
                  kill_delta: float = LOOP.kill_delta) -> np.ndarray:
    """(reps, len(zs)) bool: clause 2 tripped at any session-day end, for each z. At a day end with N rows: m the
    mean, SE_day = sqrt(sum_d (S_d - n_d m)^2) / N over the days so far (`geo_loop.day_bound`), tripped when N >= n_min,
    m < kill_delta and m + z SE_day < 0 (`geo_loop.bound_trips`)."""
    reps = v.shape[0]
    ends = np.minimum(np.cumsum(n, axis=1), total[:, None])                     # rows seen by each day end
    nd = np.diff(np.concatenate([np.zeros((reps, 1), dtype=ends.dtype), ends], axis=1), axis=1)
    c = np.concatenate([np.zeros((reps, 1)), np.cumsum(v, axis=1)], axis=1)
    csum = np.take_along_axis(c, ends, axis=1)
    s = np.diff(np.concatenate([np.zeros((reps, 1)), csum], axis=1), axis=1)  # each day's sum
    a, b, q = np.cumsum(s * s, axis=1), np.cumsum(nd * s, axis=1), np.cumsum(nd * nd, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        m = np.where(ends > 0, csum / np.maximum(ends, 1), 0.0)
        se = np.sqrt(np.maximum(a - 2.0 * m * b + m * m * q, 0.0)) / np.maximum(ends, 1)
    base = (ends >= n_min) & (m < kill_delta)
    return np.stack([(base & (m + z * se < 0)).any(axis=1) for z in zs], axis=1)


def _cell(source: str, pool: np.ndarray, *, rate: float, icc: float, revert: bool, reps: int, seed: int
          ) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    alt = np.random.default_rng(seed + 7)
    kill = np.zeros((reps, len(Z_LADDER)), dtype=bool)
    rev = np.zeros((reps, len(Z_LADDER)), dtype=bool)
    e_kill = np.zeros(reps, dtype=bool)
    b_kill = np.zeros((reps, len(Z_LADDER)), dtype=bool)
    for lo in range(0, reps, CHUNK):
        r = min(CHUNK, reps - lo)
        v, n, total = paths(rng, source, pool, reps=r, rate=rate, icc=icc)
        e = H.run_paths(v, total, fires=(E_FIRE,))["at"][:, 0] >= 0
        bk = day_end_trips(v, n, total, n_min=LOOP.kill_n, zs=Z_LADDER)
        e_kill[lo:lo + r], b_kill[lo:lo + r] = e, bk
        kill[lo:lo + r] = e[:, None] | bk
        if revert:
            v2, _, total2 = paths(alt, source, pool, reps=r, rate=rate, icc=icc)
            e2 = H.run_paths(v2, np.minimum(total, total2), fires=(E_FIRE,))["at"][:, 0] >= 0
            rev[lo:lo + r] = e2[:, None] | day_end_trips(v, n, total, n_min=LOOP.revert_min_n, zs=Z_LADDER)

    def read(hit: np.ndarray) -> dict[str, Any]:
        k = int(hit.sum())
        return {"k": k, "fa": round(k / reps, 5), "cp_upper": round(H.clopper_pearson_upper(k, reps), 5)}
    out: dict[str, Any] = {"kill_e_only": read(e_kill)}
    for i, z in enumerate(Z_LADDER):
        out[f"z{z}"] = {"kill_union": read(kill[:, i]), "kill_bound_only": read(b_kill[:, i]),
                        **({"revert_union": read(rev[:, i])} if revert else {})}
    return out


def run(reps: int = REPS, seed: int = SEED, extra_rates: tuple[float, ...] = ()) -> dict[str, Any]:
    pool = H.synthetic_d(POOL, np.random.default_rng(seed))
    variants = [*VARIANTS, *((f"measured{r:g}", 0.03, r) for r in extra_rates)]
    cells: list[dict[str, Any]] = []
    for mode, share in SHARES.items():
        for source in SOURCES:
            for name, icc, rate in variants:
                got = _cell(source, pool, rate=rate * share, icc=icc, revert=mode == "champion", reps=reps,
                            seed=seed)
                cells.append({"mode": mode, "source": source, "variant": name, "rate": round(rate * share, 3),
                              "icc": icc, **got})

    def passes(z: float) -> bool:
        key = f"z{z}"
        return all(c[key]["kill_union"]["cp_upper"] <= FA_MAX
                   and ("revert_union" not in c[key] or c[key]["revert_union"]["cp_upper"] <= FA_MAX)
                   for c in cells)
    ok = [z for z in Z_LADDER if passes(z)]
    return {"spec": "geo-v1 kill/revert union false-alarm sim (quant rulings 2026-12-11, S6 Q1)", "label_blind": True,
            "k": 0, "reps": reps, "seed": seed, "days": DAYS, "horizon": HORIZON, "e_fire": E_FIRE,
            "kill_n": LOOP.kill_n, "revert_min_n": LOOP.revert_min_n, "kill_delta": LOOP.kill_delta,
            "z_ladder": list(Z_LADDER), "fa_max": FA_MAX, "rates": {"low": LOW_RATE, "high": HIGH_RATE,
                                                                     "measured": list(extra_rates)},
            "shares": SHARES, "cells": cells, "kill_z": ok[0] if ok else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True, help="where the deterministic sim log is written")
    ap.add_argument("--reps", type=int, default=REPS)
    ap.add_argument("--rate", type=float, action="append", default=[],
                    help="a measured candidates-per-session-day rate to add as cells (day ICC 0.03)")
    a = ap.parse_args(argv)
    got = run(a.reps, extra_rates=tuple(a.rate))
    text = json.dumps(got, indent=1, sort_keys=True) + "\n"
    a.log.parent.mkdir(parents=True, exist_ok=True)
    a.log.write_text(text)
    for c in got["cells"]:
        zs = "; ".join(f"z={z} kill {c[f'z{z}']['kill_union']['cp_upper']:.4f}"
                       + (f" revert {c[f'z{z}']['revert_union']['cp_upper']:.4f}" if 'revert_union' in c[f'z{z}']
                          else "") for z in Z_LADDER)
        print(f"{c['mode']:9s} {c['source']:9s} {c['variant']:12s} rate {c['rate']:6.2f}: {zs}")
    print(f"kill_z: {got['kill_z']}  log {a.log} sha256 {hashlib.sha256(text.encode()).hexdigest()}")
    return 0 if got["kill_z"] is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
