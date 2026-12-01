"""dp-v1 E1 / S1 heads trainer (goldbot/research/dp_v1_train.py; card docs/research/prereg-2026-11-29-deep-policy.md
rev 2, §4 steps 2c and 7, §5, §10; ADR 0113 C1). Mac only; never on the brain.

    python scripts/research/dp_v1_train.py fit --k-booked <E1 ref>,<S1 ref> --fit-dir ~/tmp/seq1-emb-v2 \\
        --expected-sha <rows_native sha256> --volmatch <vol-match record> --tiers <r11-v2.1 tiers csv>

In this order, and nothing is read before the step that guards it:
1. **K first** (§5, §10): --k-booked must name a booked registry trial row {"spec": "dp-v1", "head": "E1"} and one
   for "S1", both with rule_ref the card, in --registry; otherwise KNotBooked before any other file is opened.
2. ADR 0113 C1: refused while a ci_local runs; at most 8 threads.
3. The fold encoders (`dp_v1_train.load_fold`): <fit-dir>/fold-<f>/ for every --folds entry, each proving the fold's
   cutoff (y-01-01 minus the 97.6 d embargo; v0 2018-01-01), the card's first seed and its shas.
4. sr-v4's rows on its one path (scripts/research/sr_v4_train.py `Inputs` + `arm_rows`: the pinned rows build, its
   provenance, parity order, the r11 C/F/P tier drop, decision quotes); every row sealed to learn 2010-17
   (`assert_learn`: 2018-01..2026-09 always raises; the holdout guard behind it).
5. Gold 1m minutes 2010-17 from --raw (`seq1_emb_v2.load_minutes`, which refuses a sealed year before reading),
   the three views per candidate, and PC1..PC4 from each fold's encoder + PCA where all views are 64 valid bars.
6. Per fold: the pooled design (cross-fitted sr-v4 offsets on training rows, the full-training fit on test rows),
   the E1 / S1 ridge (λ 540, 5 columns each), recorded with `run_manifest.fit_and_record` (rebuildable).

Writes to --out (local, market-derived, never committed, ADR 0048): fold-<f>/heads.json (DpHeadsArtifact),
fold-<f>/oof.parquet (label-free OOF scores: ĝ_v4, ĝ, cost(x), keeps, σ̂, f), fold-<f>/report.json (counts, n_eff,
Riley columns, rows without full views, the manifest id), manifests/<id>.json and data/ (the design files the
manifests pin). The §5 leak suite on dp scores and the §6 history read are separate steps.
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
DEFAULT_FIT = Path.home() / "tmp" / "seq1-emb-v2"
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


def _registry(path: Path) -> list[dict[str, Any]]:
    from goldbot.research import dp_v1_train as DP
    if not path.exists():
        raise DP.KNotBooked(f"dp-v1: registry {path} not found: the booked K rows cannot be checked (refused)")
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def say(s: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)


def fit(a: argparse.Namespace) -> None:
    from goldbot.research import dp_v1_train as DP
    booked = DP.require_k_booked(a.k_booked, _registry(Path(a.registry)))     # K first: nothing read before
    if a.threads > 8:
        raise SystemExit("refused: at most 8 threads (ADR 0113 C1)")
    if _script("train_seq1_emb_v2").ci_local_running():
        raise SystemExit("refused: a ci_local run is in progress (ADR 0113 C1: never alongside a full ci_local)")
    folds = [f.strip() for f in a.folds.split(",") if f.strip()]
    encoders = {f: DP.load_fold(Path(a.fit_dir), f) for f in folds}           # cutoffs and shas proven first
    say("encoders: " + ", ".join(f"{f} {e.sha256[:12]}" for f, e in encoders.items()))

    import pandas as pd

    from goldbot.research import seq1_emb_v2 as V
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

    minutes = V.load_minutes(V.GOLD, Path(a.raw), LEARN_YEARS)
    tfs = sorted({V4.NATIVE_TF[x] for x in arms} | {"1h", "1d"})
    prep = {tf: V.prepare(V.segment_bars(minutes, tf)) for tf in tfs}
    del minutes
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
    for f in folds:
        d = DP.head_design(rows, orders, pcs[f], fold=None if f == "v0" else int(f), dc=inp.dc)
        _, ne, deff = DP.weights(d.train)
        results = {"n_train": len(d.train), "n_test": len(d.test), "n_eff": ne, "design_effect": deff,
                   "riley_columns": DP.riley_columns(ne), "no_views": d.no_views}
        enc = encoders[f]
        if enc.pca is None:                                     # load_fold always attaches it; never record without
            raise SystemExit(f"fold {f}: no PCA attached to the encoder")
        art, m = DP.record_heads(d, encoder_sha256=enc.sha256, pca_sha256=enc.pca.sha256, booked=booked,
                                 data_root=out / "data", data_version=a.data_version or f"hr-rows:{a.expected_sha}",
                                 root=out / "manifests", results=results)
        fd = out / f"fold-{f}"
        fd.mkdir(parents=True, exist_ok=True)
        (fd / "heads.json").write_text(art.model_dump_json())
        if len(d.test):
            DP.score(art, d.test).to_parquet(fd / "oof.parquet", index=False)
        (fd / "report.json").write_text(json.dumps({**results, "manifest_id": m.manifest_id, "heads_sha256": art.sha256,
                                                    "artifact_sha256": m.artifact_sha256, "rows": drops,
                                                    "k_rows": list(art.k_rows),
                                                    "riley_ok": bool(DP.riley_columns(ne) >= DP.N_COLUMNS)},
                                                   indent=1, default=str))
        flag = "" if DP.riley_columns(ne) >= DP.N_COLUMNS else "  (Riley allowance below 5 columns: report it)"
        say(f"fold {f}: {len(d.train)} training rows, n_eff {ne:.0f}, Riley {DP.riley_columns(ne):.2f}, heads "
            f"{art.sha256[:12]}, manifest {m.manifest_id[:12]}{flag}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("--k-booked", required=True, help="registry row refs (trial numbers, config hashes or timestamps, "
                   "comma-separated) of the dp-v1:E1 and dp-v1:S1 trial rows the evaluator booked (card §5, §10)")
    f.add_argument("--registry", default=None, help="the trial registry JSONL (default: settings research.registry)")
    f.add_argument("--fit-dir", default=str(DEFAULT_FIT), help="the seq1-emb-v2 fits (fold-<f>/ per fold)")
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
        os.environ[v] = str(min(a.threads, 8))
    if a.registry is None:
        from goldbot.config import load_settings
        a.registry = str(ROOT / load_settings().research.registry)
    if a.broker is None:
        from goldbot.research.history_rows import PARITY_BROKERS
        a.broker = PARITY_BROKERS[0]
    {"fit": fit}[a.cmd](a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
