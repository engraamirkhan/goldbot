"""Time the geo-v1 nightly label backlog and the weekly refit on synthetic, brain-sized data (SRE review 2026-12-11
MEDIUM 4): wall time and peak RSS of each, so a slot or memory regression shows before it reaches the 2-vCPU brain.

    python scripts/research/geo_bench.py                       # both phases, brain-sized defaults
    python scripts/research/geo_bench.py --candidates 300 --bars 5000 --history-per-year 300    # a quick run

* label: `geo_demo.label_day` over a backlog of `--candidates` r2-labelled demo candidates on one account (all eight
  templates each) and `--bars` 1m minutes, in a fresh aux DB (the 23:35 job after a long outage);
* refit: `geo_loop.refit` (the Sunday job, every head fitted from scratch at the frozen GeoSpec) on `--history-per-year`
  x 8 learn years of history rows and `--candidates` demo rows, x 8 templates in the design. Its gate is not booked, so
  it fits and holds (the fit is the cost; promotion is not).

Each phase runs in its own process so its peak RSS (`resource.getrusage` of that process) is its own. Synthetic rows only:
nothing real is read, nothing outside a temporary directory is written, no registry row and no K.
"""
from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DAY0 = pd.Timestamp("2026-11-16 00:00", tz="UTC")      # a Monday after NOMINAL_FROM
NOW = pd.Timestamp("2026-12-27 15:30", tz="UTC")       # a Sunday refit after the 50k minutes


def _peak_mb(who: int) -> float:
    """Peak RSS in MB (`ru_maxrss` is bytes on macOS, KiB on Linux)."""
    peak = resource.getrusage(who).ru_maxrss
    return peak / 2**20 if sys.platform == "darwin" else peak / 2**10


def _bars(n: int, seed: int) -> pd.DataFrame:
    """`n` 1m minutes from DAY0 (weekends kept: the labeller only slices by time), a random walk with a 0.2 spread."""
    rng = np.random.default_rng(seed)
    mid = 2600.0 + np.cumsum(rng.normal(0, 0.25, n))
    rng_hl = np.abs(rng.normal(0, 0.3, n))
    ts = DAY0 + pd.to_timedelta(np.arange(n), unit="min")
    out: dict[str, Any] = {"ts_utc": ts}
    for side, off in (("bid", -0.1), ("ask", 0.1)):
        out |= {f"{side}_open": mid + off, f"{side}_high": mid + rng_hl + off, f"{side}_low": mid - rng_hl + off,
                f"{side}_close": mid + off}
    return pd.DataFrame(out)


def _seed_candidates(db: Any, n: int, bars: pd.DataFrame, seed: int) -> None:
    """`n` r2-labelled candidates spread over the minutes, each with an ok engine_read-2 snapshot carrying atr14_pct."""
    from goldbot.research import exploration_data as ex
    rng = np.random.default_rng(seed)
    span = len(bars) - 120
    at = np.sort(rng.integers(0, span, n))
    for i, k in enumerate(at):
        dec = pd.Timestamp(bars["ts_utc"].iloc[int(k)])
        cid = f"bench-{i}"
        entry = float(bars["ask_open"].iloc[int(k)])
        ex.record_candidate(db, candidate_id=cid, account_id="bench", broker="icm", arm_id="Z9D", family="scalp",
                            style="scalp", tf="5m", side=int(rng.choice([-1, 1])), decision_utc=dec, stop_dist=4.5,
                            target_dist=6.75, max_hold_s=3600, taken=bool(i % 3 == 0), mu=0.5, branch="random",
                            u=0.9)
        sha = f"v-{cid}"
        with db.write() as conn:
            conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                         "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                         "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, 0.1, 0.1, 'time', ?, ?, 0, 0, 'v', 1, 1)",
                         (cid, int((dec + pd.Timedelta(hours=1)).value), entry, entry))
            conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                         "recorded_ns) VALUES (?, 'f', 1, ?, 0)", (sha, json.dumps({"atr14_pct": 0.0017})))
            conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                         "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, recorded_ns, read_rule) VALUES "
                         "(?, 'ok', ?, ?, ?, ?, 'written', 0, 1, 'engine_read-2')",
                         (cid, sha, int(dec.value), int(dec.value), int(dec.value)))


def phase_label(n: int, n_bars: int, seed: int) -> dict[str, Any]:
    from goldbot.db.connection import Database
    from goldbot.research import geo_demo as D
    with tempfile.TemporaryDirectory() as tmp:
        db = Database.open(Path(tmp), "aux")
        bars = _bars(n_bars, seed)
        _seed_candidates(db, n, bars, seed)
        cutoff = pd.Timestamp(bars["ts_utc"].iloc[-1]) + pd.Timedelta(hours=1)
        t0 = time.perf_counter()
        got = D.label_day(db, lambda a, b: bars, cutoff=cutoff, brokers=("icm",))
        wall = time.perf_counter() - t0
    return {"phase": "label", "candidates": n, "bars": n_bars, "wall_s": round(wall, 2),
            "labelled": got["labelled"], "no_path": got["no_path"]}


def _rows(per_year: int, years: range, seed: int) -> pd.DataFrame:
    """Learn-window candidates in the history rows' shape: every frozen FEATURE, eight template nets."""
    from goldbot.research import geo_labels as GL
    from goldbot.research import self_retrain as sr
    rng = np.random.default_rng(seed)
    frames = []
    for y in years:
        days = pd.bdate_range(f"{y}-01-05", f"{y}-12-15", tz="UTC")
        dec = days[np.sort(rng.integers(0, len(days), per_year))] + pd.Timedelta(hours=10)
        n = len(dec)
        f = pd.DataFrame(rng.normal(0, 1, (n, len(sr.FEATURES))), columns=list(sr.FEATURES))
        f["decision_utc"] = dec
        f["candidate_id"] = [f"{y}-{i}" for i in range(n)]
        f["side"] = rng.choice([-1, 1], n)
        f["arm"] = rng.choice(["Z9D", "Z10D", "Z5P", "Z3D", "RBR15"], n)
        f["tf"] = "5m"
        f["max_hold_s"] = 3600
        f["horizon_end_utc"] = dec + pd.Timedelta(seconds=3660)
        f["entry_price"] = 1500.0
        f["stop_dist"] = 2.0
        f["target_dist"] = 4.0
        f["atr14_pct"] = 0.5 * 2.0 / 1500.0
        x = f["adx14"].to_numpy()
        net = np.empty((n, len(GL.NET_COLS)))
        net[:, 0] = -0.04
        for j in range(1, len(GL.NET_COLS)):
            net[:, j] = -0.05 + 0.3 * (x if j <= 4 else -x)
        f[GL.NET_COLS] = net + rng.normal(0, 0.5, net.shape)
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def phase_refit(n_demo: int, per_year: int, seed: int) -> dict[str, Any]:
    from goldbot.data.timeutil import epoch_ns
    from goldbot.db.connection import Database
    from goldbot.research import geo_labels as GL
    from goldbot.research import geo_loop as gl
    from goldbot.research import geo_train as GT
    from goldbot.research import geo_v1 as G
    hist = _rows(per_year, range(2010, 2018), seed)
    hist = hist.assign(family="scalp", decided_ns=epoch_ns(pd.DatetimeIndex(hist["decision_utc"])))
    demo = _rows(n_demo, range(2026, 2027), seed + 1)
    dec = pd.DatetimeIndex(np.linspace(DAY0.value, (NOW - pd.Timedelta(days=1)).value, len(demo)).astype("int64"),
                           tz="UTC")
    demo = demo.assign(decision_utc=dec, horizon_end_utc=dec + pd.Timedelta(seconds=3660), decided_ns=epoch_ns(dec),
                       read_rule="engine_read-2", family="scalp", taken=np.arange(len(demo)) % 3 == 0)
    demo = demo.assign(closed_ns=demo["decided_ns"] + 3_600_000_000_000, arm_id=demo["arm"])
    booked = [{"trial": 1, "config_hash": "bench", "status": "booked",
               "config": {"spec": G.SPEC_VERSION, "spec_sha": G.spec_sha(G.SPEC)}}]
    trainer = GT.V1Trainer(market=G.market_columns(hist), k_refs="1", registry_rows=booked)
    probe = hist[pd.DatetimeIndex(hist["decision_utc"]).year == 2017].head(2_000).reset_index(drop=True)
    with tempfile.TemporaryDirectory() as tmp:
        db = Database.open(Path(tmp), "aux")
        t0 = time.perf_counter()
        run = gl.refit(db, demo=demo, history=hist, probe=probe, trainer=trainer, now=NOW, seed=G.SPEC.seed,
                       code_sha="bench", registry_rows=booked, history_trial=booked[0], prequential=None,
                       booked_loop_sha=gl.loop_sha(), read_ledger=Path(tmp) / "reads.jsonl", booked_read_key="bench",
                       booked_spec_sha=G.spec_sha(G.SPEC))
        wall = time.perf_counter() - t0
    return {"phase": "refit", "history_rows": len(hist), "demo_rows": len(demo),
            "design_rows": (len(hist) + len(demo)) * len(GL.TEMPLATES), "wall_s": round(wall, 2),
            "rows_in": run.rows_in, "trees": run.trees_added, "status": run.status}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", type=int, default=3_000, help="demo candidates (label backlog and refit demo)")
    ap.add_argument("--bars", type=int, default=50_000, help="1m minutes the label backlog replays on")
    ap.add_argument("--history-per-year", type=int, default=3_000, help="history rows per learn year (8 years)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--phase", choices=("label", "refit"), help=argparse.SUPPRESS)      # one phase, in a child
    a = ap.parse_args(argv)
    if a.phase is not None:
        got = phase_label(a.candidates, a.bars, a.seed) if a.phase == "label" else \
            phase_refit(a.candidates, a.history_per_year, a.seed)
        print(json.dumps(got | {"peak_rss_mb": round(_peak_mb(resource.RUSAGE_SELF), 1)}))
        return 0
    common = ["--candidates", str(a.candidates), "--bars", str(a.bars), "--history-per-year",
              str(a.history_per_year), "--seed", str(a.seed)]
    for phase in ("label", "refit"):
        out = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--phase", phase, *common],
                             capture_output=True, text=True, check=False)
        if out.returncode != 0:
            print(out.stderr, file=sys.stderr)
            return out.returncode
        print(out.stdout.strip().splitlines()[-1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
