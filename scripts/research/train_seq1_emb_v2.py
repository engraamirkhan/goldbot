"""Fit dp-v1's shared encoder `seq1-emb-v2` per fold (card docs/research/prereg-2026-11-29-deep-policy.md §2.1, §4
step 3; ADR 0113 C1). Outcome-free: reads raw 1m minutes only, no label, no K.

    python scripts/research/train_seq1_emb_v2.py --dry-run                  # size the corpus, project the wall time
    python scripts/research/train_seq1_emb_v2.py --smoke                    # tiny slice end to end (+ leak checks)
    python scripts/research/train_seq1_emb_v2.py --record --folds 2014,2015,2016,2017,v0   # the recorded fits

Folds: an OOF year y (2014..2017) fits its encoder and PCA on corpus windows deciding at or before
`seq1_emb_v2.fold_cutoff(y)` (y-01-01 minus the fold embargo), first seed only, and reports the pretext loss in
sample (fit and validation rows) against out of fold (windows wholly inside year y) beside the zero, fit-mean and
trailing-range baselines (descriptive only, Q1 condition 6). `v0` (the served encoder) fits the whole corpus with all
five seeds; the four others feed the CKA stability report only (card CKA_MIN 0.85), never a selection.

ADR 0113 C1, enforced here: CPU only, at most 8 threads, refused while a `ci_local` runs, under `caffeinate` on macOS,
a checkpoint after every epoch (rerun the same command to resume; a fold whose artifacts verify is skipped), a pause
while free disk is below 15 GiB. `--record` is required for the recorded fits, so a stray run never starts them.

Outputs (--out, default ~/tmp/seq1-emb-v2; market-derived, never committed, ADR 0048): <fold>/encoder-seed<s>.json,
<fold>/pca.json, <fold>/summary.json, <fold>/manifest.json (code sha, uv.lock hash, spec, seeds, threads, torch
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
SMOKE: dict[str, Any] = {"members": "XAUUSD,EURUSD,XAGUSD", "years": "2004-2005,2010-2011", "corpus_n": 20_000, "folds": "2011",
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
    ap.add_argument("--out", default=str(Path.home() / "tmp" / "seq1-emb-v2"))
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--folds", default="2014,2015,2016,2017,v0")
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
        seeds = 5 if fold == "v0" else 1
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
    """Train steps on random 512-window batches of the v2 net at `threads` (CPU): window-epochs per second."""
    import numpy as np

    from goldbot.research import seq1 as S
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_embed as E
    spec = V.SPEC.model_copy(update={"base": V.SPEC.base.model_copy(update={"threads": threads})})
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
def run_fold(fold: str, a: argparse.Namespace, members: list[str], years: list[int], spec: Any,
             tiers: Any, disk: Any) -> dict[str, Any]:
    import numpy as np
    import pandas as pd

    from goldbot.research import run_manifest as RM
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_embed as E
    from goldbot.research import seq1_np as N

    out = Path(a.out).expanduser() / f"fold-{fold}"
    out.mkdir(parents=True, exist_ok=True)
    if (out / "summary.json").exists():
        if (out / "manifest.json").exists():
            V.check_manifest_seeds(json.loads((out / "manifest.json").read_text())["seeds"], fold)
        say(f"fold {fold}: summary exists, skipped (delete {out} to refit)")
        return dict(json.loads((out / "summary.json").read_text()))
    t0 = time.perf_counter()
    oof = None if fold == "v0" else int(fold)
    cutoff = V.fold_cutoff(oof, spec)
    cfile = Path(a.out).expanduser() / f"counts-{V.counts_key(cutoff, members, years, None)}.json"
    counts = json.loads(cfile.read_text()) if cfile.exists() else None
    corpus, rep, extra = V.build_corpus(a.raw, tiers=tiers, cutoff=cutoff, n=a.corpus_n or V.CORPUS_N,
                                        members=members, years=years, spec=spec, counts=counts,
                                        pca_views=a.pca_n, progress=say)
    cfile.write_text(json.dumps(rep["counts"]))
    t_corpus = time.perf_counter() - t0
    seeds = V.fold_seeds(fold, spec)                    # the card's, never the manifest key's (quant ruling 1)
    arts = []
    walls = []
    epoch_s: list[list[float]] = []
    for s in seeds:
        f = out / f"encoder-seed{s}.json"
        if f.exists():
            arts.append(E.load(f.read_text()))
            if arts[-1].seed != s:
                raise SystemExit(f"refused: {f} holds seed {arts[-1].seed}, not the card's {s}")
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
    rng = np.random.default_rng(V.CORPUS_SEED)
    fit_s = np.sort(rng.choice(fit_ix, min(len(fit_ix), 200_000), replace=False))
    mu = V.target_mean(corpus, fit_ix)
    res: dict[str, Any] = {
        "fold": fold, "cutoff": str(cutoff), "embargo": str(V.fold_embargo(spec)), "corpus": rep,
        "seeds": seeds, "artifact_sha256": [x.sha256 for x in arts], "best_epoch": [x.best_epoch for x in arts],
        "n_fit": art.n_train, "n_val": art.n_val, "fit_wall_s": walls, "epoch_s": epoch_s,
        "loss_in_sample_fit_rows": V.pretext_loss(art, corpus, fit_s),
        "loss_in_sample_validation": art.val_loss,
        "baselines_fit_rows": V.baseline_losses(corpus, fit_s, mu),
        "baselines_validation": V.baseline_losses(corpus, val_ix, mu), "fit_mean": [float(x) for x in mu],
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
    views = extra["views"]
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
    if len(arts) > 1:
        embs = [V.embed_views(x, views[:20_000]) for x in arts]
        pairs = [E.linear_cka(embs[i], embs[j]) for i in range(len(embs)) for j in range(i + 1, len(embs))]
        res["cka"] = {"pairwise": pairs, "mean": float(np.mean(pairs)), "min_bar": 0.85}
    sha, dirty = RM.code_state(ROOT)
    import torch
    manifest = {"spec": json.loads(spec.model_dump_json()), "seeds": seeds, "threads": spec.base.threads,
                "torch": str(torch.__version__), "device": "cpu", "code_sha": sha, "code_dirty": dirty,
                "uv_lock_hash": RM.lock_hash(ROOT), "corpus_sha256": rep["corpus_sha256"],
                "artifact_sha256": res["artifact_sha256"], "pca_sha256": pca.sha256, "tiers_sha256": V.TIERS_SHA256,
                "members": members, "years": years, "labels_read": 0, "k_booked": 0}
    V.check_manifest_seeds(manifest["seeds"], fold)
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
    if ci_local_running():
        raise SystemExit("refused: a ci_local run is in progress (ADR 0113 C1: never alongside a full ci_local)")
    caf = caffeinate()
    base = V.SPEC.base.model_copy(update={"threads": a.threads, **({"max_epochs": a.max_epochs}
                                                                    if a.max_epochs else {})})
    spec = V.SPEC.model_copy(update={"base": base})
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
        for fold in [f.strip() for f in a.folds.split(",")]:
            r = run_fold(fold, a, members, years, spec, tiers, disk)
            summary["folds"][fold] = {k: r.get(k) for k in (
                "cutoff", "n_fit", "n_val", "best_epoch", "fit_wall_s", "corpus_s", "wall_s",
                "loss_in_sample_fit_rows", "loss_in_sample_validation", "loss_out_of_fold", "baselines_out_of_fold",
                "baselines_validation", "parity_numpy_vs_torch_max_abs", "artifact_sha256", "cka", "epoch_s")}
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
