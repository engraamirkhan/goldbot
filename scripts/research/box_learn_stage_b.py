"""box-learn-v1 Stage B: fit and read (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen 4e7a3261, errata to
767aabfe; sections B1-B5, B7). Mac CPU, zero spend; reads the Stage A outputs under ~/tmp/box-learn/stage-a.

    # timing smoke (no OOF statistic is computed or printed; real labels are scored only after a shuffle)
    uv run python scripts/research/box_learn_stage_b.py smoke --tfs 4h
    # the booked read, ONCE (K trials 3474-3480 on the registry of record; books box_learn_v1/model and /rules)
    uv run python scripts/research/box_learn_stage_b.py read --registry state/research_registry.jsonl \
        --ledger state/window_reads.jsonl

`smoke` times every step of the read on one T: loading and the decision mask, the leak legs (shuffle on shuffled
labels, planted on shuffled labels, truncation), the data legs (fill leg, a few prefix-truncation events, the upstream
PIT tests), the LightGBM and NN walk-forwards with stability selection, the seed gate (computed, not printed) and the
scoring path run on SHUFFLED outcomes. It prints timings only. When features_<tf>.parquet is missing a seeded stub
stands in (timing only) and the output says so.

`read` is the booked learn read: K checked on the registry, the read key booked once in the ledger, the leak suite
binding, then the walk-forward, the seed gate, the per-cell verdicts and the combination read under its own key.
test_old and confirm are never read here (`box_learn_model.evaluator_read` is the evaluator's, never called).
Outputs stay under ~/tmp (market-derived rows never enter the repository, ADR 0048).
"""
from __future__ import annotations

import argparse
import dataclasses
import functools
import json
import multiprocessing as mp
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data.release import read_bar_files  # noqa: E402
from goldbot.data.timeutil import utc_index  # noqa: E402
from goldbot.research import arms as A  # noqa: E402
from goldbot.research import box_learn_candidates as BC  # noqa: E402
from goldbot.research import box_learn_features as BF  # noqa: E402
from goldbot.research import box_learn_labels as BL  # noqa: E402
from goldbot.research import box_learn_model as BM  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

STAGE_A = Path.home() / "tmp" / "box-learn" / "stage-a"
OUT = Path.home() / "tmp" / "box-learn" / "stage-b"
BARS = Path.home() / "myproject" / "goldbot" / "raw"
WINDOWS = ("learn_old", "learn")
PREFIX_WORKERS = 8
WARMUP_DAYS = 560                                   # = box_learn_stage_a.WARMUP_DAYS
UPSTREAM = ("tests/test_box_learn.py", "tests/test_box_learn_features.py", "tests/test_key_levels.py")
LEVEL_COLS = ("level", "box_top", "box_bottom", "box_height", "box_tops", "box_bots", "atr_t", "d_t_dist", "next_box",
              "htf_tops", "htf_bots", "swing_hi", "swing_lo", "kz_price", "kz_lo", "kz_hi", "kz_strength_pct",
              "kz_role")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def features_for(win_dir: Path, tf: str, cands: pd.DataFrame, stub: bool) -> tuple[pd.DataFrame, bool]:
    p = win_dir / f"features_{tf}.parquet"
    if p.exists() and not stub:
        return pd.read_parquet(p), False
    rng = np.random.default_rng(abs(hash((win_dir.name, tf))) % 2**32)
    f = pd.DataFrame(rng.normal(size=(len(cands), len(BF.POOL))), columns=list(BF.POOL))
    lad = BF.ladder(tf)
    for k, r in enumerate(lad):
        if r is None:
            f[[c for c in BF.POOL if c.endswith(f"_k{k}")]] = np.nan
    f.insert(0, "event_id", cands["event_id"].to_numpy())
    return f, True


def load(stage_a: Path, tfs: list[str], spec: BL.LabelSpec, stub: bool, *, c5_required: bool
         ) -> tuple[BM.Inputs, BM.Outcomes, dict[str, Any]]:
    failed = BM.c5_failed(BM.C5_RESULT, required=c5_required)      # quant ruling 3: D columns failing C5 NaN at every T
    parts: list[tuple[BM.Inputs, BM.Outcomes]] = []
    info: dict[str, Any] = {}
    for w in WINDOWS:
        d = stage_a / w
        feats, stubbed = {}, False
        for tf in tfs:
            c = pd.read_parquet(d / f"candidates_{tf}.parquet", columns=["event_id"])
            f, s = features_for(d, tf, c, stub)
            feats[tf] = BM.apply_c5(f, failed)
            stubbed |= s
        inp, out, i = BM.load_window(d, tfs, feats, spec)
        info[w] = {**i, "features_stub": stubbed,
                   "label_hash": json.loads((d / "manifest.json").read_text())["label_hash"]}
        parts.append((inp, out))
    inp, out = BM.concat(parts)
    inp = dataclasses.replace(inp, excluded=tuple(failed))          # quant pre-read fix 1: C5 columns never selected
    hashes = {v["label_hash"] for v in info.values()}
    if len(hashes) != 1:
        raise SystemExit(f"REFUSED: the windows carry different label hashes {sorted(hashes)}")
    info["label_hash"] = hashes.pop()
    info["c5_failed"] = list(failed)
    info["read_hash"] = f"{info['label_hash']}|c5:{','.join(failed)}"      # the C5 list is part of what is read
    return inp, out, info


def fill_leg(stage_a: Path, tfs: list[str], spec: BL.LabelSpec) -> dict[str, Any]:
    res = {}
    for w in WINDOWS:
        d = stage_a / w
        cands = pd.concat([pd.read_parquet(d / f"candidates_{tf}.parquet",
                                           columns=["event_id", "tf", "side", "decision_utc"]) for tf in tfs])
        ent = pd.read_parquet(d / "entries.parquet")
        ent = ent[ent["tf"].isin(tfs)]
        rows = pd.read_parquet(d / "rows_1m.parquet")
        res[w] = BM.fill_leg(cands, ent, rows, spec,
                             delay_s=lambda tf, dec: A.send_delay_s(f"BXL{tf}", tf, dec))
    return {"ok": all(r["ok"] for r in res.values()), **res}


def prefix_leg(stage_a: Path, tfs: list[str], n: int, seed: int, bars_dir: Path) -> dict[str, Any]:
    """Per-event prefix truncation (section B4: `n` seeded events per T over both fit windows) of the decision-time
    levels (boxes, htf boxes, swings, key zones, D_T): rebuilt from the minutes cut at each decision, bit-identical.
    The POOL features' own prefix leg is tests/test_box_learn_features.py (run in `upstream`)."""
    res: dict[str, Any] = {}
    rng = np.random.default_rng(seed)
    for tf in tfs:
        sizes = {w: len(pd.read_parquet(stage_a / w / f"candidates_{tf}.parquet", columns=["event_id"]))
                 for w in WINDOWS}
        pick_all = np.sort(rng.choice(sum(sizes.values()), size=min(n, sum(sizes.values())), replace=False))
        off = 0
        for w in WINDOWS:
            mine = pick_all[(pick_all >= off) & (pick_all < off + sizes[w])] - off
            off += sizes[w]
            if not len(mine):
                continue
            lo, hi = WN.bounds(w)
            b = read_bar_files(bars_dir, max(2003, (lo - pd.Timedelta(days=WARMUP_DAYS)).year),
                               (hi - pd.Timedelta(1, "ns")).year)
            ts, bv = utc_index(b["ts_utc"]), utc_index(b["visible_at"])
            bars = b.loc[np.asarray((ts >= lo - pd.Timedelta(days=WARMUP_DAYS)) & (bv <= hi))].reset_index(drop=True)
            c = pd.read_parquet(stage_a / w / f"candidates_{tf}.parquet").set_index("event_id")
            full = c.iloc[mine][[k for k in LEVEL_COLS if k in c.columns]]
            vis = utc_index(bars["visible_at"])
            log(f"prefix leg {w}/{tf}: {len(mine)} events")
            res[f"{w}/{tf}"] = BM.prefix_leg(full, functools.partial(_rebuild, c, tf, vis, bars, list(full.columns)))
    return {"ok": all(v["ok"] for v in res.values()), **res}


def _rebuild(c: pd.DataFrame, tf: str, vis: pd.DatetimeIndex, bars: pd.DataFrame, cols: list[str],
             ids: Sequence[Any]) -> pd.DataFrame:
    """The candidates of `ids` rebuilt from the minutes visible by each decision (every later minute cut), one forked
    worker per share of the ids (about 10 s an event)."""
    ids, k = list(ids), min(PREFIX_WORKERS, len(ids))
    if k <= 1:
        return _rebuild_some(c, tf, vis, bars, cols, ids)
    global _SHARED
    _SHARED = (c, tf, vis, bars, cols)                             # inherited by the fork, never pickled
    with mp.get_context("fork").Pool(k) as pool:
        return pd.concat(pool.map(_rebuild_share, [ids[j::k] for j in range(k)]))


_SHARED: tuple[Any, ...] = ()


def _rebuild_share(ids: list[Any]) -> pd.DataFrame:
    c, tf, vis, bars, cols = _SHARED
    return _rebuild_some(c, tf, vis, bars, cols, ids)


def _rebuild_some(c: pd.DataFrame, tf: str, vis: pd.DatetimeIndex, bars: pd.DataFrame, cols: list[str],
                  ids: Sequence[Any]) -> pd.DataFrame:
    rows = []
    for i in ids:
        dec = pd.Timestamp(c.loc[i, "decision_utc"])
        cut = bars.loc[np.asarray(vis <= dec)]
        got = BC.build_candidates(cut, tf, dec, dec + pd.Timedelta(1, "ns"), as_of=dec).set_index("event_id")
        rows.append(got.reindex([i]))
    return pd.concat(rows)[cols]


def upstream() -> dict[str, Any]:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly", *UPSTREAM], cwd=ROOT,
                       capture_output=True, text=True)
    return {"ok": p.returncode == 0, "tail": p.stdout.strip().splitlines()[-1:] if p.stdout else []}


def smoke(a: argparse.Namespace) -> int:
    tfs = [t for t in a.tfs.split(",") if t]
    spec, ms = BL.LabelSpec(), BM.FROZEN
    timing: dict[str, float] = {}

    def tick(name: str, t0: float) -> None:
        timing[name] = round(time.perf_counter() - t0, 1)
        log(f"{name}: {timing[name]} s")
    t0 = time.perf_counter()
    inp, out, info = load(a.stage_a, tfs, spec, a.stub_features, c5_required=False)
    tick("load_and_mask_s", t0)
    BM.assert_fit_windows(inp.events)
    # timing only: real labels are never scored here; the scoring path runs on a shuffled copy
    rng = np.random.default_rng(1)
    shuf = out.permuted(rng.permutation(out.n))
    t0 = time.perf_counter()
    if not a.skip_main:
        BM.stability_select(inp.take(np.flatnonzero(BM.train_mask(inp.events, 2017, ms.embargo_days))),
                            shuf.take(np.flatnonzero(BM.train_mask(inp.events, 2017, ms.embargo_days))), ms,
                            seed=1, threads=a.threads)
        tick("stability_selection_one_fold_s", t0)
    t0 = time.perf_counter()
    years = (max(ms.oof_years),) if a.skip_main else None      # --skip-main: one LightGBM fold (shap timing only)
    gbm = BM.walk_forward(inp, out, ms, "lightgbm", years=years, threads=a.threads, keep_train=True, log=log)
    tick("lightgbm_walk_forward_s" if not a.skip_main else "lightgbm_one_fold_s", t0)
    t0 = time.perf_counter()
    nn = BM.walk_forward(inp, out, ms, "nn", threads=a.threads, keep_train=True, log=log)
    tick("nn_walk_forward_5_seeds_s", t0)
    t0 = time.perf_counter()
    BM.seed_gate(nn, ms)                                       # computed, not printed (label-free)
    tick("seed_gate_s", t0)
    # expanding folds: 2014-16 OOF rows train later folds; the last OOF year must never have been read
    last = np.concatenate([d.frame.loc[d.frame["year"] == max(ms.oof_years), "idx"].to_numpy(int) for d in (gbm, nn)])
    if out.touched[last].any():
        raise SystemExit("REFUSED: a walk-forward touched an OOF outcome of the last fold")
    t0 = time.perf_counter()
    gv = BM.gbm_values_of(gbm, inp, shuf)
    BM.score(gbm, inp, shuf, ms, seed_read=None, k_eff=7000)
    BM.score(nn, inp, shuf, ms, seed_read=BM.seed_gate(nn, ms), gbm_values=gv, k_eff=7000)
    tick("score_on_shuffled_s", t0)
    t0 = time.perf_counter()
    BM.discover_rules(gbm, inp, shuf, ms)
    tick("rules_surrogate_s", t0)
    if not a.skip_h:
        t0 = time.perf_counter()
        BM.interaction_report(gbm, inp, ms, a.threads)
        BM.interaction_report(nn, inp, ms, a.threads)
        tick("shap_and_friedman_h_s", t0)
    t0 = time.perf_counter()
    BM.shuffle_leg(inp, out, ms, "lightgbm", threads=a.threads)
    tick("leak_shuffle_lightgbm_s", t0)
    t0 = time.perf_counter()
    BM.planted_leg(inp, shuf, ms, "lightgbm", threads=a.threads)
    tick("leak_planted_lightgbm_on_shuffled_s", t0)
    t0 = time.perf_counter()
    BM.truncation_leg(inp, out, ms, "lightgbm", years=(2017,), threads=a.threads)
    tick("leak_truncation_lightgbm_one_fold_s", t0)
    t0 = time.perf_counter()
    BM.shuffle_leg(inp, out, ms, "nn", threads=a.threads)
    tick("leak_shuffle_nn_1_seed_s", t0)
    t0 = time.perf_counter()
    fill_leg(a.stage_a, tfs, spec)
    tick("leak_fill_s", t0)
    t0 = time.perf_counter()
    prefix_leg(a.stage_a, tfs, a.prefix_n, ms.boot_seed, a.bars_dir)
    tick(f"leak_prefix_{a.prefix_n}_events_per_window_s", t0)
    t0 = time.perf_counter()
    upstream()
    tick("upstream_tests_s", t0)
    res = {"mode": "smoke", "tfs": tfs, "events": int(len(inp.events)), "features_stub": any(
        v.get("features_stub") for v in info.values() if isinstance(v, dict)), "timing_s": timing,
        "threads": a.threads}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"smoke-{'-'.join(tfs)}.json").write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps(res, indent=2, default=str))
    return 0


def legs(a: argparse.Namespace) -> int:
    """The prefix leg alone, at the read's own seed and size: no label, no booking."""
    p = prefix_leg(a.stage_a, list(BM.PRIMARY_TFS), a.prefix_n, BM.FROZEN.boot_seed, a.bars_dir)
    print(json.dumps(p, indent=2, default=str))
    return 0 if p["ok"] else 1


def read(a: argparse.Namespace) -> int:
    tfs = list(BM.PRIMARY_TFS)
    spec, ms = BL.LabelSpec(), BM.FROZEN
    rows = [json.loads(x) for x in Path(a.registry).read_text().splitlines() if x.strip()]
    BM.require_k_booked(rows, tfs)
    BM.require_k_booked(rows, ("all",), ("rules",))          # the combination read's K row
    from goldbot.research.registry import n_trials_effective
    k_eff = n_trials_effective(rows)
    log("read: loading the pooled fit windows")
    inp, out, info = load(a.stage_a, tfs, spec, False, c5_required=True)      # refused without the C5 result
    if any(v.get("features_stub") for v in info.values() if isinstance(v, dict)):
        raise SystemExit("REFUSED: a features file is missing; the read never runs on a stub")
    data = BM.DataLegs(fill_ok=False, prefix_ok=False, upstream_ok=False)
    log("read: fill leg")
    f = fill_leg(a.stage_a, tfs, spec)
    log(f"read: prefix leg ({a.prefix_n} events per T)")
    p = prefix_leg(a.stage_a, tfs, a.prefix_n, ms.boot_seed, a.bars_dir)
    log("read: upstream PIT tests")
    u = upstream()
    data = BM.DataLegs(fill_ok=f["ok"], prefix_ok=p["ok"], upstream_ok=u["ok"],
                       detail={"fill": f, "prefix": p, "upstream": u})
    if not (data.fill_ok and data.prefix_ok and data.upstream_ok):      # nothing booked: the look is not spent
        raise SystemExit(f"REFUSED before booking: a data leg failed: {data.model_dump()}")
    log("read: booking the read key")
    key = BM.read_key(inp, ms, family=BM.FAMILY_MODEL, window="learn", label_hash=info["read_hash"])
    WN.record_read_once(a.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key}, resume_key=key)
    hr, gbm, nn = BM.history_read(inp, out, ms, registry_rows=rows, ledger=a.ledger, booked_read=key,
                                  label_hash=info["read_hash"], k_eff=k_eff, data_legs=data, threads=a.threads,
                                  log=log)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "history_read.json").write_text(hr.model_dump_json(indent=2))
    rkey = BM.read_key(inp, ms, family=BM.FAMILY_RULES, window="learn", label_hash=info["read_hash"])
    WN.record_read_once(a.ledger, BM.FAMILY_RULES, "learn", ref={"read_key": rkey}, resume_key=rkey)
    # per T: the NN's actions where its seed gate passed, LightGBM's where the NN is UNSTABLE (section B3)
    stable = {tf for tf, ok in hr.seed_gate.passed.items() if ok}
    r_nn = BM.rules_read(nn, inp, out, ms, ledger=a.ledger, booked_read=rkey, label_hash=info["read_hash"])
    r_gb = BM.discover_rules(gbm, inp, out, ms)
    merged = [r for r in r_nn.rules if r.tf in stable] + [r for r in r_gb.rules if r.tf not in stable]
    merged.sort(key=lambda r: -(r.train_net_r if r.train_net_r is not None else -np.inf))
    rules = BM.RuleRead(source=f"nn:{sorted(stable)} lightgbm:{sorted(set(tfs) - stable)}",
                        rules=tuple(merged[:ms.rule_cap]))
    aids = BM.interaction_report(gbm, inp, ms, a.threads)          # shap TreeExplainer, 2,000 training rows (B7)
    rules = rules.model_copy(update={"shap_main": aids.get("shap_main", {}),
                                     "shap_interaction": aids.get("shap_interaction", {})})
    (a.out / "rules_read.json").write_text(rules.model_dump_json(indent=2))
    winners = {tf: w for tf, w in hr.winners.items() if w}
    if winners:                                                    # test_old opens only after a learn PASS (B6)
        WN.record_learn_pass(a.ledger, BM.FAMILY_MODEL, read_key=key, cells=winners)
        WN.record_learn_pass(a.ledger, BM.FAMILY_RULES, read_key=rkey, cells=winners)
    log(f"wrote {a.out}/history_read.json and rules_read.json")
    # after the read, not part of it: Friedman H (NN, 2,000 rows), descriptive only
    try:
        h = BM.interaction_report(nn, inp, ms, a.threads)
        (a.out / "friedman_h.json").write_text(json.dumps(h, indent=2, default=str))
    except Exception as exc:                                       # never touches the read's outputs
        log(f"Friedman H (descriptive) failed: {exc!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("smoke", "legs", "read"):
        s = sub.add_parser(name)
        s.add_argument("--stage-a", type=Path, default=STAGE_A)
        s.add_argument("--out", type=Path, default=OUT)
        s.add_argument("--bars-dir", type=Path, default=BARS)
        s.add_argument("--threads", type=int, default=8)
        s.add_argument("--prefix-n", type=int, default=3 if name == "smoke" else 500)
        if name == "smoke":
            s.add_argument("--tfs", default="4h")
            s.add_argument("--stub-features", action="store_true")
            s.add_argument("--skip-main", action="store_true", help="one LightGBM fold only (main steps timed already)")
            s.add_argument("--skip-h", action="store_true", help="skip the Friedman H timing")
        elif name == "read":
            s.add_argument("--registry", type=Path, required=True)
            s.add_argument("--ledger", type=Path, required=True)
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)          # type: ignore[union-attr]  # progress visible under `> log`
    sys.stderr.reconfigure(line_buffering=True)          # type: ignore[union-attr]
    a.out = a.out.expanduser().resolve()
    if ROOT in a.out.parents or a.out == ROOT:
        raise SystemExit("REFUSED: --out inside the repository (ADR 0048)")
    return {"smoke": smoke, "legs": legs, "read": read}[a.mode](a)


if __name__ == "__main__":
    raise SystemExit(main())
