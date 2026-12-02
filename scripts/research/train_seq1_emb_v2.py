"""Fit dp-v1's shared encoder per fold: since the v3 amendment this trains `seq1-emb-v3` (2 dims per view;
`goldbot.research.seq1_emb_v3`) through seq1_emb_v2's machinery (card docs/research/prereg-2026-11-29-deep-policy.md
§2.1, §4 step 3; ADR 0113 C1). seq1-emb-v2's own fits ran from this file at code 4c92596f and failed their stability
bar (5-seed CKA 0.690); v2 is not refitted. Outcome-free: reads raw 1m minutes only, no label, no K.

    python scripts/research/train_seq1_emb_v2.py --dry-run                  # size the corpus, project the wall time
    python scripts/research/train_seq1_emb_v2.py --smoke                    # tiny slice end to end (+ leak checks)
    python scripts/research/train_seq1_emb_v2.py --record --folds v0        # stage 1: v0 and its stability gate
    python scripts/research/train_seq1_emb_v2.py --record --folds 2014,2015,2016,2017   # stage 2, after v0 passes

Folds: an OOF year y (2014..2017) fits its encoder and PCA on corpus windows deciding at or before
`seq1_emb_v2.fold_cutoff(y)` (y-01-01 minus the fold embargo), the card's first three seeds, and reports the pretext
loss in sample (fit and validation rows) against out of fold (windows wholly inside year y) beside the zero, fit-mean
and trailing-range baselines (out of fold is descriptive only, Q1 condition 6; it never gates). `v0` (the served
encoder) fits the whole corpus with all five seeds. The served encoder is always the first seed; the others feed the
stability gate only, never a selection.

The stability run gate (`seq1_emb_v3.stability`; the bars are that module's constants): seed counts are checked before
anything is built (v0 five, a fold three); v0's regenerated views[:20_000] must hash to STAB_SAMPLE_V0 before any fit;
the samples' shas go to <fold>/stability-sample.json before the first seed; after the fits, every bar is read on the
frozen and stride view samples BEFORE pca.json. A failure writes <fold>/stability-failed.json (bars, values, shas,
code sha) and exits: no pca.json, manifest.json or summary.json. A failure is terminal (amendment §4 kill rule): any
fold-*/stability-failed.json under --out refuses every later run, and nothing removes it. A recorded run reads the
100k pca_views draw only and never takes --max-epochs; a reused encoder file must carry this run's spec, and
stability-sample.json is never rewritten with other shas. v0-first staging: v0 runs first, and an OOF fold is
refused until <out>/fold-v0/summary.json carries a passing record (`require_v0_stable`). A smoke run usually stops at
the gate (2 epochs): that is the gate working.

ADR 0113 C1, enforced here: CPU only, at most 8 threads, refused while a `ci_local` runs, under `caffeinate` on macOS,
a checkpoint after every epoch (rerun the same command to resume; a fold whose artifacts verify is skipped), a pause
while free disk is below 15 GiB. `--record` is required for the recorded fits, so a stray run never starts them.

Outputs (--out, default ~/tmp/seq1-emb-v3; market-derived, never committed, ADR 0048): <fold>/encoder-seed<s>.json,
<fold>/stability-sample.json, <fold>/pca.json, <fold>/summary.json (with the stability record), <fold>/manifest.json (code sha, uv.lock hash, spec, seeds, threads, torch
version, corpus sha256, artifact and PCA sha256), counts-<cutoff>.json (pass-1 cell counts, reused on resume).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RAW = Path.home() / "myproject" / "goldbot" / "raw"
SMOKE: dict[str, Any] = {"members": "XAUUSD,EURUSD,XAGUSD", "years": "2004-2005,2010-2011", "corpus_n": 20_000, "folds": "v0",
         "max_epochs": 2, "pca_n": 4_000, "oof_n": 5_000}


def _years(s: str) -> list[int]:
    out: list[int] = []
    for part in s.split(","):
        a, _, b = part.strip().partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", default=str(RAW))
    ap.add_argument("--tiers", default=None, help="default <raw>/tiers/tiers_served_r11-v2.1.csv")
    ap.add_argument("--out", default=str(Path.home() / "tmp" / "seq1-emb-v3"))
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--folds", default="v0,2014,2015,2016,2017", help="v0 always runs first; folds need its passing stability record")
    ap.add_argument("--members", default=None, help="comma list (default: the card's corpus members)")
    ap.add_argument("--years", default="2003-2005,2010-2017")
    ap.add_argument("--corpus-n", type=int, default=None)
    ap.add_argument("--max-epochs", type=int, default=None, help="smoke runs only")
    ap.add_argument("--pca-n", type=int, default=100_000)
    ap.add_argument("--oof-n", type=int, default=200_000)
    ap.add_argument("--dry-run", action="store_true", help="size the corpus and project the wall time; no fit")
    ap.add_argument("--smoke", action="store_true", help="a tiny slice end to end: " + json.dumps(SMOKE))
    ap.add_argument("--leak-n", type=int, default=500, help="truncation checks per tf in --smoke")
    ap.add_argument("--record", action="store_true", help="required for the recorded fits")
    ap.add_argument("--min-free-gib", type=float, default=15.0,
                    help="the free-disk pause (ADR 0113 C1: 15); only --smoke may set it lower (it writes < 10 MB)")
    return ap


# ---------------------------------------------------------------------------------------------- ADR 0113 C1 guards
WRAPPERS = frozenset({"bash", "sh", "zsh", "dash", "env", "caffeinate", "nice", "nohup", "time", "timeout", "uv"})


def ci_local_running(ps_lines: list[str] | None = None) -> bool:
    """A process that runs scripts/ci_local.sh: the script itself, or a shell or wrapper (`bash -e`, `env bash`,
    `caffeinate -i bash`, `nice`, `timeout` ...) with ci_local.sh in any argument position. A process whose program is
    something else (an agent whose prompt mentions the name) does not count."""
    if ps_lines is None:
        ps_lines = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True).stdout.splitlines()
    for line in ps_lines:
        argv = line.split()
        if not argv:
            continue
        names = [x.rsplit("/", 1)[-1] for x in argv]
        if names[0] == "ci_local.sh" or (names[0] in WRAPPERS and "ci_local.sh" in names[1:]):
            return True
    return False


def ci_local_busy() -> str | None:
    return "a ci_local run is in progress (ADR 0113 C1)" if ci_local_running() else None


def caffeinate() -> subprocess.Popen[bytes] | None:
    """Keep the Mac awake while this process lives (`caffeinate -i -w <pid>`)."""
    if sys.platform != "darwin":
        return None
    return subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])


def say(s: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)


# ---------------------------------------------------------------------------------------------- dry run
def dry_run(a: argparse.Namespace, members: list[str], years: list[int]) -> dict[str, Any]:
    """Corpus size per fold from minute counts per session month (only the ts column is read) and the tiers, and a
    measured training throughput on this host at --threads, projected per fold and for the 9 fits."""
    import pandas as pd
    import pyarrow.parquet as pq

    from goldbot.config import tf_seconds
    from goldbot.data import holdout_guard
    from goldbot.data.daily import session_date
    from goldbot.research import seq1 as S
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_emb_v3 as V3

    tiers = V.load_tiers(Path(a.tiers))
    t0 = time.perf_counter()
    per_month: dict[str, pd.Series] = {}
    for inst in members:
        cnt = []
        for y in years:
            f = V.minute_files(inst, Path(a.raw), y)
            if f.exists():
                ts = pq.read_table(f, columns=["ts_utc"]).column(0).to_pandas()
                V.check_span(ts, what=f"{inst} {y} (dry run)")          # every sealed window raises, then:
                holdout_guard.refuse(ts, what=f"seq1-emb-v2 dry run {inst} {y}")
                cnt.append(pd.Series(session_date(ts).to_period("M").astype(str)).value_counts())
        per_month[inst] = pd.concat(cnt).groupby(level=0).sum() if cnt else pd.Series(dtype=int)
    scan_s = time.perf_counter() - t0
    folds = [f.strip() for f in a.folds.split(",")]
    out: dict[str, Any] = {"members": members, "years": [years[0], years[-1]], "scan_s": round(scan_s, 1)}
    for fold in folds:
        cutoff = V.fold_cutoff(None if fold == "v0" else int(fold))
        cm = cutoff.strftime("%Y-%m")
        counts: dict[str, int] = {}
        for inst, pm in per_month.items():
            for tf in V.member_tfs(inst):
                allowed = V.DAILY_TIERS if tf_seconds(tf) >= 86_400 else V.INTRADAY_TIERS
                good = [m for m in pm.index if tiers.get(inst, {}).get(m) in allowed and m < cm]
                minutes = int(pm[good].sum()) if good else 0
                per_bar = {"1d": 1380, "1w": 6900}.get(tf, tf_seconds(tf) // 60)
                counts[f"{inst}:{tf}"] = max(0, minutes // per_bar - S.SPEC.window)
        q = V.quotas({k: v for k, v in counts.items() if v > 0}, a.corpus_n or V.CORPUS_N)
        n = sum(q.values())
        out[fold] = {"cutoff": str(cutoff), "cells": len(q), "eligible_windows": sum(counts.values()),
                     "corpus_windows": n, "ram_gib": round(n * 5 * 64 * 4 / 2 ** 30, 2),
                     "smallest_cells": dict(sorted(q.items(), key=lambda kv: kv[1])[:6])}
    out["throughput"] = benchmark(a.threads)
    wps = out["throughput"]["window_epochs_per_s"]
    eps_typ, eps_cap = 8, 30
    for fold in folds:
        n = out[fold]["corpus_windows"]
        fit_n, val_n = 0.8 * n, 0.2 * n
        seeds = len(V3.fold_seeds(fold))
        per_epoch = fit_n / wps + val_n / (3 * wps)
        out[fold]["projected"] = {"seeds": seeds, "epoch_s": round(per_epoch), "fit_h_at_8_epochs":
                                  round(seeds * eps_typ * per_epoch / 3600, 2), "fit_h_at_cap_30":
                                  round(seeds * eps_cap * per_epoch / 3600, 2),
                                  "corpus_build_min": round(len(members) * len(years) * 5.0 / 60, 1)}
    out["total_h_at_8_epochs"] = round(sum(out[f]["projected"]["fit_h_at_8_epochs"]
                                           + out[f]["projected"]["corpus_build_min"] / 60 for f in folds), 1)
    out["note"] = ("eligible counts are minute-based estimates (tier months, cutoff month); the fit reports exact "
                   "pass-1 counts. Throughput measured here on random windows at --threads.")
    return out


def benchmark(threads: int, seconds: float = 20.0) -> dict[str, Any]:
    """Train steps on random 512-window batches of the v3 net at `threads` (CPU): window-epochs per second."""
    import numpy as np

    from goldbot.research import seq1 as S
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_emb_v3 as V3
    from goldbot.research import seq1_embed as E
    spec = V3.SPEC.model_copy(update={"base": V3.SPEC.base.model_copy(update={"threads": threads})})
    rng = np.random.default_rng(0)
    X = rng.normal(0, 1, (512, S.n_inputs(spec.base), 64)).astype(np.float32)
    X[:, 4] = 1.0
    T, M = E.pretext_targets(X)
    with S.TorchState(threads) as torch:
        net = V.build(spec, seed=1)
        opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
        x, t, m = torch.from_numpy(X), torch.from_numpy(T), torch.from_numpy(M)
        n, t0 = 0, time.perf_counter()
        while time.perf_counter() - t0 < seconds:
            loss = ((net(x) - t) ** 2 * m[:, :, None]).sum() / m.sum()
            opt.zero_grad()
            loss.backward()
            opt.step()
            n += 1
        dt = time.perf_counter() - t0
    return {"threads": threads, "batches": n, "window_epochs_per_s": round(n * 512 / dt), "seconds": round(dt, 1)}


# ---------------------------------------------------------------------------------------------- leak checks (smoke)
def leak_checks(raw: Path, n: int, say_: Any) -> dict[str, Any]:
    """Truncation at the decision (every corpus tf) and in trade (1m, 5m, 15m bar closes within 2 x H of an entry):
    all three views from bars truncated at t equal the full-store views bit for bit; on gold 2011 (learn)."""
    import numpy as np
    import pandas as pd

    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research.dense_labels import H_BY_TF
    m = V.load_minutes(V.GOLD, raw, [2011])
    bars = {tf: V.segment_bars(m, tf) for tf in (*V.ENC_TFS, "1w")}
    full = {tf: V.prepare(b) for tf, b in bars.items()}
    rng = np.random.default_rng(20261129)
    out: dict[str, Any] = {}

    def check_window(tf: str, dec: np.ndarray) -> int:
        """1w is corpus-only (no native 1w decision): its single window, truncated against full."""
        bad = 0
        lf = np.searchsorted(full[tf].vis, dec, side="right") - 1
        Xf, okf = V.cut(full[tf], lf)
        for i, t in enumerate(dec):
            p = V.prepare(bars[tf][V.S._ns(bars[tf]["visible_at"]) <= t])
            Xt, okt = V.cut(p, np.array([len(p) - 1]))
            bad += int(okt[0] != okf[i] or not np.array_equal(Xt[0], Xf[i]))
        return bad

    def check(native: str, dec: np.ndarray) -> int:
        bad = 0
        Xf, okf = V.view_inputs(full, native, pd.Series(pd.to_datetime(dec, utc=True)))
        for i, t in enumerate(dec):
            tr = {tf: V.prepare(bars[tf][V.S._ns(bars[tf]["visible_at"]) <= t]) for tf in {native, "1h", "1d"}}
            Xt, okt = V.view_inputs(tr, native, pd.Series(pd.to_datetime([t], utc=True)))
            bad += int(okt[0] != okf[i] or not np.array_equal(Xt[0], Xf[i]))
        return bad

    t0 = time.perf_counter()
    for tf in (*V.ENC_TFS, "1w"):
        vis = full[tf].vis
        cand = np.flatnonzero(vis > vis[0] + pd.Timedelta(days=100).value)
        k = min(n, len(cand))
        dec = np.sort(vis[rng.choice(cand, k, replace=False)])
        dec[::2] += pd.Timedelta(seconds=37).value                  # half between bar closes
        out[f"at_decision_{tf}"] = {"n": k, "mismatches": check(tf, dec) if tf in V.NATIVE_TFS
                                    else check_window(tf, dec)}
        say_(f"truncation at decision {tf}: {out[f'at_decision_{tf}']}")
    for tf in ("1m", "5m", "15m"):
        vis = full[tf].vis
        cand = np.flatnonzero(vis > vis[0] + pd.Timedelta(days=100).value)[:-2000]
        horizon = 2 * H_BY_TF[tf] * 10 ** 9
        closes: list[int] = []
        while len(closes) < n:                                       # a random in-trade bar close within 2 x H
            e = vis[rng.choice(cand)]
            j = np.flatnonzero((vis > e) & (vis <= e + horizon))
            if len(j):                                               # an entry before a weekend may see no bar
                closes.append(int(vis[rng.choice(j)]))
        out[f"in_trade_{tf}"] = {"n": len(closes), "mismatches": check(tf, np.sort(np.array(closes)))}
        say_(f"truncation in trade {tf}: {out[f'in_trade_{tf}']}")
    out["wall_s"] = round(time.perf_counter() - t0, 1)
    return out


# ---------------------------------------------------------------------------------------------- one fold
def fold_order(folds: list[str]) -> list[str]:
    """v0 first: an OOF fold's encoders start only after v0 passes its stability gate (`require_v0_stable`)."""
    return [f for f in folds if f == "v0"] + [f for f in folds if f != "v0"]


def require_v0_stable(out: Path, fold: str) -> None:
    """Raise SystemExit unless <out>/fold-v0/summary.json carries a passing seq1-emb-v3 stability record over the
    card's five seeds (v0-first staging: no fold encoder is fitted while v0 is unproven)."""
    from goldbot.research import seq1_emb_v3 as V3
    f = out / "fold-v0" / "summary.json"
    try:
        v0 = json.loads(f.read_text())
    except (OSError, ValueError):
        raise SystemExit(f"refused: fold {fold} starts only after v0 passes its stability gate; no v0 summary at "
                         f"{f} (run --folds v0 first)") from None
    why = V3.stability_refusal(v0.get("stability"), fold="v0", seeds=V3.fold_seeds("v0"),
                               shas=v0.get("artifact_sha256") or [])
    if why is not None:
        raise SystemExit(f"refused: fold {fold} starts only after v0 passes its stability gate; v0 at {f}: {why}")


def run_fold(fold: str, a: argparse.Namespace, members: list[str], years: list[int], spec: Any,
             tiers: Any, disk: Any) -> dict[str, Any]:
    import numpy as np
    import pandas as pd

    from goldbot.research import run_manifest as RM
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_emb_v3 as V3
    from goldbot.research import seq1_embed as E
    from goldbot.research import seq1_np as N

    if V3.failed_gates(a.out):                          # terminal: checked before anything, even a finished fold
        raise SystemExit("refused: a seq1-emb-v3 stability gate failed (kill rule, amendment §4); the route is closed "
                         f"- record the H-109 null ({', '.join(map(str, V3.failed_gates(a.out)))})")
    out = Path(a.out).expanduser() / f"fold-{fold}"
    out.mkdir(parents=True, exist_ok=True)
    seeds = V3.fold_seeds(fold, spec)                   # the card's, never the manifest key's (quant ruling 1)
    if (out / "summary.json").exists():
        done = json.loads((out / "summary.json").read_text())
        why = V3.stability_refusal(done.get("stability"), fold=fold, seeds=V3.fold_seeds(fold),
                                   shas=done.get("artifact_sha256") or [])
        if why is not None:
            raise SystemExit(f"refused: fold {fold}: the summary in {out} does not pass the stability gate ({why})")
        if (out / "manifest.json").exists():
            V3.check_manifest_seeds(json.loads((out / "manifest.json").read_text())["seeds"], fold)
        say(f"fold {fold}: summary exists, skipped (delete {out} to refit)")
        return dict(done)
    V3.check_seed_count(fold, seeds)                    # before any corpus or fit
    V3.check_manifest_seeds(seeds, fold)
    oof = None if fold == "v0" else int(fold)
    if oof is not None:
        require_v0_stable(Path(a.out).expanduser(), fold)
    t0 = time.perf_counter()
    cutoff = V.fold_cutoff(oof, spec)
    cfile = Path(a.out).expanduser() / f"counts-{V.counts_key(cutoff, members, years, None, spec=spec)}.json"
    counts = json.loads(cfile.read_text()) if cfile.exists() else None
    corpus, rep, extra = V.build_corpus(a.raw, tiers=tiers, cutoff=cutoff, n=a.corpus_n or V.CORPUS_N,
                                        members=members, years=years, spec=spec, counts=counts,
                                        pca_views=a.pca_n, progress=say)
    cfile.write_text(json.dumps(rep["counts"]))
    t_corpus = time.perf_counter() - t0
    views = extra["views"]
    smp = V3.samples(views, extra.get("views_cell"))
    if fold == "v0":
        if getattr(a, "smoke", False):
            say(f"smoke: views[:{V3.STABILITY_N}] sha {smp['head_sha256'][:12]} (the frozen-sample check is for the "
                "recorded draw; a smoke v0 is never loadable: load_fold re-checks STAB_SAMPLE_V0)")
        else:
            V3.check_frozen_sample(smp["head_sha256"])
    sfile = out / "stability-sample.json"               # the samples' shas, recorded before any fit, never rewritten
    if sfile.exists():
        prev = json.loads(sfile.read_text())
        if (prev.get("sample_sha256"), prev.get("stride_sha256")) != (smp["head_sha256"], smp["stride_sha256"]):
            raise SystemExit(f"refused: fold {fold}: {sfile} records other sample shas than this draw "
                             f"({str(prev.get('sample_sha256'))[:12]} against {smp['head_sha256'][:12]}); not "
                             "overwritten, no fit")
    else:
        sfile.write_text(json.dumps({
            "fold": fold, "sample": f"views[:{V3.STABILITY_N}]", "sample_sha256": smp["head_sha256"],
            "stride": f"views[::{V3.STAB_SAMPLE_STRIDE}]", "stride_sha256": smp["stride_sha256"],
            "sample_sha256_raw_bytes": smp["head_sha256_raw_bytes"],   # diagnostic: the bytes without the .npy header
            "n_views": len(views), "n_gold": int(smp["gold"].sum())}, indent=1))
    arts = []
    walls = []
    epoch_s: list[list[float]] = []
    for s in seeds:
        f = out / f"encoder-seed{s}.json"
        if f.exists():
            arts.append(E.load(f.read_text()))
            if arts[-1].seed != s:
                raise SystemExit(f"refused: {f} holds seed {arts[-1].seed}, not the card's {s}")
            if arts[-1].spec != spec:
                raise SystemExit(f"refused: {f} was fitted under spec {arts[-1].spec.spec_id} (dim "
                                 f"{arts[-1].spec.dim}), not this run's {spec.spec_id}: never reused")
            walls.append(0.0)
            epoch_s.append([])
            continue
        t1 = time.perf_counter()
        st: dict[str, Any] = {}
        art = V.fit(corpus, seed=s, spec=spec, ckpt=out / f"seed{s}.ckpt", disk=disk, say=say, stats=st)
        epoch_s.append(st["epoch_s"])
        f.write_text(art.model_dump_json())
        (out / f"seed{s}.ckpt").unlink(missing_ok=True)
        arts.append(art)
        walls.append(round(time.perf_counter() - t1, 1))
        say(f"fold {fold} seed {s}: best epoch {art.best_epoch}, val {art.val_loss:.5f}, {walls[-1]} s")
    art = arts[0]
    fit_ix, val_ix = V.inner_split(corpus, spec)
    mu = V.target_mean(corpus, fit_ix)
    base_val = V.baseline_losses(corpus, val_ix, mu)
    sha, dirty = RM.code_state(ROOT)
    # the stability run gate, before pca.json (seq1_emb_v3): every bar on the frozen and stride samples
    rec = V3.stability([V.embed_views(x, smp["head"]) for x in arts],
                       embs_stride=[V.embed_views(x, smp["stride"]) for x in arts], gold=smp["gold"],
                       val_losses=[x.val_loss for x in arts], baselines=base_val, seeds=seeds,
                       shas=[x.sha256 for x in arts], fold=fold, n_views=len(views),
                       sample_sha256=smp["head_sha256"], stride_sha256=smp["stride_sha256"], code_sha=sha,
                       code_dirty=dirty)
    if not rec.all_pass:
        for stale in ("pca.json", "manifest.json"):
            (out / stale).unlink(missing_ok=True)                           # never beside a failed record
        (out / "stability-failed.json").write_text(rec.model_dump_json(indent=1))
        failed = ", ".join(f"{k} {rec.values[k]:.4f} (bar {op} {bar})" for k, (op, bar) in rec.bars.items()
                           if not rec.passed[k])
        raise SystemExit(f"fold {fold}: the seq1-emb-v3 stability gate failed: {failed}; stability-failed.json "
                         "written, no PCA, manifest or summary (terminal: amendment §4 kill rule)")
    rng = np.random.default_rng(V.CORPUS_SEED)
    fit_s = np.sort(rng.choice(fit_ix, min(len(fit_ix), 200_000), replace=False))
    res: dict[str, Any] = {
        "fold": fold, "cutoff": str(cutoff), "embargo": str(V.fold_embargo(spec)), "corpus": rep,
        "seeds": seeds, "artifact_sha256": [x.sha256 for x in arts], "best_epoch": [x.best_epoch for x in arts],
        "n_fit": art.n_train, "n_val": art.n_val, "fit_wall_s": walls, "epoch_s": epoch_s,
        "loss_in_sample_fit_rows": V.pretext_loss(art, corpus, fit_s),
        "loss_in_sample_validation": art.val_loss,
        "loss_in_sample_validation_per_seed": [x.val_loss for x in arts],
        "baselines_fit_rows": V.baseline_losses(corpus, fit_s, mu),
        "baselines_validation": base_val, "fit_mean": [float(x) for x in mu],
        "stability": json.loads(rec.model_dump_json()),
        "split": {"rule": "validation = the latest val_share of corpus windows by decision time (row share), 1-day gap, "
                          "windows starting after the last fit decision (dp-v1 §11 ENC_TRUNK, quant ruling 2 on #556)",
                  "fit": V.split_report(corpus, fit_ix), "validation": V.split_report(corpus, val_ix)}}
    if oof is not None:
        lo = pd.Timestamp(f"{oof}-01-01", tz="UTC")
        oc, orep, _ = V.build_corpus(a.raw, tiers=tiers, cutoff=pd.Timestamp(f"{oof + 1}-01-01", tz="UTC")
                                     - pd.Timedelta(1, "ns"), lo=lo, n=a.oof_n, members=members, years=[oof],
                                     spec=spec, progress=say)
        keep = np.flatnonzero(oc.window_from_ns >= lo.value)            # windows wholly inside the OOF year
        res.update({"oof_rows": len(keep), "oof_corpus_sha256": orep["corpus_sha256"],
                    "loss_out_of_fold": V.pretext_loss(art, oc, keep),
                    "baselines_out_of_fold": V.baseline_losses(oc, keep, mu)})
    z = V.embed_views(art, views)
    pca = V.fit_pca(z, encoder_sha256=art.sha256)
    enc = N.NpEncoder.from_artifact(art, pca)
    gold = min(len(views), 2_000)
    res["parity_numpy_vs_torch_max_abs"] = float(np.abs(enc.embed_views(views[:gold]) - z[:gold]).max())
    if not res["parity_numpy_vs_torch_max_abs"] <= V.PARITY_ATOL:       # code review LOW 1 on #556: fail, not report
        raise SystemExit(f"fold {fold}: numpy against torch parity {res['parity_numpy_vs_torch_max_abs']:.3g} > "
                         f"{V.PARITY_ATOL:g} on {gold} decisions; no PCA, manifest or summary written")
    (out / "pca.json").write_text(pca.model_dump_json())                # only after the parity gate passed
    res["pca"] = {"sha256": pca.sha256, "n_fit": pca.n_fit, "sd": list(pca.sd)}
    import torch
    manifest = {"spec": json.loads(spec.model_dump_json()), "seeds": seeds, "threads": spec.base.threads,
                "torch": str(torch.__version__), "device": "cpu", "code_sha": sha, "code_dirty": dirty,
                "uv_lock_hash": RM.lock_hash(ROOT), "corpus_sha256": rep["corpus_sha256"],
                "artifact_sha256": res["artifact_sha256"], "pca_sha256": pca.sha256, "tiers_sha256": V.TIERS_SHA256,
                "members": members, "years": years, "labels_read": 0, "k_booked": 0}
    V3.check_manifest_seeds(manifest["seeds"], fold)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    res.update({"corpus_s": round(t_corpus, 1), "wall_s": round(time.perf_counter() - t0, 1),
                "disk_paused_s": disk.paused_s, "labels_read": 0, "k_booked": 0})
    (out / "summary.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.threads > 8:
        raise SystemExit("refused: at most 8 threads (ADR 0113 C1)")
    for v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[v] = str(a.threads)
    try:        # first: torch's OpenMP runtime before sklearn/lightgbm's (seq1.omp_before_torch)
        import torch  # noqa: F401
    except ImportError:
        pass        # the dl group is optional: every refusal below runs without it; a fit names the fix
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_emb_v3 as V3
    if a.smoke:
        for k, v in SMOKE.items():
            if getattr(a, k, None) in (None, parser().get_default(k)):
                setattr(a, k, v)
        a.out = str(Path(a.out).expanduser()) + "-smoke"
    a.tiers = a.tiers or str(Path(a.raw) / "tiers" / "tiers_served_r11-v2.1.csv")
    members = [m.strip() for m in a.members.split(",")] if a.members else list(V.CORPUS_MEMBERS)
    years = _years(a.years)
    for y in years:
        V._segment_of_year(y)                           # a sealed year raises before anything runs
    if a.dry_run:
        print(json.dumps(dry_run(a, members, years), indent=1, default=str))
        return 0
    if not (a.smoke or a.record):
        raise SystemExit("refused: the recorded fits need --record (or use --dry-run / --smoke)")
    if not a.smoke:
        from goldbot.research import seq1_emb_v3 as V3
        if a.pca_n != V3.PCA_VIEWS:
            raise SystemExit(f"refused: a recorded fit reads the {V3.PCA_VIEWS} pca_views draw (the frozen sample's), "
                             f"not --pca-n {a.pca_n}")
        if a.max_epochs is not None:
            raise SystemExit("refused: --max-epochs is for --smoke only; a recorded fit uses the card's max_epochs")
    if ci_local_running():
        raise SystemExit("refused: a ci_local run is in progress (ADR 0113 C1: never alongside a full ci_local)")
    caf = caffeinate()
    base = V3.SPEC.base.model_copy(update={"threads": a.threads, **({"max_epochs": a.max_epochs}
                                                                     if a.max_epochs else {})})
    spec = V3.SPEC.model_copy(update={"base": base})
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    if a.min_free_gib < V.MIN_FREE_GIB and not a.smoke:
        raise SystemExit(f"refused: the recorded fits pause below {V.MIN_FREE_GIB} GiB free (ADR 0113 C1)")
    disk = V.DiskGuard(out, min_gib=a.min_free_gib, say=say, busy=ci_local_busy)   # re-checked every epoch
    tiers = V.load_tiers(Path(a.tiers))
    summary: dict[str, Any] = {"smoke": a.smoke, "folds": {}}
    try:
        if a.smoke and a.leak_n > 0:
            summary["leak_checks"] = leak_checks(Path(a.raw), a.leak_n, say)
        for fold in fold_order([f.strip() for f in a.folds.split(",")]):
            r = run_fold(fold, a, members, years, spec, tiers, disk)
            summary["folds"][fold] = {k: r.get(k) for k in (
                "cutoff", "n_fit", "n_val", "best_epoch", "fit_wall_s", "corpus_s", "wall_s",
                "loss_in_sample_fit_rows", "loss_in_sample_validation", "loss_in_sample_validation_per_seed",
                "loss_out_of_fold", "baselines_out_of_fold", "baselines_validation", "parity_numpy_vs_torch_max_abs",
                "artifact_sha256", "stability", "epoch_s")}
            summary["folds"][fold]["validation"] = {k: r["split"]["validation"].get(k) for k in (
                "n", "decision_from", "decision_to", "per_tf")}
            summary["folds"][fold]["windows"] = r["corpus"]["n"]
        (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
        print(json.dumps(summary, indent=1, default=str))
    finally:
        if caf is not None:
            caf.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
