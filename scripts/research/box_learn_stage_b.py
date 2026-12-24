"""box-learn-v2 Stage B: fit and read one tuning round (docs/research/prereg-2026-12-24-box-learn-v2.md; quant ruling
docs/research/ruling-2026-12-24-box-learn-rounds.md). Mac CPU, zero spend; reads the rows built by box_learn_stage_a.py,
box_learn_features_build.py and box_learn_synth_build.py under ~/tmp/box-learn/v2.

    # the per-event prefix leg alone (no label, nothing booked); a killed run resumes where it stopped
    uv run --extra dl python scripts/research/box_learn_stage_b.py legs --out ~/tmp/box-learn/v2/legs
    # the whole read path on PERMUTED labels, scratch ledger and outputs; --fold YEAR: one walk-forward fold, timed
    uv run --extra dl python scripts/research/box_learn_stage_b.py rehearse --registry <copy> \\
        --ledger ~/tmp/box-learn/v2/rehearsal/<name>/ledger.jsonl --out ~/tmp/box-learn/v2/rehearsal/<name>
    # the round's read (its K rows booked by the evaluator on the registry of record)
    uv run --extra dl python scripts/research/box_learn_stage_b.py read --registry <registry> --ledger <ledger> \\
        --rehearsal ~/tmp/box-learn/v2/rehearsal/<name>/rehearsal.json [--legs-from ~/tmp/box-learn/v2/legs/legs-passed.json]
    # after a crash in the scoring: the same statistics from the saved decisions, nothing refitted
    uv run --extra dl python scripts/research/box_learn_stage_b.py rescore --registry <registry> --ledger <ledger>

`read` is refused on a dirty tree, on a draft card, on a verdict already written, on any ledger but the one of record
(`LEDGER`, with the v1 rows), without a completed rehearsal of the same commit, lock file and inputs, below 500 real and
100 synthetic prefix events per T, on a label spec other than the signed one and on any failed data leg, all before the
round is started; so is an environment that cannot fit either learner (`preflight`). The key covers the commit and the
sha256 of every input. Then the model leak legs (booleans only; a failed one closes the key as NOT_READY) and the fits.
The decisions are saved, the `scoring` row spends the look, only then is anything scored, and the `verdict` row closes
the round. A crash before the look may be rerun under the identical key; a repair of the code before the look starts a
new key with `--quant-note`, a committed file signed by the quant. After the look only `rescore` is left, once, on
unchanged inputs; a repair then may touch the scoring code alone, never the rules it is read by (quant review
2026-12-24). A crash after the verdict row leaves `rescore` the combination table only.
A rehearsal runs on labels moved between events and of random sign, and writes no outcome statistic.
`--legs-from`: the prefix leg's evidence may come from a `legs` ledger (quant ruling 2026-12-21, L1-L7): the events it
passed are not rebuilt again, the rest are, and the read refuses unless the ledger's commit is an ancestor whose prefix
code is the same, its run key (commit, size 500, seed, input sha256s) is the read's, no `legs` process runs and no C5,
bar or calendar file is newer than that commit.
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
from goldbot.research import box_learn_synth as BS  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

V2 = Path.home() / "tmp" / "box-learn" / "v2"
STAGE_A = V2 / "stage-a"
SYNTH = V2 / "synth"
OUT = V2 / "stage-b"
BARS = Path.home() / "myproject" / "goldbot" / "raw"
WINDOWS = ("learn_old", "learn")
WINDOW_TFS = {"learn_old": BM.LEARN_OLD_TFS, "learn": BM.PRIMARY_TFS}         # v2 ruling section 3
PREFIX_WORKERS = 6
SYNTH_MIN = 100                                     # quant review 2026-12-24, change 8: synthetic events per T
PREFIX_MIN = 500                                    # errata rev 5e item 36: seeded events per T in the binding read
WARMUP_DAYS = 560                                   # = box_learn_stage_a.WARMUP_DAYS
UPSTREAM = ("tests/test_box_learn.py", "tests/test_box_learn_features.py", "tests/test_key_levels.py",
            "tests/test_box_learn_synth.py")
LEVEL_COLS = tuple(c for c in BC.DECISION_COLS if c != "event_id")       # event_id is the key the rows are matched on
FEATURE_KEYS = ["decision_utc", "side", "tf", "level"]                    # what the Stage A feature build passed
PERMUTED = "REHEARSAL-PERMUTED|"                    # in every rehearsal's label hash: its key is never the read's
HARNESS = "scripts/research/box_learn_stage_b.py"
# v2 card section 4 (condition (d) of v1 erratum 42): the label spec the labels were built under (all four manifests)
# and its swap, shorts at 20 USD a lot; config.py is not in box_learn_model.CODE_FILES, so the read
# key alone would not see a runtime spec that drifted from them
LABEL_HASH = "09139d120a9a02e05b6c1008a1689b0a7905d674fdd122d3f1387de0bf8c66b6"
SWAP_V2 = {"long_usd_per_lot": -60.0, "short_usd_per_lot": -20.0, "triple_weekday": 2, "server_tz": "Europe/Athens",
            "contract_oz": 100.0, "ref_price_usd": 3900.0, "seven_night": False}
# the ledger of record: this file, beginning with the rows it held when v1 closed (their sha256)
LEDGER = Path.home() / "tmp" / "box-learn" / "stage-b" / "official" / "window_reads.jsonl"
LEDGER_HEAD = (4, "92d93a4b6b9c6a477ea6a03886a7646edabe1d0520da5df9bcec4f62087e8ff5")
MODEL = "goldbot/research/box_learn_model.py"
# after the look a repair may touch these definitions alone: never `verdict`, `keep_test`, `nominee`, a constant or a fit
# (nor the controls and bounds the rules rest on: a repair of those needs a new ruling)
SCORING_CODE = {MODEL: {"score", "score_round", "_win_rates", "_dsr", "_mix", "CellStats", "HistoryRead",
                        "combination_table", "discover_rules", "_leaf_rules", "_match", "_snap", "Rule", "RuleRead",
                        "interaction_report", "friedman_h", "_sample_rows"},
                HARNESS: {"rescore", "_report", "_rules"}}
SIGNED = "Signed: quant-reviewer"
# L1: what may differ between the legs ledger's commit and the read's (docs/ covers the card errata and fragments)
LEGS_FROM_PATHS = (HARNESS, "tests/test_box_learn_stage_b.py")


def cells_of(tfs: Sequence[str]) -> list[tuple[str, str]]:
    """The (window, T) cells holding rows."""
    return [(w, tf) for w in WINDOWS for tf in tfs if tf in WINDOW_TFS[w]]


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


def inside_seal(inp: BM.Inputs, out: BM.Outcomes) -> tuple[BM.Inputs, BM.Outcomes, int]:
    """Without the rows whose label horizon reaches 2018-01-01 (v1 card B4: horizons before 2018), and how many they
    were. The horizon is decision-time arithmetic and the entry's deadline, never a result. `BM.assert_fit_windows`
    still refuses any that is left, and an unknown horizon is left for it."""
    late = np.asarray(utc_index(inp.events["horizon_end_utc"]) >= BM.SEAL)
    if not late.any():
        return inp, out, 0
    keep = np.flatnonzero(~late)
    return inp.take(keep), out.with_rows(keep), int(late.sum())


def load(stage_a: Path, synth: Path, tfs: list[str], spec: BL.LabelSpec, *, c5_required: bool
         ) -> tuple[BM.Inputs, BM.Outcomes, dict[str, Any]]:
    """The real rows of every window and the synthetic rows beside them (`synthetic` = True on the events)."""
    failed = BM.c5_failed(BM.C5_RESULT, required=c5_required)      # quant ruling 3: D columns failing C5 NaN at every T
    parts: list[tuple[BM.Inputs, BM.Outcomes]] = []
    info: dict[str, Any] = {}
    for w in WINDOWS:
        for root, fake in ((stage_a, False), (synth, True)):
            mine = [tf for tf in tfs if tf in WINDOW_TFS[w] and (not fake or tf in BS.SHIFTS_H)]
            if not mine:
                continue
            d = root / w
            man = json.loads((d / "manifest.json").read_text())
            if bool(man.get("synthetic")) != fake or man["window"] != w:
                raise SystemExit(f"REFUSED: {d} is not the {'synthetic' if fake else 'real'} build of {w}")
            feats = {tf: BM.mask_at(BM.apply_c5(pd.read_parquet(d / f"features_{tf}.parquet"), failed), tf)
                     for tf in mine}
            inp, out, i = BM.load_window(d, mine, feats, spec)
            inp, out, i["dropped_past_seal"] = inside_seal(inp, out)
            inp.events["synthetic"] = fake
            info[f"synth/{w}" if fake else w] = {**i, "label_hash": man["label_hash"]}
            parts.append((inp, out))
    inp, out = BM.concat(parts)
    inp = dataclasses.replace(inp, excluded=tuple(failed))          # quant pre-read fix 1: C5 columns never selected
    hashes = {v["label_hash"] for v in info.values()}
    if len(hashes) != 1:
        raise SystemExit(f"REFUSED: the windows carry different label hashes {sorted(hashes)}")
    info["label_hash"] = hashes.pop()
    info["c5_failed"] = list(failed)
    BM.assert_fit_windows(inp.events)                               # refused here, not after the data legs
    info["read_hash"] = f"{info['label_hash']}|c5:{','.join(failed)}"      # the C5 list is part of what is read
    return inp, out, info


def fill_leg(stage_a: Path, synth: Path, tfs: list[str], spec: BL.LabelSpec) -> dict[str, Any]:
    res = {}
    for tag, root, w in [*(("", stage_a, w) for w in WINDOWS), *(("synth/", synth, w) for w in WINDOWS)]:
        d, mine = root / w, [t for v, t in cells_of(tfs) if v == w and (not tag or t in BS.SHIFTS_H)]
        if not mine:
            continue
        cands = pd.concat([pd.read_parquet(d / f"candidates_{tf}.parquet",
                                           columns=["event_id", "tf", "side", "decision_utc"]) for tf in mine])
        ent = pd.read_parquet(d / "entries.parquet")
        ent = ent[ent["tf"].isin(mine)]
        rows = pd.read_parquet(d / "rows_1m.parquet")
        res[tag + w] = BM.fill_leg(cands, ent, rows, spec,
                             delay_s=lambda tf, dec: A.send_delay_s(f"BXL{tf}", tf, dec))
    return {"ok": all(r["ok"] for r in res.values()), **res}


def prefix_leg(stage_a: Path, tfs: Sequence[str], n: int, seed: int, bars_dir: Path, *,
               passed: Mapping[str, list[str]] | None = None,
               save: Callable[[str, list[str]], None] | None = None, workers: int | None = None,
               synth: Path | None = None, n_synth: int = 0) -> dict[str, Any]:
    """Per-event prefix truncation (section B4, errata rev 5e item 36): `n` seeded events per T over both fit windows,
    every decision-time candidate column and every POOL column C5 does not mask rebuilt from the minutes (and calendar
    rows) known at each decision, bit-identical. `passed`: per cell (window/T), the events an earlier run found
    identical, not checked again; `save` gets that list after each event. `synth`: also `n_synth` seeded synthetic
    events per T, rebuilt on their shifted clock (cells synth/window/T)."""
    masked = BM.c5_failed(BM.C5_RESULT, required=False)            # no C5 result: nothing is masked, all compared
    calendar = read_us_calendar_files(bars_dir / "calendar")
    res: dict[str, Any] = {}
    rng = np.random.default_rng(seed)
    rng_synth = np.random.default_rng(seed + 1)                     # its own draw: the real picks do not move
    for tag, root, tf in [*(("", stage_a, tf) for tf in tfs),
                          *(("synth/", synth, tf) for tf in tfs if synth and n_synth and tf in BS.SHIFTS_H)]:
        assert root is not None
        size, draw = (n_synth, rng_synth) if tag else (n, rng)
        sizes = {w: len(pd.read_parquet(root / w / f"candidates_{tf}.parquet", columns=["event_id"]))
                 for w, t in cells_of([tf]) for _ in [t]}
        pick_all = np.sort(draw.choice(sum(sizes.values()), size=min(size, sum(sizes.values())), replace=False))
        off = 0
        for w in sizes:
            mine = pick_all[(pick_all >= off) & (pick_all < off + sizes[w])] - off
            off += sizes[w]
            cell = f"{tag}{w}/{tf}"
            if len(mine):
                done = list((passed or {}).get(cell, []))
                log(f"prefix leg {cell}: {len(mine)} events, {len(done)} of them passed in an earlier run")
                res[cell] = _prefix_cell(root, w, tf, mine, bars_dir, calendar, masked, done,
                                         functools.partial(save, cell) if save else None, workers or PREFIX_WORKERS)
                log(f"prefix leg {cell}: {res[cell]}")
    return {"ok": all(v["ok"] for v in res.values()), **res}


def prefix_complete(p: Mapping[str, Any], tfs: Sequence[str], n: int, masked: Sequence[str], n_synth: int = 0) -> bool:
    """Every window x T cell passed, over every decision column and unmasked POOL column, `n` events per T and
    `n_synth` synthetic ones per T that has them."""
    want = (len(LEVEL_COLS), len(BF.POOL) - len(masked))
    for tag, tf, size in [*(("", tf, n) for tf in tfs),
                          *(("synth/", tf, n_synth) for tf in tfs if n_synth and tf in BS.SHIFTS_H)]:
        cells = [p.get(f"{tag}{w}/{t}") for w, t in cells_of([tf])]
        if not all(c and c["ok"] and (c["level_columns"], c["feature_columns"]) == want for c in cells):
            return False
        if sum(c["events"] for c in cells if c) != size:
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
    end = dec + pd.Timedelta(1, "ns")
    try:
        if "shift_h" in c.columns:                                 # a synthetic row: T's bars on its own clock
            h = int(c.loc[i, "shift_h"])
            lev = BS.candidates(cut, tf, h, dec, end, as_of=dec).set_index("event_id")
            f = BS.features(c.loc[[i], FEATURE_KEYS], cut, known, tf, h)
        else:
            lev = BC.build_candidates(cut, tf, dec, end, as_of=dec).set_index("event_id")
            f = BF.build_features(c.loc[[i], FEATURE_KEYS], cut, calendar=known)
    except Exception as exc:
        raise RuntimeError(f"prefix leg: the {tf} event {i} ({dec}) did not rebuild: {exc!r}") from exc
    return pd.concat([lev.reindex([i])[list(LEVEL_COLS)], f[pool].add_prefix("feature:")], axis=1)


def upstream() -> dict[str, Any]:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly", *UPSTREAM], cwd=ROOT,
                       capture_output=True, text=True)
    return {"ok": p.returncode == 0, "tail": p.stdout.strip().splitlines()[-1:] if p.stdout else []}


def legs_run(stage_a: Path, tfs: Sequence[str], n: int, commit: str, synth: Path, n_synth: int) -> dict[str, Any]:
    """The run key of a legs ledger: the events it saved are evidence only under this commit, size, seed and inputs."""
    return {"commit": commit, "n": n, "n_synth": n_synth, "seed": BM.FROZEN.boot_seed,
            "inputs_sha256": {f"{tag}{w}/{k}_{tf}": sha256(root / w / f"{k}_{tf}.parquet")
                              for tag, root in (("", stage_a), ("synth/", synth)) for w, tf in cells_of(tfs)
                              if not tag or (n_synth and tf in BS.SHIFTS_H) for k in ("candidates", "features")}}


def legs(a: argparse.Namespace) -> int:
    """The prefix leg alone, at the read's own seed and size: no label, no booking. Each event found identical is
    saved per cell, so a killed run resumes where it stopped under the same commit, size and input files. A ledger of
    another run that holds passed events is refused, never reset (quant ruling 2026-12-21, gap 1: it may be the read's
    `--legs-from` evidence); move it aside or pass another --out."""
    tfs = list(BM.PRIMARY_TFS)
    run = legs_run(a.stage_a, tfs, a.prefix_n, clean_commit(), a.synth, a.prefix_synth_n)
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
                   workers=a.prefix_workers, synth=a.synth, n_synth=a.prefix_synth_n)
    print(json.dumps({"commit": run["commit"], **p}, indent=2, default=str))
    return 0 if p["ok"] else 1


def require_label_spec(spec: BL.LabelSpec, info: Mapping[str, Any]) -> None:
    """Refuse unless the runtime label spec and every loaded build carry the signed LABEL_HASH, and the runtime swap is
    the card's."""
    got = {"runtime": spec.label_hash(), **{k: v["label_hash"] for k, v in info.items() if isinstance(v, dict)}}
    if set(got.values()) != {LABEL_HASH}:
        raise SystemExit(f"REFUSED: label hash {got} is not the signed {LABEL_HASH}")
    if spec.swap.model_dump() != SWAP_V2:
        raise SystemExit(f"REFUSED: the runtime swap {spec.swap.model_dump()} is not the card's {SWAP_V2}")


def definitions(src: str) -> tuple[dict[str, str], dict[str, set[str]]]:
    """The AST of every top-level definition by name (any other statement under its own text), and the names each uses.
    Line numbers and comments are not part of it."""
    defs: dict[str, str] = {}
    refs: dict[str, set[str]] = {}
    for node in ast.parse(src).body:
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
        dump = ast.dump(node)
        is_doc = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        for name in names or ([] if is_doc else [f"<{dump[:300]}>"]):
            defs[name] = defs.get(name, "") + dump                 # defined twice: both count
            refs[name] = refs.get(name, set()) | {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    return defs, refs


def prefix_code(src: str) -> dict[str, str]:
    """`definitions` the prefix leg reaches from `prefix_leg` and `prefix_complete` (by name, transitively)."""
    defs, refs = definitions(src)
    todo, seen = ["prefix_leg", "prefix_complete"], set()
    while todo:
        name = todo.pop()
        if name in seen or name not in defs:
            continue
        seen.add(name)
        todo.extend(refs[name])
    return {k: defs[k] for k in sorted(seen)}


def signed_note(path: Path | None, commit: str, key: str, ledger: Path) -> dict[str, str]:
    """A note of the quant's: a file under docs/research of the read's own commit that carries SIGNED on a line and the
    full `key` it gives up or re-scores. It works once: a note the ledger holds already is refused."""
    if path is None:
        raise SystemExit("REFUSED: this needs --quant-note, a committed file signed by the quant")
    p = path.expanduser().resolve()
    if ROOT / "docs" / "research" not in p.parents:
        raise SystemExit(f"REFUSED: the note {p} is not under docs/research")
    rel = str(p.relative_to(ROOT))
    got = subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{rel}"], capture_output=True)
    if got.returncode or got.stdout != p.read_bytes():
        raise SystemExit(f"REFUSED: the note {rel} is not committed")
    if not any(x.startswith(SIGNED) for x in got.stdout.decode().splitlines()):
        raise SystemExit(f"REFUSED: the note {rel} carries no line '{SIGNED} ...'")
    if key not in got.stdout.decode():
        raise SystemExit(f"REFUSED: the note {rel} does not name the key {key}")
    sha = hashlib.sha256(got.stdout).hexdigest()
    if any(((r.get("ref") or {}).get("quant_note") or {}).get("sha256") == sha for r in WN.read_ledger(ledger)):
        raise SystemExit(f"REFUSED: the note {rel} was used already")
    return {"path": rel, "sha256": sha}


def require_scoring_repair(booked: str, commit: str) -> None:
    """After the look: `commit` descends from the booked one and between them only docs, tests and the definitions of
    SCORING_CODE changed."""
    if subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", booked, commit],
                      capture_output=True).returncode:
        raise SystemExit(f"REFUSED: the booked commit {booked} is not an ancestor of {commit}")
    changed = git("-c", "diff.renames=false", "diff", "--no-renames", "--name-only", booked, commit).splitlines()
    if other := [f for f in changed if f not in SCORING_CODE and not f.startswith(("docs/", "tests/"))]:
        raise SystemExit(f"REFUSED: files beyond the scoring code changed since the look: {other}")
    for f, allowed in SCORING_CODE.items():
        old, new = (definitions(git("show", f"{c}:{f}"))[0] for c in (booked, commit))
        if bad := sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k) and k not in allowed):
            raise SystemExit(f"REFUSED: {f} changed since the look beyond its scoring code: {bad}")


def require_ledger(path: Path) -> None:
    """The ledger of record and no other: a copy or a new file would give the round a second look."""
    n, want = LEDGER_HEAD
    if path.expanduser().resolve() != LEDGER.resolve():
        raise SystemExit(f"REFUSED: {path} is not the ledger of record {LEDGER}")
    head = b"".join(LEDGER.read_bytes().splitlines(keepends=True)[:n]) if LEDGER.exists() else b""
    if hashlib.sha256(head).hexdigest() != want:
        raise SystemExit(f"REFUSED: {LEDGER} does not begin with the {n} rows it held when v1 closed")


def require_rehearsal(path: Path | None, commit: str, inputs: Mapping[str, str]) -> dict[str, str]:
    """A completed rehearsal of the whole path at this commit, lock file and input files."""
    if path is None or not path.expanduser().exists():
        raise SystemExit("REFUSED: the read needs --rehearsal, the rehearsal.json of a completed rehearsal")
    p = path.expanduser()
    got = json.loads(p.read_text())
    if got.get("completed") is not True or got.get("commit") != commit or got.get("inputs_sha256") != dict(inputs):
        raise SystemExit(f"REFUSED: {p} is not a completed rehearsal of commit {commit} on these inputs")
    return {"rehearsal_sha256": sha256(p)}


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
    if (a.prefix_n, a.prefix_synth_n) != (PREFIX_MIN, SYNTH_MIN):
        raise SystemExit(f"REFUSED: --legs-from is evidence at the read's size {PREFIX_MIN} and {SYNTH_MIN} only, not "
                         f"{a.prefix_n} and {a.prefix_synth_n}")
    path = a.legs_from.expanduser().resolve()
    led = json.loads(path.read_text())
    run, passed = led.get("run") or {}, led.get("passed")
    if not isinstance(passed, dict) or not all(
            isinstance(v, list) and all(isinstance(i, str) for i in v) for v in passed.values()):
        raise SystemExit(f"REFUSED: {path} holds no per-cell list of passed events")
    require_prefix_code(str(run.get("commit")), commit)                              # L1, L2
    want = legs_run(a.stage_a, tfs, PREFIX_MIN, str(run.get("commit")), a.synth, SYNTH_MIN)            # L3, inputs hashed now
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


def input_shas(stage_a: Path, synth: Path, tfs: Sequence[str], registry: Path) -> dict[str, str]:
    """The sha256 of every file the read depends on (v1 errata rev 5e item 37; written in the ledger row)."""
    out = {"registry": sha256(registry), "c5-result": sha256(Path(BM.C5_RESULT)), "uv.lock": sha256(ROOT / "uv.lock")}
    for root, tag, of in ((stage_a, "", tfs), (synth, "synth/", [t for t in tfs if t in BS.SHIFTS_H])):
        for w in dict.fromkeys(w for w, _ in cells_of(of)):
            names = ["manifest.json", *(f"{k}.parquet" for k in ("entries", "labels", "rows_1m")),
                     *(f"{k}_{t}.parquet" for v, t in cells_of(of) if v == w for k in ("candidates", "features"))]
            out |= {f"{tag}{w}/{f}": sha256(root / w / f) for f in names}
    return out


def final_minutes(stage_a: Path, events: pd.DataFrame) -> dict[str, dict[str, float]]:
    """Errata rev 5e item 38, descriptive (decides nothing, no label): per T, the share of OOF candidates with no
    minute visible at their bar's close, and with the last 15 minutes or more of the bar missing."""
    vis = np.sort(epoch_ns(utc_index(pd.read_parquet(stage_a / "learn" / "rows_1m.parquet",
                                                     columns=["visible_at"])["visible_at"])))
    oof = events[events["year"].isin(BM.FROZEN.oof_years) & BM.real_rows(events)]
    dec = epoch_ns(utc_index(oof["decision_utc"]))
    gap_min = (dec - vis[np.searchsorted(vis, dec, side="right") - 1]) / 60e9
    tf = oof["tf"].astype(str).to_numpy()
    return {t: {"n": int((tf == t).sum()), "no_minute_at_close": float((gap_min[tf == t] > 0).mean()),
                "gap_15m_or_more": float((gap_min[tf == t] >= 15).mean())} for t in sorted(set(tf))}


def permuted_labels(inp: BM.Inputs, out: BM.Outcomes) -> BM.Outcomes:
    """Whole label rows permuted within T x feasibility class (as `box_learn_model.shuffle_leg`, another seed), then each
    event's net fields given a random sign: every count of rows a fit sees is the read's, no label belongs to its event
    and no class keeps its real average (quant review 2026-12-24, change 2)."""
    cls = np.char.add(BM.feas_class(inp, with_side=False), np.where(BM.real_rows(inp.events), "|r", "|s"))
    rng = np.random.default_rng(1217)
    perm = np.arange(out.n)
    for c in np.unique(cls):
        idx = np.flatnonzero(cls == c)
        perm[idx] = rng.permutation(idx)
    got = out.permuted(perm)
    sign = rng.choice([-1.0, 1.0], size=out.n)[:, None]
    return BM.Outcomes(**{**got._a, **{k: got._a[k] * sign for k in ("atr", "r", "usd", "stress_atr", "stress_r")}})


def read(a: argparse.Namespace) -> int:
    if a.prefix_n < PREFIX_MIN:
        raise SystemExit(f"REFUSED: --prefix-n {a.prefix_n}: the read needs at least {PREFIX_MIN} events per T")
    if a.prefix_synth_n < SYNTH_MIN:
        raise SystemExit(f"REFUSED: --prefix-synth-n {a.prefix_synth_n}: the read needs at least {SYNTH_MIN} per T")
    return _read(a, list(BM.PRIMARY_TFS), rehearsal=False)


def rehearse(a: argparse.Namespace) -> int:
    """The read path on permuted labels (quant ruling 2026-12-17, condition 5), in a folder named `rehearsal` with its
    own ledger: no statistic of a real label is computed. `--fold` times one walk-forward fold instead."""
    if "rehearsal" not in a.out.parts or a.ledger.expanduser().resolve().parent != a.out:
        raise SystemExit("REFUSED: a rehearsal writes to a folder named rehearsal, its ledger inside it")
    tfs = list(BM.PRIMARY_TFS)                                    # every T: the ruling asks for the whole path
    return _rehearse_fold(a, tfs) if a.fold else _read(a, tfs, rehearsal=True)


def _rehearse_fold(a: argparse.Namespace, tfs: list[str]) -> int:
    """One fold of each configuration at its real row counts, on permuted labels. Prints timings and NN epochs only."""
    ms = BM.FROZEN
    timing: dict[str, float] = {}
    t0 = time.perf_counter()

    def tick(name: str) -> None:
        nonlocal t0
        timing[name] = round(time.perf_counter() - t0, 1)
        log(f"{name}: {timing[name]} s")
        t0 = time.perf_counter()
    inp, out, _ = load(a.stage_a, a.synth, tfs, BL.LabelSpec(), c5_required=True)
    shuf = permuted_labels(inp, out)
    tick("load_s")
    tr = np.flatnonzero(BM.train_mask(inp.events, a.fold, ms) & BM.real_rows(inp.events))
    BM._selection(inp.take(tr), shuf.take(tr), ms, ms.boot_seed + a.fold, a.threads)         # memoised for the fits
    tick("selection_s")
    epochs: dict[str, list[int]] = {}
    for cfg in ms.configs:
        kw: dict[str, Any] = {"years": (a.fold,), "threads": a.threads, "keep_train": True, "synthetic": cfg != "C0"}
        BM.walk_forward(inp, shuf, ms, "lightgbm", **kw)
        tick(f"{cfg}_lightgbm_s")
        nn = BM.walk_forward(inp, shuf, ms, "nn", **kw)
        tick(f"{cfg}_nn_5_seeds_s")
        epochs[cfg] = [f.epochs for f in nn.models[a.fold][1]]
    res = {"mode": "rehearse-fold", "fold": a.fold, "tfs": tfs, "threads": a.threads, "train_events": int(len(tr)),
           "train_rows": int((inp.mask[tr] & np.isfinite(out._a["atr"][tr])).sum()), "events": int(len(inp.events)),
           "synthetic_events": int((~BM.real_rows(inp.events)).sum()), "nn_epochs": epochs, "timing_s": timing}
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


class _Setup:
    """What `read`, `rehearse` and `rescore` share: the refusals before any look, the rows and the read key."""

    def __init__(self, a: argparse.Namespace, tfs: list[str], *, mode: str) -> None:
        self.rehearsal = mode == "rehearse"
        self.verdict = a.out / ("rehearsal.json" if self.rehearsal else "history_read.json")
        self.saved, self.rules = a.out / "decisions.pkl", a.out / "rules_read.json"
        if mode != "rescore" and self.verdict.exists():
            raise SystemExit(f"REFUSED: {self.verdict} exists, the read has its verdict")
        if not self.rehearsal:
            if BM.CARD_SHA256 == "DRAFT":
                raise SystemExit("REFUSED: the card is a draft")
            require_ledger(a.ledger)
        preflight()
        self.commit = clean_commit()
        a.out.mkdir(parents=True, exist_ok=True)
        self.ms = BM.FROZEN
        self.shas = input_shas(a.stage_a, a.synth, tfs, a.registry)
        # what the key covers: the registry may grow between a crash and its rerun
        self.inputs = {k: v for k, v in self.shas.items() if k != "registry"}
        self.rehearsed = require_rehearsal(a.rehearsal, self.commit, self.inputs) if mode == "read" else {}
        self.rows = [json.loads(x) for x in Path(a.registry).read_text().splitlines() if x.strip()]
        if self.rehearsal:                                       # stand-ins: a rehearsal runs before K is booked
            self.rows += [{"trial": -1, "status": "booked", **BM.k_row(c)} for c in BM.k_cells()]
        BM.require_k_booked(self.rows)
        from goldbot.research.registry import n_trials_effective
        self.k_eff = n_trials_effective(self.rows)
        self.legs = legs_from(a, self.commit, tfs) if a.legs_from else None
        log(f"commit {self.commit}, loading the fit windows {tfs}")
        spec = BL.LabelSpec()
        self.inp, self.out, info = load(a.stage_a, a.synth, tfs, spec, c5_required=True)
        require_label_spec(spec, info)
        self.read_hash = info["read_hash"]
        if self.rehearsal:
            self.out, self.read_hash = permuted_labels(self.inp, self.out), PERMUTED + self.read_hash
        self.evidence = {"commit": self.commit, "inputs": self.inputs}
        self.key = self.key_now()
        log(f"key {self.key}")

    def key_now(self) -> str:
        return BM.read_key(self.inp, self.ms, family=BM.FAMILY_MODEL, window="learn", label_hash=self.read_hash,
                           evidence=self.evidence)

    def parts(self) -> dict[str, Any]:
        return BM.read_parts(self.inp, self.ms, family=BM.FAMILY_MODEL, window="learn", label_hash=self.read_hash,
                             evidence=self.evidence)


def _round_rows(a: argparse.Namespace, x: _Setup, status: str | None = None) -> list[dict[str, Any]]:
    return [r for r in WN.read_ledger(a.ledger) if r.get("family") == BM.FAMILY_MODEL and r.get("round") == x.ms.round_no
            and (status is None or r.get("status") == status)]


def _supersede(a: argparse.Namespace, x: _Setup) -> None:
    """Before the look, a repaired start takes the place of the live one: the quant's signed note, no K."""
    rows = _round_rows(a, x)
    gone = {r["key"] for r in rows if r["status"] == WN.SUPERSEDED}
    live = list(dict.fromkeys(r["key"] for r in rows if r["key"] not in gone and r["key"] != x.key))
    if a.quant_note is not None:                                     # one start at most is live (`windows._check_round`)
        for k in live:
            note = signed_note(a.quant_note, x.commit, k, a.ledger)
            WN.record_superseded(a.ledger, BM.FAMILY_MODEL, key=k, round_no=x.ms.round_no,
                                 ref={"by": x.key, "git_commit": x.commit, "quant_note": note})


def _read(a: argparse.Namespace, tfs: list[str], *, rehearsal: bool) -> int:
    t0 = time.perf_counter()
    x = _Setup(a, tfs, mode="rehearse" if rehearsal else "read")
    _supersede(a, x)
    WN.check_round(a.ledger, BM.FAMILY_MODEL, x.ms.round_no, x.key)        # refused here, not after hours of legs
    log("read: fill leg")
    f = fill_leg(a.stage_a, a.synth, tfs, BL.LabelSpec())
    log(f"read: prefix leg ({a.prefix_n} events per T, {a.prefix_synth_n} synthetic)")
    p = prefix_leg(a.stage_a, tfs, a.prefix_n, x.ms.boot_seed, a.bars_dir, passed=x.legs[0] if x.legs else None,
                   workers=a.prefix_workers, synth=a.synth, n_synth=a.prefix_synth_n)
    log("read: upstream PIT tests")
    u = upstream()
    data = BM.DataLegs(fill_ok=f["ok"], prefix_ok=prefix_complete(p, tfs, a.prefix_n, x.inp.excluded, a.prefix_synth_n),
                       upstream_ok=u["ok"], detail={"fill": f, "prefix": p, "upstream": u,
                                                    "final_minutes": final_minutes(a.stage_a, x.inp.events)})
    detail = data.model_dump_json()                                  # it must serialise, before anything is booked
    if not (data.fill_ok and data.prefix_ok and data.upstream_ok):
        raise SystemExit(f"REFUSED before booking: a data leg failed: {detail}")
    if (clean_commit(), input_shas(a.stage_a, a.synth, tfs, a.registry)) != (x.commit, x.shas) or x.key_now() != x.key:
        raise SystemExit("REFUSED before booking: the commit, the code or an input changed during the data legs")
    if x.legs and legs_from(a, x.commit, tfs) != x.legs:               # L7: the ledger, bars and calendar too
        raise SystemExit("REFUSED before booking: the legs ledger or an input changed during the data legs")
    log("read: starting the round under the read key")
    evidence: dict[str, Any] = {"git_commit": x.commit, "inputs_sha256": x.shas, **x.rehearsed}
    if x.legs:
        evidence["legs_from"] = x.legs[1]
    WN.record_read_once(a.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": x.key, **evidence}, resume_key=x.key,
                        round_no=x.ms.round_no)

    def save(leak: BM.LeakRead, fits: BM.Fits) -> str:
        """Before the look is spent; any failure stops the read there (ruling section 1.5, point 2)."""
        blob = pickle.dumps({"key": x.key, "parts": x.parts(), "k_eff": x.k_eff, "leak": leak, "fits": fits})
        write_atomic(x.saved, blob)
        if {k: d.sha() for k, d in pickle.loads(x.saved.read_bytes())["fits"].items()} != {
                k: d.sha() for k, d in fits.items()}:
            raise RuntimeError("the saved decisions do not read back")
        return hashlib.sha256(blob).hexdigest()
    try:
        hr, fits = BM.history_read(x.inp, x.out, x.ms, registry_rows=x.rows, ledger=a.ledger, booked_read=x.key,
                                   label_hash=x.read_hash, k_eff=x.k_eff, data_legs=data, save=save, evidence=x.evidence,
                                   threads=a.threads, log=log)
    except BM.LeakSuiteFailed as exc:
        leak = exc.args[1]
        legs = {"shuffle": leak.shuffle, "planted": leak.planted, "truncation": leak.truncation}
        WN.record_leak_failed(a.ledger, BM.FAMILY_MODEL, key=x.key, round_no=x.ms.round_no, ref=legs)
        raise SystemExit(f"NOT_READY: a leak leg failed, no look spent, it goes to the quant: {legs}") from exc
    if rehearsal:
        return _rehearsed(a, x, hr, fits, time.perf_counter() - t0)
    return _report(a, x, hr, fits, {})


def _rehearsed(a: argparse.Namespace, x: _Setup, hr: BM.HistoryRead, fits: BM.Fits, seconds: float) -> int:
    """The rest of the path in a rehearsal: a re-score from the file is the same verdict, every report is built and
    serialised. Any failure is fatal here. Writes that it completed, no statistic; the decisions are deleted."""
    kept = pickle.loads(x.saved.read_bytes())
    text = hr.model_dump_json(indent=2)
    if BM.score_round(kept["fits"], kept["leak"], x.inp, x.out, x.ms, key=x.key, k_eff=kept["k_eff"]
                      ).model_dump_json(indent=2) != text:
        raise SystemExit("REFUSED: the re-score of the saved decisions is not the read's own")
    WN.record_verdict(a.ledger, BM.FAMILY_MODEL, key=x.key, round_no=x.ms.round_no, ref={"rehearsal": True})
    BM.combination_table(BM.HistoryRead.model_validate_json(text), fits, x.inp, x.out, x.ms).model_dump_json()
    for k in ("C0/lightgbm", "C0/nn"):
        json.dumps(BM.interaction_report(fits[k], x.inp, x.ms, a.threads), default=str)
    x.saved.unlink()
    write_atomic(x.verdict, json.dumps({"completed": True, "commit": x.commit, "inputs_sha256": x.inputs, "key": x.key,
                                        "prefix_n": a.prefix_n, "prefix_synth_n": a.prefix_synth_n,
                                        "threads": a.threads, "seconds": round(seconds)}, indent=2).encode())
    log(f"rehearsal completed: {x.verdict}")
    return 0


def rescore(a: argparse.Namespace) -> int:
    """The scoring of a round whose look was spent and whose verdict was never recorded, from its saved decisions; or,
    once it was, the combination table a crash left unwritten. The inputs must be the booked ones. Another commit needs
    `--quant-note` and may differ in the scoring code only (`require_scoring_repair`)."""
    x = _Setup(a, list(BM.PRIMARY_TFS), mode="rescore")
    row = _round_rows(a, x, WN.SCORING)
    if len(row) != 1:
        raise SystemExit(f"REFUSED: the ledger holds no scoring row of round {x.ms.round_no}")
    done = _round_rows(a, x, WN.VERDICT)
    if done and x.rules.exists():
        raise SystemExit(f"REFUSED: round {x.ms.round_no} has its verdict")
    if not x.saved.exists() or sha256(x.saved) != row[0]["ref"]["saved_sha256"]:
        raise SystemExit(f"REFUSED: {x.saved} is not the file the scoring row names")
    kept, booked = pickle.loads(x.saved.read_bytes()), row[0]["key"]
    if kept["key"] != booked:
        raise SystemExit("REFUSED: the saved decisions belong to another key")
    ref: dict[str, Any] = {}
    if x.key != booked and not (done and done[0]["ref"].get("rescore_key") == x.key):      # else: noted already
        now, then = x.parts(), kept["parts"]
        moved = sorted(k for k in now if k != "evidence" and now[k] != then[k])
        if now["evidence"]["inputs"] != then["evidence"]["inputs"]:
            moved.append("inputs")
        if set(moved) - {"code"}:
            raise SystemExit(f"REFUSED: {moved} changed since the look was spent; only the scoring code may")
        ref = {"rescore_key": x.key, "rescore_commit": x.commit, "quant_note": signed_note(a.quant_note, x.commit, booked, a.ledger)}
        require_scoring_repair(then["evidence"]["commit"], x.commit)
    if done:
        if not x.verdict.exists() or sha256(x.verdict) != done[0]["ref"]["verdict_sha256"]:
            raise SystemExit(f"REFUSED: {x.verdict} is not the verdict the ledger names")
        return _rules(a, x, BM.HistoryRead.model_validate_json(x.verdict.read_text()), kept["fits"])
    hr = BM.score_round(kept["fits"], kept["leak"], x.inp, x.out, x.ms, key=booked, k_eff=kept["k_eff"])
    if x.verdict.exists() and x.verdict.read_text() != hr.model_dump_json(indent=2):
        raise SystemExit(f"REFUSED: {x.verdict} was written and the re-score differs from it: to the quant")
    return _report(a, x, hr, kept["fits"], ref, key=booked)


def _report(a: argparse.Namespace, x: _Setup, hr: BM.HistoryRead, fits: BM.Fits, ref: Mapping[str, Any], *,
            key: str | None = None) -> int:
    """The verdict on disk, then in the ledger (one per round), then the descriptive table."""
    data = hr.model_dump_json(indent=2).encode()
    write_atomic(x.verdict, data)
    WN.record_verdict(a.ledger, BM.FAMILY_MODEL, key=key or x.key, round_no=x.ms.round_no, ref={
        "read_key": key or x.key, "verdict_sha256": hashlib.sha256(data).hexdigest(),
        "nominee": hr.nominee.model_dump(mode="json") if hr.nominee else None, **ref})
    log(f"verdict in {x.verdict}")
    return _rules(a, x, hr, fits)


def _rules(a: argparse.Namespace, x: _Setup, hr: BM.HistoryRead, fits: BM.Fits) -> int:
    rules = BM.combination_table(hr, fits, x.inp, x.out, x.ms)
    try:
        aids = BM.interaction_report(fits["C0/lightgbm"], x.inp, x.ms, a.threads)       # shap, 2,000 training rows (B7)
        rules = rules.model_copy(update={"shap_main": aids.get("shap_main", {}),
                                         "shap_interaction": aids.get("shap_interaction", {})})
    except Exception as exc:                                       # descriptive: never costs the rules
        log(f"SHAP (descriptive) failed: {exc!r}")
    write_atomic(x.rules, rules.model_dump_json(indent=2).encode())
    log(f"wrote {x.rules}")
    try:                                                           # Friedman H (NN, 2,000 rows), descriptive only
        h = BM.interaction_report(fits["C0/nn"], x.inp, x.ms, a.threads)
        write_atomic(a.out / "friedman_h.json", json.dumps(h, indent=2, default=str).encode())
    except Exception as exc:
        log(f"Friedman H (descriptive) failed: {exc!r}")
    log("done")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("legs", "rehearse", "read", "rescore"):
        s = sub.add_parser(name)
        s.add_argument("--stage-a", type=Path, default=STAGE_A)
        s.add_argument("--synth", type=Path, default=SYNTH)
        s.add_argument("--out", type=Path, default=OUT)
        s.add_argument("--bars-dir", type=Path, default=BARS)
        s.add_argument("--threads", type=int, default=2,
                       help="2 on a 16 GB Mac: one stability-selection worker holds about 3.5 GB")
        s.add_argument("--prefix-n", type=int, default=24 if name == "rehearse" else PREFIX_MIN)
        s.add_argument("--prefix-workers", type=int, default=PREFIX_WORKERS, help="about 1.2 GB each")
        s.add_argument("--prefix-synth-n", type=int, default=24 if name == "rehearse" else SYNTH_MIN)
        s.set_defaults(legs_from=None, rehearsal=None, quant_note=None)
        if name == "rehearse":
            s.add_argument("--fold", type=int, help="time one walk-forward fold of this year instead of the read path")
        if name != "legs":
            s.add_argument("--registry", type=Path, required=True)
            s.add_argument("--ledger", type=Path, required=True)
        if name in ("read", "rescore"):
            s.add_argument("--quant-note", type=Path, help="a committed note under docs/research, signed by the quant, on "
                           "a repair of the code")
        if name == "read":
            s.add_argument("--rehearsal", type=Path, help="the rehearsal.json of the completed rehearsal")
            s.add_argument("--legs-from", type=Path, help="a legs-passed.json: its passed events are the prefix "
                           "leg's evidence under the quant ruling 2026-12-21 (L1-L7); the rest are rebuilt")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)          # type: ignore[union-attr]  # progress visible under `> log`
    sys.stderr.reconfigure(line_buffering=True)          # type: ignore[union-attr]
    a.out = a.out.expanduser().resolve()
    if ROOT in a.out.parents or a.out == ROOT:
        raise SystemExit("REFUSED: --out inside the repository (ADR 0048)")
    return {"legs": legs, "rehearse": rehearse, "read": read, "rescore": rescore}[a.mode](a)


if __name__ == "__main__":
    raise SystemExit(main())
