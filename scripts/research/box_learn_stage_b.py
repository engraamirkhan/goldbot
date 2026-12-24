"""box-learn-v1 Stage B: fit and read (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen 4e7a3261, errata to
767aabfe; sections B1-B5, B7). Mac CPU, zero spend; reads the Stage A outputs under ~/tmp/box-learn/stage-a.

    # timing smoke (no OOF statistic is computed or printed; real labels are scored only after a shuffle)
    uv run --extra dl python scripts/research/box_learn_stage_b.py smoke --tfs 4h
    # the per-event prefix leg alone (no label, nothing booked); a killed run resumes where it stopped
    uv run --extra dl python scripts/research/box_learn_stage_b.py legs --out ~/tmp/cycle/legs
    # the read path on PERMUTED labels, scratch ledger and outputs; --fold YEAR: one walk-forward fold, timed
    uv run --extra dl python scripts/research/box_learn_stage_b.py rehearse --tfs 4h --registry <copy> \
        --ledger ~/tmp/cycle/rehearsal/ledger.jsonl --out ~/tmp/cycle/rehearsal
    # the booked read, ONCE (K trials 3474-3480 on the registry of record; books box_learn_v1/model and /rules)
    uv run --extra dl python scripts/research/box_learn_stage_b.py read --registry state/research_registry.jsonl \
        --ledger state/window_reads.jsonl [--legs-from ~/tmp/cycle/legs/legs-passed.json]

`smoke` times every step of the read on one T: loading and the decision mask, the leak legs (shuffle on shuffled
labels, planted on shuffled labels, truncation), the data legs (fill leg, a few prefix-truncation events, the upstream
PIT tests), the LightGBM and NN walk-forwards with stability selection, the seed gate (computed, not printed) and the
scoring path run on SHUFFLED outcomes. It prints timings only. When features_<tf>.parquet is missing a seeded stub
stands in (timing only) and the output says so.

`read` is the booked learn read (card errata rev 5e): refused on a dirty tree, on a verdict already written, on a
ledger that cannot take the booking, below 500 prefix events per T and on any failed data leg, all before the read key
is booked; so is a runtime label spec other than the signed one (condition (d), erratum item 42). The ledger row
carries the commit and the sha256 of every input. Then the model leak legs (binding), the walk-forward, the seed gate,
the per-cell verdicts, the learn PASS and the fitted decisions on disk, and only then the combination read under its
own key. It runs its own fill leg and upstream PIT tests every time. "The prefix-leg evidence of item 36 may come from
the legs ledger of commit 06f43e1b under L1-L7; read key, K, §B5 and §10 unchanged" (quant ruling 2026-12-21, errata
43/44): with `--legs-from` the events that ledger passed are not rebuilt again, the rest are, and the read refuses
unless the ledger's commit is an ancestor whose prefix code is the same, its run key (commit, size 500, seed, input
sha256s) is the read's, no `legs` process runs and no C5, bar or calendar file is newer than that commit; the sha256 of
the ledger, the C5 result, the bars and the calendar go into the booking. Without it the read rebuilds every event.
test_old and confirm are never read here (`box_learn_model.evaluator_read` is the evaluator's, never called).
Outputs stay under ~/tmp (market-derived rows never enter the repository, ADR 0048).
"""
from __future__ import annotations

import argparse
import ast
import collections
import contextlib
import dataclasses
import functools
import hashlib
import json
import multiprocessing as mp
import os
import pickle
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data.release import read_bar_files, read_us_calendar_files  # noqa: E402
from goldbot.data.timeutil import epoch_ns, utc_index  # noqa: E402
from goldbot.features import key_levels as kl  # noqa: E402
from goldbot.features import smc_replica as smc  # noqa: E402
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
PREFIX_WORKERS = 6
PREFIX_MIN = 500                                    # errata rev 5e item 36: seeded events per T in the binding read
WARMUP_DAYS = 560                                   # = box_learn_stage_a.WARMUP_DAYS
UPSTREAM = ("tests/test_box_learn.py", "tests/test_box_learn_features.py", "tests/test_key_levels.py")
LEVEL_COLS = tuple(c for c in BC.DECISION_COLS if c != "event_id")       # event_id is the key the rows are matched on
FEATURE_KEYS = ["decision_utc", "side", "tf", "level"]                    # what the Stage A feature build passed
PERMUTED = "REHEARSAL-PERMUTED|"                    # in every rehearsal's label hash: its key is never the read's
HARNESS = "scripts/research/box_learn_stage_b.py"
# quant ruling 2026-12-21, condition (d) of erratum item 42: the label spec the Stage A labels were built under
# (manifests learn_old and learn) and its swap, item 42 (a); config.py is not in box_learn_model.CODE_FILES, so the read
# key alone would not see a runtime spec that drifted from them
LABEL_HASH = "cc164fad3cbfa8d3569233c361f6b091a0fc46cd1866712a3a694eec4745e39c"
SWAP_42A = {"long_usd_per_lot": -60.0, "short_usd_per_lot": 0.0, "triple_weekday": 2, "server_tz": "Europe/Athens",
            "contract_oz": 100.0, "ref_price_usd": 3900.0, "seven_night": False}
# L1: what may differ between the legs ledger's commit and the read's (docs/ covers the card errata and fragments)
LEGS_FROM_PATHS = (HARNESS, "tests/test_box_learn_stage_b.py", "HANDOFF.md")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def git(*a: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *a], check=True, capture_output=True, text=True).stdout.strip()


def clean_commit() -> str:
    """The commit of this tree. Refused when anything differs from it, untracked files included: a run is evidence
    for a commit only when that commit is what ran."""
    dirty = git("status", "--porcelain")
    if dirty:
        raise SystemExit(f"REFUSED: the tree is dirty, commit first:\n{dirty}")
    return git("rev-parse", "HEAD")


def sha256(path: Path) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def write_atomic(path: Path, data: bytes) -> None:
    """`data` at `path` in full or not at all (a killed run never leaves half a verdict)."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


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


def prefix_leg(stage_a: Path, tfs: Sequence[str], n: int, seed: int, bars_dir: Path, *,
               passed: Mapping[str, list[str]] | None = None,
               save: Callable[[str, list[str]], None] | None = None, workers: int | None = None) -> dict[str, Any]:
    """Per-event prefix truncation (section B4, errata rev 5e item 36): `n` seeded events per T over both fit windows,
    every decision-time candidate column and every POOL column C5 does not mask rebuilt from the minutes (and calendar
    rows) known at each decision, bit-identical. `passed`: per cell (window/T), the events an earlier run found
    identical, not checked again; `save` gets that list after each event."""
    masked = BM.c5_failed(BM.C5_RESULT, required=False)            # no C5 result: nothing is masked, all compared
    calendar = read_us_calendar_files(bars_dir / "calendar")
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
            cell = f"{w}/{tf}"
            if len(mine):
                done = list((passed or {}).get(cell, []))
                log(f"prefix leg {cell}: {len(mine)} events, {len(done)} of them passed in an earlier run")
                res[cell] = _prefix_cell(stage_a, w, tf, mine, bars_dir, calendar, masked, done,
                                         functools.partial(save, cell) if save else None, workers or PREFIX_WORKERS)
                log(f"prefix leg {cell}: {res[cell]}")
    return {"ok": all(v["ok"] for v in res.values()), **res}


def prefix_complete(p: Mapping[str, Any], tfs: Sequence[str], n: int, masked: Sequence[str]) -> bool:
    """Every window x T cell passed, over every decision column and unmasked POOL column, `n` events per T."""
    want = (len(LEVEL_COLS), len(BF.POOL) - len(masked))
    for tf in tfs:
        cells = [p.get(f"{w}/{tf}") for w in WINDOWS]
        if not all(c and c["ok"] and (c["level_columns"], c["feature_columns"]) == want for c in cells):
            return False
        if sum(c["events"] for c in cells if c) != n:
            return False
    return bool(p["ok"])


def _prefix_cell(stage_a: Path, w: str, tf: str, mine: np.ndarray, bars_dir: Path, calendar: pd.DataFrame,
                 masked: Sequence[str], done: list[str], save: Callable[[list[str]], None] | None,
                 workers: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    c = pd.read_parquet(stage_a / w / f"candidates_{tf}.parquet").set_index("event_id")
    lost = [k for k in LEVEL_COLS if k not in c.columns]
    if lost:
        raise SystemExit(f"REFUSED: {w}/candidates_{tf} lacks the decision columns {lost}")
    pool = [k for k in BF.POOL if k not in set(masked)]
    f = pd.read_parquet(stage_a / w / f"features_{tf}.parquet", columns=["event_id", *pool]).set_index("event_id")
    c = c.iloc[mine]
    full = pd.concat([c[list(LEVEL_COLS)], f.loc[c.index].add_prefix("feature:")], axis=1)
    done = [i for i in full.index if i in set(done)]
    bad_cols: set[str] = set()
    bad: list[str] = []
    for i, got in _rebuild(c[~c.index.isin(done)], w, tf, bars_dir, calendar, pool, workers):
        r = BM.prefix_leg(full.loc[[i]], lambda ids: got)
        if r["ok"]:
            done.append(i)
            if save:
                save(done)
        else:
            bad.append(i)
            bad_cols |= set(r["columns_failed"])
            log(f"prefix leg {w}/{tf}: MISMATCH at event {i}: {r['columns_failed']}")
        if (len(done) + len(bad)) % 25 == 0:
            log(f"prefix leg {w}/{tf}: {len(done)} identical, {len(bad)} not, of {len(full)}")
    return {"ok": not bad and len(done) == len(full), "events": int(len(full)),
            "columns_failed": [k for k in full.columns if k in bad_cols], "events_failed": bad,
            "level_columns": len(LEVEL_COLS), "feature_columns": len(pool),
            "seconds": round(time.perf_counter() - t0, 1)}


def _rebuild(c: pd.DataFrame, w: str, tf: str, bars_dir: Path, calendar: pd.DataFrame, pool: list[str],
             workers: int) -> Iterator[tuple[str, pd.DataFrame]]:
    """(event_id, its row rebuilt from the minutes visible by its decision, every later minute cut), in the order of
    `c`, from `workers` forked processes. A worker that dies (memory) breaks the pool and raises; it never hangs."""
    global _SHARED
    if not len(c):
        return
    lo, hi = WN.bounds(w)
    b = read_bar_files(bars_dir, max(2003, (lo - pd.Timedelta(days=WARMUP_DAYS)).year),
                       (hi - pd.Timedelta(1, "ns")).year)
    ts, bv = utc_index(b["ts_utc"]), utc_index(b["visible_at"])
    bars = b.loc[np.asarray((ts >= lo - pd.Timedelta(days=WARMUP_DAYS)) & (bv <= hi))].reset_index(drop=True)
    del b, ts, bv
    ids, k = list(c.index), min(workers, len(c))
    vis = epoch_ns(utc_index(bars["visible_at"]))
    if (np.diff(vis) < 0).any():
        raise SystemExit("REFUSED: the minutes are not in the order they became visible")
    _SHARED = (c, tf, vis, bars, calendar, pool)                   # inherited by the fork, not pickled
    del bars
    try:
        with _memo():                                              # the workers fork with it in place
            if k <= 1:
                yield from ((i, _rebuild_one(i)) for i in ids)
            else:
                with ProcessPoolExecutor(k, mp_context=mp.get_context("fork")) as ex:
                    yield from zip(ids, ex.map(_rebuild_one, ids), strict=True)
    finally:
        _SHARED = ()                                               # the minutes are not kept alive through the fit


_SHARED: tuple[Any, ...] = ()


def _content(*args: Any) -> bytes:
    """A key on the exact content of `args` (arrays by dtype, shape and bytes)."""
    h = hashlib.blake2b(digest_size=20)
    for a in args:
        if isinstance(a, np.ndarray):
            h.update(f"{a.dtype}{a.shape}".encode())
            h.update(np.ascontiguousarray(a).data)
        else:
            h.update(repr(a).encode())
    return h.digest()


@contextlib.contextmanager
def _memo() -> Iterator[None]:
    """One event recomputes the replica's box book from the first bar some ten times (`smc_replica._channels_now`,
    `_channel_run`) and the key-zone inputs twice (`key_levels._inputs`). Here a call with the same arguments, byte
    for byte, returns the first call's result, also from an earlier event. Every argument comes from that event's own
    cut minutes, so a later minute that reached a level would change the arguments and be computed, never looked up
    (tested: the rebuild is the same with and without)."""
    now, run, inputs = smc._channels_now, smc._channel_run, kl._inputs
    books: dict[bytes, Any] = {}
    runs: collections.OrderedDict[bytes, Any] = collections.OrderedDict()
    zone_inputs: list[tuple[bytes, Any]] = []                      # the last call only: one event asks twice

    def key_inputs(raw: pd.DataFrame) -> Any:
        k = _content(*(epoch_ns(utc_index(raw[c])) if isinstance(raw[c].dtype, pd.DatetimeTZDtype)
                       else raw[c].to_numpy() for c in raw.columns))
        if not zone_inputs or zone_inputs[0][0] != k:
            zone_inputs[:] = [(k, inputs(raw))]
        return zone_inputs[0][1]

    def channels_now(*args: Any) -> Any:
        k = _content(*args)
        if k not in books:
            books[k] = now(*args)
            for x in books[k]:
                x.setflags(write=False)                             # shared between bars: a writer would raise
        return books[k]

    def channel_run(h: Any, lo: Any, c: Any, pivot_len: int, width_pct: float, max_channels: int, lookback: int,
                    init: Any, base: int, start: int, range_window: int | None = None,
                    trace: list[Any] | None = None) -> Any:
        k = _content(h, lo, c, pivot_len, width_pct, max_channels, lookback, init, base, start, range_window)
        if k not in runs:
            boxes: list[Any] = []
            runs[k] = (run(h, lo, c, pivot_len, width_pct, max_channels, lookback, init, base, start, range_window,
                           boxes), boxes)
            if len(runs) > 4:                                       # one event's rungs
                runs.popitem(last=False)
        (up, dn, end), boxes = runs[k]
        if trace is not None:
            trace.extend(boxes)
        return up.copy(), dn.copy(), end
    smc._channels_now, smc._channel_run, kl._inputs = channels_now, channel_run, key_inputs  # type: ignore[assignment]
    try:
        yield
    finally:
        smc._channels_now, smc._channel_run, kl._inputs = now, run, inputs


def _rebuild_one(i: str) -> pd.DataFrame:
    c, tf, vis, bars, calendar, pool = _SHARED
    dec = pd.Timestamp(c.loc[i, "decision_utc"])
    cut = bars.iloc[:int(np.searchsorted(vis, dec.value, side="right"))]         # in visible order: a slice, no copy
    known = calendar[np.asarray(utc_index(calendar["available_utc"]) <= dec)]
    try:
        lev = BC.build_candidates(cut, tf, dec, dec + pd.Timedelta(1, "ns"), as_of=dec).set_index("event_id")
        f = BF.build_features(c.loc[[i], FEATURE_KEYS], cut, calendar=known)
    except Exception as exc:
        raise RuntimeError(f"prefix leg: the {tf} event {i} ({dec}) did not rebuild: {exc!r}") from exc
    return pd.concat([lev.reindex([i])[list(LEVEL_COLS)], f[pool].add_prefix("feature:")], axis=1)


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
        BM.stability_select(inp.take(np.flatnonzero(BM.train_mask(inp.events, 2017, ms))),
                            shuf.take(np.flatnonzero(BM.train_mask(inp.events, 2017, ms))), ms,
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


def legs_run(stage_a: Path, tfs: Sequence[str], n: int, commit: str) -> dict[str, Any]:
    """The run key of a legs ledger: the events it saved are evidence only under this commit, size, seed and inputs."""
    return {"commit": commit, "n": n, "seed": BM.FROZEN.boot_seed,
            "inputs_sha256": {f"{w}/{k}_{tf}": sha256(stage_a / w / f"{k}_{tf}.parquet")
                              for w in WINDOWS for k in ("candidates", "features") for tf in tfs}}


def legs(a: argparse.Namespace) -> int:
    """The prefix leg alone, at the read's own seed and size: no label, no booking. Each event found identical is
    saved per cell, so a killed run resumes where it stopped under the same commit, size and input files. A ledger of
    another run that holds passed events is refused, never reset (quant ruling 2026-12-21, gap 1: it may be the read's
    `--legs-from` evidence); move it aside or pass another --out."""
    tfs = list(BM.PRIMARY_TFS)
    run = legs_run(a.stage_a, tfs, a.prefix_n, clean_commit())
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / "legs-passed.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    if old.get("run") != run and any(old.get("passed") or {}):
        held = {k: (old.get("run") or {}).get(k) for k in ("commit", "n", "seed")}
        raise SystemExit(f"REFUSED: {path} holds passed events of another run {held} (input sha256s compared too); "
                         f"it is not overwritten: move it aside or pass another --out")
    passed: dict[str, list[str]] = old["passed"] if old.get("run") == run else {}

    def save(cell: str, ids: list[str]) -> None:
        passed[cell] = ids
        write_atomic(path, json.dumps({"run": run, "passed": passed}).encode())
    p = prefix_leg(a.stage_a, tfs, a.prefix_n, BM.FROZEN.boot_seed, a.bars_dir, passed=dict(passed), save=save,
                   workers=a.prefix_workers)
    print(json.dumps({"commit": run["commit"], **p}, indent=2, default=str))
    return 0 if p["ok"] else 1


def require_label_spec(spec: BL.LabelSpec, info: Mapping[str, Any]) -> None:
    """Condition (d) of erratum item 42 (quant ruling 2026-12-21): "refuse unless BL.LabelSpec().label_hash() == both
    manifests' label_hash == literal cc164fad... and BL.LabelSpec().swap.model_dump() == the literal (a) values"."""
    got = {"runtime": spec.label_hash(), **{w: info[w]["label_hash"] for w in WINDOWS}}
    if set(got.values()) != {LABEL_HASH}:
        raise SystemExit(f"REFUSED: label hash {got} is not the signed {LABEL_HASH} (erratum 42, condition (d))")
    if spec.swap.model_dump() != SWAP_42A:
        raise SystemExit(f"REFUSED: the runtime swap {spec.swap.model_dump()} is not erratum 42 (a) {SWAP_42A}")


def prefix_code(src: str) -> dict[str, str]:
    """The AST of every top-level function, assignment and import the prefix leg reaches from `prefix_leg` and
    `prefix_complete` (by name, transitively), keyed by name. Line numbers and comments are not part of it."""
    tree = ast.parse(src)
    defs: dict[str, str] = {}
    refs: dict[str, set[str]] = {}
    for node in tree.body:
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                name = al.asname or al.name.split(".")[0]
                defs[name] = f"{getattr(node, 'module', None)}:{al.name}:{al.asname}"
                refs[name] = set()
            continue
        for name in names:
            defs[name] = ast.dump(node)
            refs[name] = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    todo, seen = ["prefix_leg", "prefix_complete"], set()
    while todo:
        name = todo.pop()
        if name in seen or name not in defs:
            continue
        seen.add(name)
        todo.extend(refs[name])
    return {k: defs[k] for k in sorted(seen)}


def require_prefix_code(run_commit: str, commit: str) -> None:
    """L1 and L2 of the quant ruling 2026-12-21: the legs ledger's commit is an ancestor of the read's; between them
    only this harness, its test and docs changed; and the prefix leg's code in this harness is the same AST at both."""
    if not (isinstance(run_commit, str) and len(run_commit) == 40 and all(c in "0123456789abcdef" for c in run_commit)):
        raise SystemExit(f"REFUSED: the legs ledger's commit {run_commit!r} is not a full 40-hex sha")
    ok = subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", run_commit, commit],
                        capture_output=True).returncode == 0
    if not ok:
        raise SystemExit(f"REFUSED: the legs commit {run_commit} is not an ancestor of the read commit {commit}")
    changed = [f for f in git("-c", "diff.renames=false", "diff", "--no-renames", "--name-only", run_commit, commit).splitlines()
               if f not in LEGS_FROM_PATHS and not f.startswith("docs/")]
    if changed:
        raise SystemExit(f"REFUSED: since the legs commit {run_commit} files beyond the harness changed: {changed}")
    old, new = (prefix_code(git("show", f"{c}:{HARNESS}")) for c in (run_commit, commit))
    differ = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    if differ:
        raise SystemExit(f"REFUSED: the prefix leg's code changed since the legs commit {run_commit}: {differ}")


def commit_time(commit: str) -> float:
    return float(git("show", "-s", "--format=%ct", commit))


def legs_running() -> list[str]:
    """L7: every `box_learn_stage_b.py legs` process on this machine (a running one still writes its ledger)."""
    ps = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
    return [x.strip() for x in ps.splitlines() if "box_learn_stage_b.py" in x and "legs" in x.split()]


def legs_from(a: argparse.Namespace, commit: str, tfs: Sequence[str]) -> tuple[dict[str, list[str]], dict[str, Any]]:
    """The legs ledger `a.legs_from` as the read's prefix-leg evidence (quant ruling 2026-12-21, L2-L7): its passed
    events and what is booked about it. Refused on any mismatch, never a fallback."""
    if running := legs_running():
        raise SystemExit(f"REFUSED: a legs process is running (its ledger still changes): {running}")
    if a.prefix_n != PREFIX_MIN:
        raise SystemExit(f"REFUSED: --legs-from is evidence at the read's size {PREFIX_MIN} only, not {a.prefix_n}")
    path = a.legs_from.expanduser().resolve()
    led = json.loads(path.read_text())
    run, passed = led.get("run") or {}, led.get("passed")
    if not isinstance(passed, dict) or not all(
            isinstance(v, list) and all(isinstance(i, str) for i in v) for v in passed.values()):
        raise SystemExit(f"REFUSED: {path} holds no per-cell list of passed events")
    require_prefix_code(str(run.get("commit")), commit)                              # L1, L2
    want = legs_run(a.stage_a, tfs, PREFIX_MIN, str(run.get("commit")))            # L3, inputs hashed now
    if run != want:
        raise SystemExit(f"REFUSED: the legs ledger's run differs from the read's in "
                         f"{sorted(k for k in want.keys() | run.keys() if run.get(k) != want.get(k))}")
    lo = min(max(2003, (WN.bounds(w)[0] - pd.Timedelta(days=WARMUP_DAYS)).year) for w in WINDOWS)
    hi = max((WN.bounds(w)[1] - pd.Timedelta(1, "ns")).year for w in WINDOWS)
    bars = [f for f in sorted(a.bars_dir.glob("xauusd_1m_dukascopy_*.parquet"))         # what _rebuild reads
            if lo <= int(f.stem.rsplit("_", 1)[1]) <= hi]
    cal = a.bars_dir / "calendar"
    cals = [cal] if cal.is_file() else sorted(cal.glob("*.parquet"))
    c5 = Path(BM.C5_RESULT)
    if not bars or not cals:
        raise SystemExit(f"REFUSED: no bar or calendar files for {lo}-{hi} under {a.bars_dir}")
    born = commit_time(run["commit"])                    # before the legs run's first write: L5, conservatively
    late = [f.name for f in (c5, *bars, *cals) if f.stat().st_mtime >= born]
    if late:
        raise SystemExit(f"REFUSED: written after the legs commit {run['commit']}: {late}")
    return passed, {"run_commit": run["commit"], "ledger_sha256": sha256(path),          # L5
                    "events_in_ledger": sum(len(v) for v in passed.values()), "c5-result": sha256(c5),
                    "bars_sha256": {f.name: sha256(f) for f in bars},
                    "calendar_sha256": {f.name: sha256(f) for f in cals}}


def input_shas(stage_a: Path, tfs: Sequence[str], registry: Path) -> dict[str, str]:
    """The sha256 of every file the read depends on (errata rev 5e item 37; written in the ledger row)."""
    names = ["manifest.json", *(f"{k}.parquet" for k in ("entries", "labels", "rows_1m")),
             *(f"{k}_{tf}.parquet" for k in ("candidates", "features") for tf in tfs)]
    return {**{f"{w}/{f}": sha256(stage_a / w / f) for w in WINDOWS for f in names},
            "registry": sha256(registry), "c5-result": sha256(Path(BM.C5_RESULT))}


def final_minutes(stage_a: Path, events: pd.DataFrame) -> dict[str, dict[str, float]]:
    """Errata rev 5e item 38, descriptive (decides nothing, no label): per T, the share of OOF candidates with no
    minute visible at their bar's close, and with the last 15 minutes or more of the bar missing."""
    vis = np.sort(epoch_ns(utc_index(pd.read_parquet(stage_a / "learn" / "rows_1m.parquet",
                                                     columns=["visible_at"])["visible_at"])))
    oof = events[events["year"].isin(BM.FROZEN.oof_years)]
    dec = epoch_ns(utc_index(oof["decision_utc"]))
    gap_min = (dec - vis[np.searchsorted(vis, dec, side="right") - 1]) / 60e9
    tf = oof["tf"].astype(str).to_numpy()
    return {t: {"n": int((tf == t).sum()), "no_minute_at_close": float((gap_min[tf == t] > 0).mean()),
                "gap_15m_or_more": float((gap_min[tf == t] >= 15).mean())} for t in sorted(set(tf))}


def permuted_labels(inp: BM.Inputs, out: BM.Outcomes) -> BM.Outcomes:
    """Whole label rows permuted within T x feasibility class (as `box_learn_model.shuffle_leg`, another seed): every
    count of rows a fit sees is the read's, no label belongs to its event."""
    cls = np.char.add(BM.feas_class(inp, with_side=False), np.where(BM.real_rows(inp.events), "|r", "|s"))
    rng = np.random.default_rng(1217)
    perm = np.arange(out.n)
    for c in np.unique(cls):
        idx = np.flatnonzero(cls == c)
        perm[idx] = rng.permutation(idx)
    return out.permuted(perm)


def read(a: argparse.Namespace) -> int:
    if a.prefix_n < PREFIX_MIN:
        raise SystemExit(f"REFUSED: --prefix-n {a.prefix_n}: the read needs at least {PREFIX_MIN} events per T")
    return _read(a, list(BM.PRIMARY_TFS), rehearsal=False)


def rehearse(a: argparse.Namespace) -> int:
    """The read path on permuted labels (quant ruling 2026-12-17, condition 5), in a folder named `rehearsal` with its
    own ledger: no statistic of a real label is computed. `--fold` times one walk-forward fold instead."""
    if "rehearsal" not in a.out.parts or a.ledger.expanduser().resolve().parent != a.out:
        raise SystemExit("REFUSED: a rehearsal writes to a folder named rehearsal, its ledger inside it")
    tfs = [t for t in a.tfs.split(",") if t]
    return _rehearse_fold(a, tfs) if a.fold else _read(a, tfs, rehearsal=True)


def _rehearse_fold(a: argparse.Namespace, tfs: list[str]) -> int:
    """One fold of the read at its real row counts, the unpermuted outcomes kept in memory beside the permuted ones as
    the shuffle and truncation legs do. Prints timings and NN epochs only."""
    ms = BM.FROZEN
    timing: dict[str, float] = {}
    t0 = time.perf_counter()

    def tick(name: str) -> None:
        nonlocal t0
        timing[name] = round(time.perf_counter() - t0, 1)
        log(f"{name}: {timing[name]} s")
        t0 = time.perf_counter()
    inp, out, _ = load(a.stage_a, tfs, BL.LabelSpec(), False, c5_required=True)
    shuf = permuted_labels(inp, out)
    tick("load_s")
    tr = np.flatnonzero(BM.train_mask(inp.events, a.fold, ms))
    BM._selection(inp.take(tr), shuf.take(tr), ms, ms.boot_seed + a.fold, a.threads)         # memoised for the fits
    tick("selection_s")
    gbm = BM.walk_forward(inp, shuf, ms, "lightgbm", years=(a.fold,), threads=a.threads, keep_train=True)
    tick("lightgbm_s")
    nn = BM.walk_forward(inp, shuf, ms, "nn", years=(a.fold,), threads=a.threads, keep_train=True)
    tick("nn_5_seeds_s")
    BM.interaction_report(gbm, inp, ms, a.threads)
    tick("shap_s")
    BM.interaction_report(nn, inp, ms, a.threads)
    tick("friedman_h_s")
    res = {"mode": "rehearse-fold", "fold": a.fold, "tfs": tfs, "threads": a.threads, "train_events": int(len(tr)),
           "train_rows": int((inp.mask[tr] & np.isfinite(out._a["atr"][tr])).sum()), "events": int(len(inp.events)),
           "nn_epochs": [f.epochs for f in nn.models[a.fold][1]], "timing_s": timing}
    a.out.mkdir(parents=True, exist_ok=True)
    write_atomic(a.out / f"fold-{a.fold}.json", json.dumps(res, indent=2).encode())
    print(json.dumps(res, indent=2))
    return 0


def preflight() -> None:
    """Every learner fits once on made-up data, through the same interpreter and worker processes as the read. Runs
    before anything is loaded or booked: on 2026-12-24 an environment without torch died after the one resume was
    booked. Refused on any failure; no market row is read."""
    try:
        import lightgbm as lgb
        import shap  # noqa: F401  (the B7 report)

        from goldbot.research import box_learn_nn as NN
        rng = np.random.default_rng(0)
        n, k = 64, BM.N_TPL
        x = rng.normal(size=(n, 39)).astype(np.float32)
        lgb.train({"verbosity": -1, "num_threads": 1}, lgb.Dataset(x, rng.normal(size=n)), 2)
        b = NN.Batch(x=x, y=rng.normal(size=(n, k)).astype(np.float32), m=np.ones((n, k), bool),
                     fill_y=np.ones((n, 2), np.float32), fill_k=np.ones((n, 2), bool),
                     aux=np.ones((n, 6), np.float32), aux_k=np.ones((n, 6), bool))
        got = NN.fit_many(b, None, BM.FROZEN.model_copy(update={"nn_max_epochs": 1}), (0,), threads=1)
        if len(got) != 1 or not all(np.isfinite(v).all() for v in got[0].state.values()):
            raise RuntimeError("the NN fit returned no finite weights")
    except Exception as exc:
        raise SystemExit(f"REFUSED: preflight failed, nothing was loaded or booked: {exc!r}\n"
                         "run it with `uv run --extra dl`") from exc
    log("preflight: LightGBM, shap and the NN worker run in this environment")


def _read(a: argparse.Namespace, tfs: list[str], *, rehearsal: bool) -> int:
    verdict = a.out / "history_read.json"
    if verdict.exists():
        raise SystemExit(f"REFUSED: {verdict} exists, the read has its verdict")
    preflight()
    commit = clean_commit()
    a.out.mkdir(parents=True, exist_ok=True)
    spec, ms = BL.LabelSpec(), BM.FROZEN
    shas = input_shas(a.stage_a, tfs, a.registry)
    rows = [json.loads(x) for x in Path(a.registry).read_text().splitlines() if x.strip()]
    BM.require_k_booked(rows, tfs)
    BM.require_k_booked(rows, ("all",), ("rules",))          # the combination read's K row
    from goldbot.research.registry import n_trials_effective
    k_eff = n_trials_effective(rows)
    legs = legs_from(a, commit, tfs) if a.legs_from else None
    log(f"read: commit {commit}, loading the fit windows {tfs}")
    inp, out, info = load(a.stage_a, tfs, spec, False, c5_required=True)      # refused without the C5 result
    require_label_spec(spec, info)
    if any(v.get("features_stub") for v in info.values() if isinstance(v, dict)):
        raise SystemExit("REFUSED: a features file is missing; the read never runs on a stub")
    read_hash = info["read_hash"]
    if rehearsal:
        out, read_hash = permuted_labels(inp, out), PERMUTED + read_hash
    key = BM.read_key(inp, ms, family=BM.FAMILY_MODEL, window="learn", label_hash=read_hash)
    log(f"read: key {key}")
    prior = [r for r in WN.read_ledger(a.ledger) if r.get("family") == BM.FAMILY_MODEL
             and r.get("window") == WN.Window.LEARN.value]
    if prior and (len(prior) > 1 or prior[0].get("key") != key):    # record_read_once would refuse after the legs
        raise SystemExit(f"REFUSED: the ledger already holds {[(r.get('status'), r.get('key')) for r in prior]}; "
                         f"key {key} has no resume left there")
    log("read: fill leg")
    f = fill_leg(a.stage_a, tfs, spec)
    log(f"read: prefix leg ({a.prefix_n} events per T)")
    p = prefix_leg(a.stage_a, tfs, a.prefix_n, ms.boot_seed, a.bars_dir, passed=legs[0] if legs else None,
                   workers=a.prefix_workers)
    log("read: upstream PIT tests")
    u = upstream()
    data = BM.DataLegs(fill_ok=f["ok"], prefix_ok=prefix_complete(p, tfs, a.prefix_n, inp.excluded),
                       upstream_ok=u["ok"], detail={"fill": f, "prefix": p, "upstream": u,
                                                    "final_minutes": final_minutes(a.stage_a, inp.events)})
    detail = data.model_dump_json()                                  # it must serialise, before anything is booked
    if not (data.fill_ok and data.prefix_ok and data.upstream_ok):      # nothing booked: the look is not spent
        raise SystemExit(f"REFUSED before booking: a data leg failed: {detail}")
    if (clean_commit(), input_shas(a.stage_a, tfs, a.registry)) != (commit, shas) or key != BM.read_key(
            inp, ms, family=BM.FAMILY_MODEL, window="learn", label_hash=read_hash):
        raise SystemExit("REFUSED before booking: the commit, the code or an input changed during the data legs")
    if legs and legs_from(a, commit, tfs) != legs:                     # L7: the ledger, bars and calendar too
        raise SystemExit("REFUSED before booking: the legs ledger or an input changed during the data legs")
    log("read: booking the read key")
    evidence: dict[str, Any] = {"git_commit": commit, "inputs_sha256": shas}
    if legs:
        evidence["legs_from"] = legs[1]
    WN.record_read_once(a.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key, **evidence}, resume_key=key)
    hr, gbm, nn = BM.history_read(inp, out, ms, registry_rows=rows, ledger=a.ledger, booked_read=key,
                                  label_hash=read_hash, k_eff=k_eff, data_legs=data, threads=a.threads, log=log)
    write_atomic(verdict, hr.model_dump_json(indent=2).encode())
    winners = {tf: w for tf, w in hr.winners.items() if w}
    if rehearsal and not winners:
        winners = {tfs[0]: "rehearsal"}                             # noise has no winner: the PASS rows still run
    if winners:                                                    # test_old opens only after a learn PASS (B6)
        WN.record_learn_pass(a.ledger, BM.FAMILY_MODEL, read_key=key, cells=winners)
    log(f"read: verdict in {verdict}")
    try:
        write_atomic(a.out / "decisions.pkl", pickle.dumps({"lightgbm": gbm, "nn": nn}))
    except Exception as exc:                                       # they are still in memory for the steps below
        log(f"saving the decisions failed: {exc!r}")
    rkey = BM.read_key(inp, ms, family=BM.FAMILY_RULES, window="learn", label_hash=read_hash)
    WN.record_read_once(a.ledger, BM.FAMILY_RULES, "learn", ref={"read_key": rkey, **evidence}, resume_key=rkey)
    # per T: the NN's actions where its seed gate passed, LightGBM's where the NN is UNSTABLE (section B3)
    stable = {tf for tf, ok in hr.seed_gate.passed.items() if ok}
    r_nn = BM.rules_read(nn, inp, out, ms, ledger=a.ledger, booked_read=rkey, label_hash=read_hash)
    r_gb = BM.discover_rules(gbm, inp, out, ms)
    merged = [r for r in r_nn.rules if r.tf in stable] + [r for r in r_gb.rules if r.tf not in stable]
    merged.sort(key=lambda r: -(r.train_net_r if r.train_net_r is not None else -np.inf))
    rules = BM.RuleRead(source=f"nn:{sorted(stable)} lightgbm:{sorted(set(tfs) - stable)}",
                        rules=tuple(merged[:ms.rule_cap]))
    try:
        aids = BM.interaction_report(gbm, inp, ms, a.threads)      # shap TreeExplainer, 2,000 training rows (B7)
        rules = rules.model_copy(update={"shap_main": aids.get("shap_main", {}),
                                         "shap_interaction": aids.get("shap_interaction", {})})
    except Exception as exc:                                       # descriptive: never costs the rules
        log(f"SHAP (descriptive) failed: {exc!r}")
    write_atomic(a.out / "rules_read.json", rules.model_dump_json(indent=2).encode())
    if winners:
        WN.record_learn_pass(a.ledger, BM.FAMILY_RULES, read_key=rkey, cells=winners)
    log(f"wrote {a.out}/history_read.json and rules_read.json")
    # after the read, not part of it: Friedman H (NN, 2,000 rows), descriptive only
    try:
        h = BM.interaction_report(nn, inp, ms, a.threads)
        write_atomic(a.out / "friedman_h.json", json.dumps(h, indent=2, default=str).encode())
    except Exception as exc:                                       # never touches the read's outputs
        log(f"Friedman H (descriptive) failed: {exc!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("smoke", "legs", "rehearse", "read"):
        s = sub.add_parser(name)
        s.add_argument("--stage-a", type=Path, default=STAGE_A)
        s.add_argument("--out", type=Path, default=OUT)
        s.add_argument("--bars-dir", type=Path, default=BARS)
        s.add_argument("--threads", type=int, default=8 if name == "smoke" else 2,
                       help="2 on a 16 GB Mac: one stability-selection worker holds about 3.5 GB")
        s.add_argument("--prefix-n", type=int, default={"smoke": 3, "rehearse": 24}.get(name, PREFIX_MIN))
        if name == "smoke":
            s.add_argument("--tfs", default="4h")
            s.add_argument("--stub-features", action="store_true")
            s.add_argument("--skip-main", action="store_true", help="one LightGBM fold only (main steps timed already)")
            s.add_argument("--skip-h", action="store_true", help="skip the Friedman H timing")
        elif name == "rehearse":
            s.add_argument("--tfs", default="4h")
            s.add_argument("--fold", type=int, help="time one walk-forward fold of this year instead of the read path")
        if name in ("rehearse", "read"):
            s.add_argument("--registry", type=Path, required=True)
            s.add_argument("--ledger", type=Path, required=True)
            s.set_defaults(legs_from=None)
        if name == "read":
            s.add_argument("--legs-from", type=Path, help="a legs-passed.json: its passed events are the prefix "
                           "leg's evidence under the quant ruling 2026-12-21 (L1-L7); the rest are rebuilt")
        if name != "smoke":
            s.add_argument("--prefix-workers", type=int, default=PREFIX_WORKERS, help="about 1.2 GB each")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)          # type: ignore[union-attr]  # progress visible under `> log`
    sys.stderr.reconfigure(line_buffering=True)          # type: ignore[union-attr]
    a.out = a.out.expanduser().resolve()
    if ROOT in a.out.parents or a.out == ROOT:
        raise SystemExit("REFUSED: --out inside the repository (ADR 0048)")
    return {"smoke": smoke, "legs": legs, "rehearse": rehearse, "read": read}[a.mode](a)


if __name__ == "__main__":
    raise SystemExit(main())
