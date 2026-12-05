"""dp-v1 E1 / S1 heads trainer (goldbot/research/dp_v1_train.py; card docs/research/prereg-2026-11-29-deep-policy.md
rev 2 and its 2026-12-01 erratum, §3, §4 steps 2c and 7, §5, §10; ADR 0113 C1). Mac only; never on the brain.

    python scripts/research/dp_v1_train.py capacity --rows ~/tmp/hr-counts-1129/learn/rows_learn.parquet \\
        --raw ~/myproject/goldbot/raw --tiers <r11-v2.1 tiers csv>                  # label-free, no K
    python scripts/research/dp_v1_train.py fit --k-booked <E1 ts|hash>,<S1 ts|hash> --registry <brain registry> \\
        --fit-dir ~/tmp/seq1-emb-v3 --expected-sha <rows_native sha256> --volmatch <record> --tiers <csv>

`capacity` (erratum F1a; 0 K, label-blind): reads only CAPACITY_COLUMNS of --rows (timestamps, session day, arm, tf,
the decision quote), so no label column is ever loaded, and drops any label_*/gross column again; keeps the sr-v4 arms
at their native tf, drops (optionally) the r11 C/F/P tier months and unquoted decisions as sr-v4's `arm_rows` does,
marks the candidates whose three views are 64 valid bars (from --raw minutes; `--no-views` treats all as full), and
prints each fold's pooled training n_eff and Riley allowance and the erratum F1c column branch.

`fit`, in this order, and nothing is read before the step that guards it:
1. **K first** (§5, §10, erratum F4): --registry (required) is read and recorded (sha256, rows, latest ts); --k-booked
   must name, by ts or config hash, a booked trial row {"spec": "dp-v1", "head": "E1"} and one for "S1", family
   deep_policy_v1, with a budget_quarter and rule_ref the card, not withdrawn; else KNotBooked before any other file.
2. ADR 0113 C1: refused while a ci_local runs; at most 8 threads.
3. The fold encoders (`dp_v1_train.load_fold`): <fit-dir>/fold-<f>/ for every --folds entry, each proving the fold's
   cutoff (y-01-01 minus the 97.6 d embargo; v0 2018-01-01), the card's first seed and its shas.
4. sr-v4's rows on its one path (scripts/research/sr_v4_train.py `Inputs` + `arm_rows`: the pinned rows build, its
   provenance, parity order, the r11 C/F/P tier drop, decision quotes); every row sealed to learn 2010-17
   (`assert_learn`: 2018-01..2026-09 always raises; the holdout guard behind it).
5. Gold 1m minutes 2010-17 from --raw (`seq1_emb_v2.load_minutes`, which refuses a sealed year before reading),
   the three views per candidate, and PC1..PC4 from each fold's encoder + PCA where all views are 64 valid bars.
6. Per fold: the pooled design (cross-fitted sr-v4 offsets on training rows at seed 0, the full-training fit on test
   rows), the E1 / S1 ridge (λ 540, c_f columns each from the fold's own n_eff, erratum F1c; c_f < 1 refuses),
   recorded with `run_manifest.fit_and_record` (rebuildable).

Writes to --out (local, market-derived, never committed, ADR 0048): fold-<f>/heads.json (DpHeadsArtifact),
fold-<f>/oof.parquet (label-free OOF scores: ĝ_v4, ĝ, cost(x), keeps, σ̂, f), fold-<f>/fallback.parquet (test
candidates without full views: V4 only, label-free), fold-<f>/report.json (counts, n_eff, Riley, rows without full
views, clip audit, registry record, manifest id), manifests/<id>.json and data/ (the design files the manifests pin).
The §5 leak suite on dp scores and the §6 history read are separate steps.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
RAW = Path.home() / "myproject" / "goldbot" / "raw"
DEFAULT_ROWS = Path.home() / "tmp" / "hr-rows-1130"
DEFAULT_COUNT_ROWS = Path.home() / "tmp" / "hr-counts-1129" / "learn" / "rows_learn.parquet"
DEFAULT_FIT = Path.home() / "tmp" / "seq1-emb-v3"
DEFAULT_OUT = Path.home() / "tmp" / "dp-v1-heads"
LEARN_YEARS = list(range(2010, 2018))


def _script(name: str) -> ModuleType:
    """A sibling research script as a module (scripts/ is not a package), so its one code path is reused."""
    spec = importlib.util.spec_from_file_location(f"_dp_{name}", ROOT / "scripts" / "research" / f"{name}.py")
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load scripts/research/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def say(s: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {s}", file=sys.stderr, flush=True)


def _prep(raw: Path, tfs: set[str]) -> dict[str, Any]:
    from goldbot.research import seq1_emb_v2 as V
    minutes = V.load_minutes(V.GOLD, raw, LEARN_YEARS)
    return {tf: V.prepare(V.segment_bars(minutes, tf)) for tf in sorted(tfs | {"1h", "1d"})}


# ---------------------------------------------------------------------------------------------- capacity (label-free)
def capacity(a: argparse.Namespace) -> dict[str, Any]:
    import numpy as np
    import pandas as pd
    import pyarrow.parquet as pq

    from goldbot.data import holdout_guard
    from goldbot.research import dp_v1_train as DP
    from goldbot.research import sr_v4 as V4
    path = Path(a.rows).expanduser()
    cols = [c for c in pq.read_schema(path).names if c in DP.CAPACITY_COLUMNS]
    r = DP.label_free(pd.read_parquet(path, columns=cols))           # no label column is loaded, and none survives
    for col in ("decision_utc", "horizon_end_utc"):                   # the holdout is refused before any count
        holdout_guard.refuse(r[col], what=f"dp-v1 capacity {col}")
    if "arm" not in r.columns:
        r = r.rename(columns={"arm_id": "arm"})
    arms = tuple(x.strip() for x in a.arms.split(",") if x.strip()) if a.arms else V4.ARMS
    tiers = dict(_script("sr_v4_train")._tiers(Path(a.tiers), a.instrument)) if a.tiers else None
    prep = None if a.no_views else _prep(Path(a.raw), {V4.NATIVE_TF[x] for x in arms})
    rows: dict[str, pd.DataFrame] = {}
    full: dict[str, np.ndarray] = {}
    counts: dict[str, Any] = {}
    for arm in arms:
        g = r[(r["arm"] == arm) & (r["tf"] == V4.NATIVE_TF[arm])].copy()
        g["decision_utc"] = pd.to_datetime(g["decision_utc"], utc=True)
        g["horizon_end_utc"] = pd.to_datetime(g["horizon_end_utc"], utc=True)
        g = g.sort_values("decision_utc", kind="stable").reset_index(drop=True)
        c: dict[str, Any] = {"rows": len(g)}
        if tiers is not None:
            g, c["tiers"] = V4.drop_tiered(g, tiers)
        if "spread_dec_usd" in g.columns:
            q = np.isfinite(g["spread_dec_usd"].to_numpy(float))
            c["unquoted"] = int((~q).sum())
            g = g[q].reset_index(drop=True)
        if prep is None:
            f = np.ones(len(g), dtype=bool)
        else:
            f = np.zeros(len(g), dtype=bool)
            dec = pd.Series(g["decision_utc"])
            for lo in range(0, len(g), 20_000):
                f[lo:lo + 20_000] = DP.views(prep, V4.NATIVE_TF[arm], dec.iloc[lo:lo + 20_000].reset_index(drop=True))[1]
        c["kept"], c["full_views"] = len(g), int(f.sum())
        rows[arm], full[arm], counts[arm] = g, f, c
        say(f"{arm}: {c}")
    rep = DP.capacity(rows, full)
    rep.update({"rows_file": str(path), "rows_sha256": _sha(path), "columns_read": cols, "arms": list(arms),
                "tiers": a.tiers, "views": "none (all full)" if a.no_views else "64 valid bars, all three views",
                "per_arm": counts})
    print(json.dumps(rep, indent=1, default=str))
    return rep


def _sha(path: Path) -> str:
    from goldbot.research import run_manifest as RM
    return RM.file_sha256(path)


# ---------------------------------------------------------------------------------------------- fit
def fit(a: argparse.Namespace) -> None:
    from goldbot.research import dp_v1_train as DP
    registry, reg_rows = DP.read_registry(Path(a.registry))
    booked = DP.require_k_booked(a.k_booked, reg_rows)                        # K first: nothing read before
    say(f"K rows: {DP.k_refs(booked)} (registry {registry['sha256'][:12]}, {registry['rows']} rows)")
    if a.threads > 8:
        raise SystemExit("refused: at most 8 threads (ADR 0113 C1)")
    if _script("train_seq1_emb_v2").ci_local_running():
        raise SystemExit("refused: a ci_local run is in progress (ADR 0113 C1: never alongside a full ci_local)")
    folds = [f.strip() for f in a.folds.split(",") if f.strip()]
    encoders = {f: DP.load_fold(Path(a.fit_dir), f) for f in folds}           # cutoffs and shas proven first
    say("encoders: " + ", ".join(f"{f} {e.sha256[:12]}" for f, e in encoders.items()))

    import pandas as pd

    from goldbot.research import sr_v4 as V4
    v4t = _script("sr_v4_train")
    inp = v4t.Inputs(a)
    arms = tuple(x.strip() for x in a.arms.split(",") if x.strip()) if a.arms else V4.ARMS
    rows: dict[str, pd.DataFrame] = {}
    orders: dict[str, list[str]] = {}
    drops: dict[str, Any] = {}
    for arm in arms:
        r, order, tier_counts, unquoted = v4t.arm_rows(inp, arm, None)
        DP.assert_learn(r, what=f"dp-v1 {arm} rows")
        rows[arm], orders[arm] = r, list(order["order"])
        drops[arm] = {"tiers": tier_counts, "unquoted": unquoted, "rows": len(r)}
        say(f"{arm}: {len(r)} learn rows, v4 order {orders[arm]}")

    prep = _prep(Path(a.raw), {V4.NATIVE_TF[x] for x in arms})
    pcs: dict[str, dict[str, pd.DataFrame]] = {f: {} for f in folds}
    for arm, r in rows.items():
        dec = pd.Series(pd.to_datetime(r["decision_utc"], utc=True))
        ids = r["candidate_id"].astype(str).to_numpy()
        parts: dict[str, list[pd.DataFrame]] = {f: [] for f in folds}
        n_full = 0
        for lo in range(0, len(r), 20_000):
            X, full = DP.views(prep, V4.NATIVE_TF[arm], dec.iloc[lo:lo + 20_000].reset_index(drop=True))
            n_full += int(full.sum())
            for f, enc in encoders.items():
                parts[f].append(DP.pcs_frame(enc, X, full, ids[lo:lo + 20_000]))
        for f in folds:
            pcs[f][arm] = pd.concat(parts[f])
        drops[arm]["full_views"] = n_full
        say(f"{arm}: {n_full} of {len(r)} candidates with full views")

    out = Path(a.out).expanduser()
    # the control each fold is fitted against, for audit: the orders above and the sr-v4 parity report they came from
    v4 = {"orders": orders, "report_path": str(inp.parity_path), "report_sha256": _sha(Path(inp.parity_path))}
    for f in folds:
        d = DP.head_design(rows, orders, pcs[f], fold=None if f == "v0" else int(f), dc=inp.dc)
        enc = encoders[f]
        if enc.pca is None:                                     # load_fold always attaches it; never record without
            raise SystemExit(f"fold {f}: no PCA attached to the encoder")
        art, m = DP.record_heads(d, encoder_sha256=enc.sha256, pca_sha256=enc.pca.sha256, booked=booked,
                                 registry=registry, v4=v4, data_root=out / "data",
                                 data_version=a.data_version or f"hr-rows:{a.expected_sha}", root=out / "manifests",
                                 results={"n_train": len(d.train), "n_test": len(d.test), "rows": drops})
        fd = out / f"fold-{f}"
        fd.mkdir(parents=True, exist_ok=True)
        (fd / "heads.json").write_text(art.model_dump_json())
        if len(d.test):
            DP.score(art, d.test).to_parquet(fd / "oof.parquet", index=False)
            d.fallback.to_parquet(fd / "fallback.parquet", index=False)
        (fd / "report.json").write_text(json.dumps({**m.results, "manifest_id": m.manifest_id,
                                                    "heads_sha256": art.sha256, "artifact_sha256": m.artifact_sha256,
                                                    "k_rows": list(art.k_rows)}, indent=1, default=str))
        say(f"fold {f}: {len(d.train)} training rows, n_eff {art.n_eff:.0f}, Riley "
            f"{DP.riley_columns(art.n_eff):.2f}, heads {art.sha256[:12]}, manifest {m.manifest_id[:12]}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capacity", help="label-free: each fold's pooled training n_eff, Riley and the F1c branch")
    c.add_argument("--rows", default=str(DEFAULT_COUNT_ROWS), help="any rows parquet; only timestamps, session day, "
                   "arm, tf and the decision quote are read")
    c.add_argument("--raw", default=str(RAW), help="the raw dir holding xauusd_1m_dukascopy_<year>.parquet")
    c.add_argument("--no-views", action="store_true", help="treat every candidate as having full views")
    c.add_argument("--tiers", default=None, help="the r11-v2.1 tiers csv: drop C/F/P months as sr-v4 does")
    c.add_argument("--instrument", default="XAUUSD")
    c.add_argument("--arms", default=None)
    f = sub.add_parser("fit")
    f.add_argument("--k-booked", required=True, help="registry row timestamps or config hashes (comma-separated) of "
                   "the dp-v1:E1 and dp-v1:S1 trial rows the evaluator booked (card §5, §10; erratum F4)")
    f.add_argument("--registry", required=True, help="the brain trial registry JSONL (the local mirror is stale)")
    f.add_argument("--fit-dir", default=str(DEFAULT_FIT),
                   help="the seq1-emb-v3 fits (fold-<f>/ per fold; each needs a passing stability record)")
    f.add_argument("--folds", default="2014,2015,2016,2017,v0")
    f.add_argument("--raw", default=str(RAW), help="the raw dir holding xauusd_1m_dukascopy_<year>.parquet")
    f.add_argument("--rows-dir", default=str(DEFAULT_ROWS), help="the pinned history rows build sr-v4 reads")
    f.add_argument("--expected-sha", required=True, help="the rows_native.parquet sha256 sr-v4's fit pins")
    f.add_argument("--parity", default=None)
    f.add_argument("--volmatch", required=True, help="the rows lane's vol-match acceptance record")
    f.add_argument("--tiers", required=True, help="the r11-v2.1 tiers csv (feature_store.Tiers)")
    f.add_argument("--instrument", default="XAUUSD")
    f.add_argument("--broker", default=None, help="the rows loader's parity mask broker (default: sr-v4's)")
    f.add_argument("--arms", default=None)
    f.add_argument("--threads", type=int, default=8)
    f.add_argument("--data-version", default=None, help="default hr-rows:<expected-sha>")
    f.add_argument("--out", default=str(DEFAULT_OUT))
    a = ap.parse_args(argv)
    for v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[v] = str(min(getattr(a, "threads", 8), 8))
    if a.cmd == "capacity":
        capacity(a)
        return 0
    if a.broker is None:
        from goldbot.research.history_rows import PARITY_BROKERS
        a.broker = PARITY_BROKERS[0]
    fit(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
