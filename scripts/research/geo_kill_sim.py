"""geo-v1 kill and revert false-alarm simulation (quant rulings 2026-12-11: the promotion deadlock "Kill simulation",
S6 Q1 "union sim" and S7 "cap the harm stream per day"; card docs/research/prereg-2026-12-11-geo-v1.md sections 8, 10
and 10a). Label-blind and 0 K: synthetic null rows only, no label, candidate or registry row is read.

The harm stream is capped on every path (quant S7 ruling): a session day carries at most HARM_CAP (LOOP.harm_cap,
16) rows, as `geo_demo._harm_stream` keeps them (the lowest sha256 of the candidate id: blind to outcomes, so on null
rows the cap is exactly min(rows that day, HARM_CAP)), and clause 2 also needs DAYS_MIN (LOOP.bound_min_days, 20)
distinct session days.

What is simulated is exactly what runs nightly:

* kill (every model-branch row of the procedure, shadow rows included, capped): the sr-v4 rev 9 per-row
  empirical-Bernstein harm e-process against G0 above KILL_E (`sr_v4_harm.run_paths`), OR kill clause 2 read at each
  session-day end (the job runs nightly): n >= KILL_N (500), days >= DAYS_MIN, mean < KILL_DELTA (-0.05 R) and
  mean + KILL_Z x SE_day < 0, SE_day the day-clustered standard error (`geo_loop.day_bound` / `bound_trips`, the same
  arithmetic; a test holds them equal);
* revert (the champion's own capped rows since its pointer row; champion cells only): the e-process against the
  parent above REVERT_E (= KILL_E) on an independent null path (the value against the parent is not the value against
  G0; independent paths make the union's false-alarm rate the larger one), OR revert clause 2: the same bound from
  REVERT_MIN_N (200) on DAYS_MIN days.

Grid (rev 9's envelope, quant S7 rates): sources the rev 9 synthetic block-bootstrap recipe and Student t3 at sd 1.2,
both clipped to +-10 R; raw candidate rates a session day 5 (dependence none, and day ICC 0.075), 22 (ICC 0.03), 42.2
(ICC 0.03, the measured rate) and 100 (ICC 0.03, and ICC 0.075); row shares SHADOW 1.0 (a shadow scores every GEO
candidate) and CHAMPION 0.72 (the split's model branch), applied before the cap; horizon 1,500 model rows over 750
session days; 10,000 replications a cell; seed 20261129.

Pass at a (KILL_E = REVERT_E, KILL_Z) pair: the union's false-alarm Clopper-Pearson 95 % upper bound <= 0.055 in
EVERY cell (kill in every cell, revert in every champion cell). The pre-declared fallback picks the first passing pair
over KILL_E {20, 25, 30, 40} (outer) x KILL_Z {3.0, 3.25, 3.5} (inner); none passing: GEO never sends (SHADOW stays
allowed). Every rung's worst cell is in the log.

    python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k-v3.txt

The log is deterministic (no clock, no host): its sha256 is pinned as `geo_constants.LOOP.kill_sim_sha256`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.research import sr_v4_harm as H  # noqa: E402
from goldbot.research.geo_constants import LOOP  # noqa: E402

E_LADDER = (20.0, 25.0, 30.0, 40.0)  # KILL_E = REVERT_E, the outer rung of the fallback
Z_LADDER = (3.0, 3.25, 3.5)          # KILL_Z, the inner rung
HARM_CAP = LOOP.harm_cap             # rows a session day in the harm stream (quant S7 ruling)
DAYS_MIN = LOOP.bound_min_days       # clause 2's day floor
SHARES = {"shadow": 1.0, "champion": 0.72}
VARIANTS = (("none", 0.0, 5.0), ("icc0.075", 0.075, 5.0), ("icc0.03", 0.03, 22.0), ("icc0.03", 0.03, 42.2),
            ("icc0.03", 0.03, 100.0), ("icc0.075", 0.075, 100.0))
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
    recipe with the day counts kept, each day capped at HARM_CAP rows (the harm stream)."""
    n = np.minimum(rng.poisson(rate, (reps, DAYS)), HARM_CAP)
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
                  days_min: int = DAYS_MIN, kill_delta: float = LOOP.kill_delta) -> np.ndarray:
    """(reps, len(zs)) bool: clause 2 tripped at any session-day end, for each z. At a day end with N rows on D
    distinct days with rows: m the mean, SE_day = sqrt(sum_d (S_d - n_d m)^2) / N over the days so far
    (`geo_loop.day_bound`), tripped when N >= n_min, D >= days_min, m < kill_delta and m + z SE_day < 0
    (`geo_loop.bound_trips`)."""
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
    seen = np.cumsum(nd > 0, axis=1)                                          # distinct days with rows so far
    base = (ends >= n_min) & (seen >= days_min) & (m < kill_delta)
    return np.stack([(base & (m + z * se < 0)).any(axis=1) for z in zs], axis=1)


def _cell(source: str, pool: np.ndarray, *, rate: float, icc: float, revert: bool, reps: int, seed: int
          ) -> dict[str, Any]:
    """One cell's reads at every (e, z) rung: every e threshold reads the SAME e-process path (`run_paths` fires)."""
    rng = np.random.default_rng(seed)
    alt = np.random.default_rng(seed + 7)
    ne, nz = len(E_LADDER), len(Z_LADDER)
    e_kill = np.zeros((reps, ne), dtype=bool)
    e_rev = np.zeros((reps, ne), dtype=bool)
    b_kill = np.zeros((reps, nz), dtype=bool)
    b_rev = np.zeros((reps, nz), dtype=bool)
    for lo in range(0, reps, CHUNK):
        r = min(CHUNK, reps - lo)
        v, n, total = paths(rng, source, pool, reps=r, rate=rate, icc=icc)
        e_kill[lo:lo + r] = H.run_paths(v, total, fires=E_LADDER)["at"] >= 0
        b_kill[lo:lo + r] = day_end_trips(v, n, total, n_min=LOOP.kill_n, zs=Z_LADDER)
        if revert:
            v2, _, total2 = paths(alt, source, pool, reps=r, rate=rate, icc=icc)
            e_rev[lo:lo + r] = H.run_paths(v2, np.minimum(total, total2), fires=E_LADDER)["at"] >= 0
            b_rev[lo:lo + r] = day_end_trips(v, n, total, n_min=LOOP.revert_min_n, zs=Z_LADDER)

    def read(hit: np.ndarray) -> dict[str, Any]:
        k = int(hit.sum())
        return {"k": k, "fa": round(k / reps, 5), "cp_upper": round(H.clopper_pearson_upper(k, reps), 5)}
    out: dict[str, Any] = {"kill_e_only": {f"e{e:g}": read(e_kill[:, i]) for i, e in enumerate(E_LADDER)},
                           "kill_bound_only": {f"z{z}": read(b_kill[:, j]) for j, z in enumerate(Z_LADDER)}}
    for i, e in enumerate(E_LADDER):
        for j, z in enumerate(Z_LADDER):
            out[f"e{e:g}_z{z}"] = {"kill_union": read(e_kill[:, i] | b_kill[:, j]),
                                   **({"revert_union": read(e_rev[:, i] | b_rev[:, j])} if revert else {})}
    return out


def worst(cells: list[dict[str, Any]], e: float, z: float) -> dict[str, Any]:
    """The rung's worst cell: the largest CP upper over every cell's kill union and every champion cell's revert."""
    key = f"e{e:g}_z{z}"
    reads = [(c[key][u]["cp_upper"], f"{c['mode']}/{c['source']}/{c['variant']}@{c['raw_rate']:g}/{u}")
             for c in cells for u in ("kill_union", "revert_union") if u in c[key]]
    cp, where = max(reads)
    return {"kill_e": e, "kill_z": z, "worst_cp_upper": cp, "worst_cell": where, "passes": cp <= FA_MAX}


def first_pass(passes: Callable[[float, float], bool]) -> tuple[float, float] | None:
    """The pre-declared fallback (quant S7 ruling): the first (KILL_E, KILL_Z) that passes, KILL_E outer, KILL_Z
    inner; None when none does (GEO never sends; SHADOW stays allowed)."""
    return next(((e, z) for e in E_LADDER for z in Z_LADDER if passes(e, z)), None)


def run(reps: int = REPS, seed: int = SEED) -> dict[str, Any]:
    pool = H.synthetic_d(POOL, np.random.default_rng(seed))
    cells: list[dict[str, Any]] = []
    for mode, share in SHARES.items():
        for source in SOURCES:
            for name, icc, rate in VARIANTS:
                got = _cell(source, pool, rate=rate * share, icc=icc, revert=mode == "champion", reps=reps,
                            seed=seed)
                cells.append({"mode": mode, "source": source, "variant": name, "raw_rate": rate,
                              "rate": round(rate * share, 3), "icc": icc, **got})
    rungs = [worst(cells, e, z) for e in E_LADDER for z in Z_LADDER]
    pick = first_pass(lambda e, z: next(r["passes"] for r in rungs if (r["kill_e"], r["kill_z"]) == (e, z)))
    return {"spec": "geo-v1 kill/revert union false-alarm sim on the capped harm stream (quant rulings 2026-12-11, "
                    "S6 Q1, S7)", "label_blind": True,
            "k": 0, "reps": reps, "seed": seed, "days": DAYS, "horizon": HORIZON, "harm_cap": HARM_CAP,
            "days_min": DAYS_MIN, "kill_n": LOOP.kill_n, "revert_min_n": LOOP.revert_min_n,
            "kill_delta": LOOP.kill_delta, "e_ladder": list(E_LADDER), "z_ladder": list(Z_LADDER), "fa_max": FA_MAX,
            "variants": [list(v) for v in VARIANTS], "shares": SHARES, "cells": cells, "rungs": rungs,
            "kill_e": None if pick is None else pick[0], "kill_z": None if pick is None else pick[1]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True, help="where the deterministic sim log is written")
    ap.add_argument("--reps", type=int, default=REPS)
    a = ap.parse_args(argv)
    got = run(a.reps)
    text = json.dumps(got, indent=1, sort_keys=True) + "\n"
    a.log.parent.mkdir(parents=True, exist_ok=True)
    a.log.write_text(text)
    for r in got["rungs"]:
        print(f"KILL_E {r['kill_e']:4g} KILL_Z {r['kill_z']:4g}: worst CP upper {r['worst_cp_upper']:.4f} "
              f"({r['worst_cell']}) {'PASS' if r['passes'] else 'fail'}")
    print(f"kill_e: {got['kill_e']}  kill_z: {got['kill_z']}  log {a.log} "
          f"sha256 {hashlib.sha256(text.encode()).hexdigest()}")
    return 0 if got["kill_z"] is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
