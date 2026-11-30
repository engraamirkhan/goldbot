"""Backlog 278 Stage 1: build the history-replay training rows (goldbot/research/history_rows.py) and the Dukascopy vs
broker feature parity report (quant C5 on PR #533; Q1/Q2 on #534; R1/R2 on #537).

Phases (run in this order; each is resumable, its output written atomically):
- `native`:   every sr-v4 card arm (history_rows.CARD_C, 8: RBR15 replays RB15's rule; F1A, RB1H and Z1P are out) at
              its OWN timeframe (RBR15 15m, the rest 1m/5m): the rows its live filter may use (quant Q1). Barriers volatility-matched
              (quant H1 on #542); `--literal` builds the pre-declared literal-$ sensitivity (rows_<phase>_literal_usd).
- `variants`: the same rules on 15m/1h/2h/4h decision bars (not native): rows for the multi-timeframe learner only.
              1d/1w are not built: the engine's 90,000-minute memory never holds MIN_BARS daily bars, so the live
              row is empty there (feature_snapshots TF_QUOTAS 1d/1w = 0) and no parity can hold.
- `parity`:   features only (never an outcome): the engine row (`history_rows.engine_rows`, same ENGINE_MINUTES rule)
              on Dukascopy and on each broker's M1 store at the same decision bars from 2026-10-01 (both feeds read
              from that minute, so the windows match), per (broker, tf, column), and parity[arm] per broker.
- `candparity`: descriptive (quant L2 on #542): the same statistics on the bars where each card arm FIRES on the
              broker stores (`R.candidates`), and the live median stop / ATR14 of those candidates; `verdict` records
              both. `volcheck` compares the live median stop / ATR14 with the vol-matched history rows (quant H1 test),
              over every pre-named stop arm but F1A: Z1P stays on record with pass false (ruling 1), never loaded.
- `lref`:     recomputes the frozen L_REF from the broker stores and refuses a difference.

Learn window only (2010-01-01..2017-12-31): bars read with no warm-up, decisions and horizons sealed
(`history_rows.assert_sealed`). Output in --out (default ~/tmp/hr-rows-1129): rows_<phase>.parquet + .json, parity.json.
Market data stays local; nothing here is published.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from goldbot.config import tf_seconds  # noqa: E402
from goldbot.data import holdout_guard  # noqa: E402
from goldbot.data.timeutil import epoch_ns, utc_index  # noqa: E402
from goldbot.research import arm_rules as R  # noqa: E402
from goldbot.research import history_replay as H  # noqa: E402
from goldbot.research import history_rows as HR  # noqa: E402
from goldbot.research import self_retrain as sr  # noqa: E402
from goldbot.research import windows as W  # noqa: E402
from goldbot.research.position.financing import load_fred  # noqa: E402

ARMS: tuple[str, ...] = tuple(a for a in sr.PRENAMED if a in HR.CARD_C)   # the 8 sr-v4 card arms (F1A, RB1H, Z1P out)
# the vol-match record keeps every pre-named stop arm on record (quant ruling 1 on #542: Z1P failed it and was dropped
# at 0 K; it stays recorded with pass false). Arms outside CARD_C have no rows built; the loader never returns them
VOLCHECK_ARMS: tuple[str, ...] = tuple(a for a in sr.PRENAMED if a != "F1A")
REPLAY_AS: dict[str, str] = {new: old for old, new in sr.HISTORY_OF.items()}
VARIANT_TFS: tuple[str, ...] = ("15m", "1h", "2h")
# 4h is not built (no card arm trades it). From code: the engine's memory is feature_snapshots.ENGINE_MINUTES = 90,000
# minutes, about 390 4h bars, and features/momentum.py TSMOM_HORIZONS = (24, 120, 480) needs 480 bars, so tsmom_score is
# NaN on every 4h row in the engine and in history alike (no 4h row holds the 37 market columns); and the parity window
# (2026-10-01..11-06) holds 152 common 4h closes, of which 2 have a frame (MIN_BARS = 120 bars) on one feed and not the
# other (the broker store has 529 more minutes), so every column's NaN mask agrees on 150/152 = 0.987 < 0.99 and all 39
# fail. The loader refuses a tf with no passing column, so 4h rows could never be read
EXCLUDED_TFS: dict[str, str] = {"4h": "engine memory (90,000 min, ~390 4h bars) < tsmom's 480-bar horizon: tsmom_score "
                                      "NaN on every 4h row, live too; 4h parity 0/39 (NaN-mask 150/152 at the MIN_BARS "
                                      "edge); no card arm trades 4h"}
PARITY_TFS: tuple[str, ...] = ("1m", "5m", "15m", "1h", "2h", "4h")
PARITY_FROM = pd.Timestamp("2026-10-01", tz="UTC")
BROKERS: dict[str, str] = {"icm": "icm-demo", "vantage": "vantage-demo"}
PARITY_SAMPLE = 240
VALIDATE = 25                                        # decisions per tf re-checked against features_at, bit for bit
SEED = 20261129
ARM_COLUMNS: tuple[str, ...] = tuple(c for c in HR.INPUTS_38 if c != "side")   # default final order (market columns)
# a phase that writes rows or a record runs from a committed tree only (quant on #542: an uncommitted edit made the
# 11-29 records unreproducible from their git_head); `lref` writes nothing, `--dry-run` prints the plan only
WRITING_PHASES: frozenset[str] = frozenset({"native", "variants", "parity", "verdict", "oracle", "trim", "candparity",
                                            "volcheck", "stamp"})
CODE_PATHS: tuple[str, ...] = ("goldbot/", "scripts/", "config/", "pyproject.toml", "uv.lock")


def is_dirty(porcelain: str) -> bool:
    """`git status --porcelain` output names a change that can alter a build: any tracked change, or an untracked file
    under the code paths (an untracked note elsewhere is not code)."""
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        code, path = line[:2], line[3:].strip().strip('"')
        if code != "??" or path.startswith(CODE_PATHS):
            return True
    return False


def git_state(root: Path = ROOT) -> tuple[str, bool]:
    """(HEAD sha, dirty) of the checkout this script runs from."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout
    return git("rev-parse", "HEAD").strip(), is_dirty(git("status", "--porcelain"))


def provenance() -> dict[str, Any]:
    head, dirty = git_state()
    return {"git_head": head, "git_dirty": dirty}


def native_tf(arm_id: str) -> str:
    return H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).timeframe


def candidate_rows(arm_id: str, tf: str, b1: pd.DataFrame, db: pd.DataFrame,
                   blackout: tuple[np.ndarray, np.ndarray], *, literal: bool = False) -> pd.DataFrame:
    """The arm's candidates on `tf` decision bars with the live engine's target and hold (engine/exploration.py
    `_pending`: target = target_r x stop, hold = max_bars + 1 bars; replay-only arms carry no pyramid adds), sealed to
    learn. Stop = risk_usd x k, k = `history_rows.vol_k` (quant H1; k = 1 for ATR-stop arms and for `literal`). A
    candidate with fewer than VOL_SESSIONS sessions before it has no k and is dropped (attrs["no_level"])."""
    arm = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).model_copy(update={"timeframe": tf})
    band = not literal and is_band_arm(arm)
    structural = not literal and arm_id in HR.ATR_STOP_ARMS
    if band:
        c = band_candidates(arm, tf, b1, db, blackout)
    elif structural:
        # the $ skip band is a pure post-screen on the stop (arm_rules._screen): run without it, then apply it x k
        p = {k_: v for k_, v in arm.params.items() if k_ not in ("min_stop_usd", "max_stop_usd")}
        c = R.candidates(arm.model_copy(update={"params": p}),
                         R.RuleContext(bars=db, b1=b1, blackout_lo=blackout[0], blackout_hi=blackout[1]))
    else:
        c = R.candidates(arm, R.RuleContext(bars=db, b1=b1, blackout_lo=blackout[0], blackout_hi=blackout[1]))
    if c.empty:
        return pd.DataFrame(columns=[*HR.ROW_COLS, *EXTRA_COLS])
    idx = c["idx"].to_numpy(int)
    dec = utc_index(db["visible_at"])[idx]
    side = c["side"].to_numpy(float)
    level, _ = HR.vol_level(db, dec)
    k = np.ones(len(idx)) if literal else HR.vol_k(arm_id, tf, level)
    if band:
        # the rule ran with its $ band x k, so its stop is already volatility-matched; the literal $ stop it would
        # have had is the ATR clipped to the unscaled band
        risk = c["risk_usd"].to_numpy(float)
        a = HR.atr14_bars(db)[idx]
        literal_usd = np.clip(a, float(arm.params.get("stop_min", 3.0)), float(arm.params.get("stop_max", 6.0)))
    elif structural:
        # the structural stop is never multiplied; its $ band edges are (quant ruling 2 on #542)
        risk = c["risk_usd"].to_numpy(float)
        literal_usd = risk.copy()
        lo_b = float(arm.params.get("min_stop_usd", 0.0)) * k
        hi_b = float(arm.params.get("max_stop_usd", np.inf)) * k
        inside = (risk >= lo_b - 1e-9) & (risk <= hi_b + 1e-9)
        risk = np.where(np.isfinite(k) & inside, risk, np.nan)      # outside the scaled band (or no k): skipped
    else:
        literal_usd = c["risk_usd"].to_numpy(float)
        risk = literal_usd * k
    hold = (c["max_bars"].to_numpy(int) + 1) * tf_seconds(tf)
    ns = epoch_ns(dec)
    rows = pd.DataFrame({"candidate_id": [f"{arm_id}:{tf}:{int(t)}:{int(s)}" for t, s in zip(ns, side, strict=True)],
                         "arm": arm_id, "tf": tf, "native": tf == native_tf(arm_id), "side": side,
                         "decision_utc": dec, "session_day": H.session_day(dec).astype(str), "stop_dist": risk,
                         "target_dist": c["target_r"].to_numpy(float) * risk, "max_hold_s": hold.astype(float)})
    rows["horizon_end_utc"] = sr.horizon_end(rows)
    rows["stop_literal_usd"], rows["vol_level"], rows["vol_k"] = literal_usd, level, k
    rows["atr14_usd"] = HR.atr14_bars(db)[idx]                     # decision-time, for the stop / ATR check
    ok = np.asarray((dec >= HR.LEARN_FROM) & (dec < HR.SEAL)) & np.asarray(rows["horizon_end_utc"] < HR.SEAL)
    no_level = ok & ~np.isfinite(k)
    ok &= np.isfinite(risk) & (risk > 0)
    out = rows[ok].reset_index(drop=True)[[*HR.ROW_COLS, *EXTRA_COLS]]
    out.attrs["no_level"] = int(no_level.sum())
    return out


EXTRA_COLS: tuple[str, ...] = ("stop_literal_usd", "vol_level", "vol_k", "atr14_usd")
BAND_WARMUP_BARS = 300      # decision bars before a day's first: ATR14 (Wilder) residual (13/14)^300 ~ 2e-10


def is_band_arm(arm: Any) -> bool:
    """An arm whose stop is clip(ATR, stop_min, stop_max) in $ (S1A, S1B: `session_vwap_fade`): its $ band, not its
    stop, is what volatility matching scales (stop_usd . k applied to the band edges, quant H1 on #542)."""
    return "stop_min" in arm.params and "stop_max" in arm.params and arm.id not in HR.ATR_STOP_ARMS


def band_candidates(arm: Any, tf: str, b1: pd.DataFrame, db: pd.DataFrame,
                    blackout: tuple[np.ndarray, np.ndarray]) -> pd.DataFrame:
    """A band arm's candidates with its $ band x k(day): the rule run once per session day on that day's decision
    bars plus BAND_WARMUP_BARS before them, with stop_min and stop_max multiplied by the day's k (constant within a
    session day: L60 reads only earlier sessions). Candidates keep only that day's bars; idx is into `db`. A day
    without VOL_SESSIONS earlier sessions has no k and no candidate (counted by the caller as no level)."""
    day = HR.bar_session_day(db)
    days, first = np.unique(day, return_index=True)
    ends = np.append(first[1:], len(db))
    vis = utc_index(db["visible_at"])
    level, _ = HR.vol_level(db, vis[first])
    kd = HR.vol_k(arm.id, tf, level)
    b1_ts = epoch_ns(utc_index(b1["ts_utc"]))
    out = []
    for d_i in range(len(days)):
        if not np.isfinite(kd[d_i]):
            continue
        lo = max(0, int(first[d_i]) - BAND_WARMUP_BARS)
        hi = int(ends[d_i])
        sl = db.iloc[lo:hi].reset_index(drop=True)
        t0, t1 = epoch_ns(utc_index(sl["ts_utc"]))[0], epoch_ns(vis[hi - 1:hi])[0]
        s1 = b1.iloc[int(np.searchsorted(b1_ts, t0, side="left")):int(np.searchsorted(b1_ts, t1, side="left"))]
        p = dict(arm.params)
        p["stop_min"], p["stop_max"] = float(p["stop_min"]) * kd[d_i], float(p["stop_max"]) * kd[d_i]
        c = R.candidates(arm.model_copy(update={"params": p}),
                         R.RuleContext(bars=sl, b1=s1.reset_index(drop=True), blackout_lo=blackout[0],
                                       blackout_hi=blackout[1]))
        if c.empty:
            continue
        c = c[c["idx"].to_numpy(int) >= int(first[d_i]) - lo].copy()
        c["idx"] = c["idx"].to_numpy(int) + lo
        out.append(c)
    return pd.concat(out, ignore_index=True).sort_values("idx").reset_index(drop=True) if out else pd.DataFrame()


def feature_cache(out: Path, names: tuple[str, ...]) -> pd.DataFrame:
    """Feature rows already built (engine_rows is deterministic: the oracle holds it bit-equal to features_at) from
    earlier rows files, one per (tf, decision); `validate` re-checks a sample against features_at on every build."""
    cols = ["tf", "decision_utc", "available_utc_max", "memory_from_utc", "memory_minutes", *sr.FEATURES]
    parts = [pd.read_parquet(out / f"{n}.parquet", columns=cols) for n in names if (out / f"{n}.parquet").exists()]
    if not parts:
        return pd.DataFrame(columns=cols)
    f = pd.concat(parts, ignore_index=True)
    f["decision_utc"] = pd.to_datetime(f["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
    return f.drop_duplicates(["tf", "decision_utc"]).reset_index(drop=True)


# ---------------------------------------------------------------------------------------------- pools
_G: dict[str, Any] = {}


def _feat_job(job: tuple[str, list[int]]) -> pd.DataFrame:
    tf, ns = job
    f = HR.engine_rows(_G["minutes"], tf, pd.DatetimeIndex(pd.to_datetime(np.asarray(ns, np.int64), utc=True)))
    f.insert(0, "tf", tf)
    return f


def _label_job(chunk: pd.DataFrame) -> pd.DataFrame:
    return HR.label_rows(_G["bars"], chunk, _G["costs"])


def _pool(workers: int) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(workers, mp_context=mp.get_context("fork"))


def features(minutes: pd.DataFrame, keys: dict[str, set[int]], workers: int, chunk: int = 200) -> pd.DataFrame:
    _G["minutes"] = minutes
    jobs = [(tf, s[i:i + chunk]) for tf, ns in keys.items() for s in [sorted(ns)] for i in range(0, len(s), chunk)]
    jobs.sort(key=lambda j: -tf_seconds(j[0]))
    out = []
    t0 = time.time()
    with _pool(workers) as ex:
        for k, f in enumerate(ex.map(_feat_job, jobs), 1):
            out.append(f)
            if k % 25 == 0 or k == len(jobs):
                print(f"  features {k}/{len(jobs)} jobs, {time.time() - t0:.0f}s", flush=True)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["tf", "decision_utc", *sr.FEATURES])


def labels(bars: pd.DataFrame, rows: pd.DataFrame, costs: HR.HistoryCosts, workers: int,
           chunk: int = 500) -> pd.DataFrame:
    _G["bars"], _G["costs"] = bars, costs
    parts = [rows.iloc[i:i + chunk] for i in range(0, len(rows), chunk)]
    out = []
    t0 = time.time()
    with _pool(workers) as ex:
        for k, f in enumerate(ex.map(_label_job, parts), 1):
            out.append(f)
            if k % 25 == 0 or k == len(parts):
                print(f"  labels {k}/{len(parts)} chunks, {time.time() - t0:.0f}s", flush=True)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["candidate_id", *HR.LABEL_COLS])


def validate(minutes: pd.DataFrame, feats: pd.DataFrame) -> dict[str, Any]:
    """VALIDATE decisions per tf: the stored row equals history_replay.features_at (the engine snapshot function)."""
    rng = np.random.default_rng(SEED)
    res: dict[str, Any] = {}
    for tf, g in feats.groupby("tf"):
        g = g.sort_values("decision_utc")             # cached rows come in file order; features_at returns time order
        pick = g.iloc[np.sort(rng.choice(len(g), min(VALIDATE, len(g)), replace=False))]
        ref = H.features_at(minutes, str(tf), pd.DatetimeIndex(pick["decision_utc"])).set_index("decision_utc")
        got = pick.set_index("decision_utc")
        ref.index = pd.DatetimeIndex(pd.to_datetime(ref.index, utc=True)).as_unit("ns")
        got.index = pd.DatetimeIndex(pd.to_datetime(got.index, utc=True)).as_unit("ns")
        ref = ref.reindex(got.index)                  # compared row by row on the decision, never by position
        bad = [c for c in sr.FEATURES if not np.array_equal(
            got[c].to_numpy(float), ref[c].to_numpy(float) if c in ref else np.full(len(got), np.nan), equal_nan=True)]
        res[str(tf)] = {"n": len(pick), "columns_differ": bad}
        if bad:
            raise AssertionError(f"{tf}: engine_rows differs from features_at on {bad}")
    return res


def quote_screen(rows: pd.DataFrame, b1: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int], dict[str, int]]:
    """Decision-time quotes (quant #555): spread_s60_usd, spread_dec_usd, price_dec; a row with a stale decision quote
    or no S60 is excluded and counted per "arm|tf"."""
    rows = rows.copy()
    rows["decision_utc"] = pd.to_datetime(rows["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
    rows["spread_s60_usd"] = HR.spread_s60(b1, utc_index(rows["decision_utc"]))
    rows["spread_dec_usd"], rows["price_dec"] = HR.decision_quotes(b1, utc_index(rows["decision_utc"]))
    stale = ~np.isfinite(rows["spread_dec_usd"].to_numpy(float))
    stale_quote = {f"{a_}|{t_}": int(n) for (a_, t_), n in rows[stale].groupby(["arm", "tf"]).size().items()}
    no_s60 = ~stale & ~(np.isfinite(rows["spread_s60_usd"].to_numpy(float)) & (rows["spread_s60_usd"] > 0).to_numpy())
    no_s60_n = {f"{a_}|{t_}": int(n) for (a_, t_), n in rows[no_s60].groupby(["arm", "tf"]).size().items()}
    return rows[~stale & ~no_s60].reset_index(drop=True), stale_quote, no_s60_n


def decision_time_stops(arm_id: str, bars: Path, calendar: str | None) -> pd.DataFrame:
    """stop_dist and atr14_usd of a non-card arm's vol-matched history candidates at its native tf, with the rows'
    decision-time exclusions (no k, stale quote, no S60, short engine memory). No feature and no label is built: the
    vol-match record only (quant ruling 1 on #542 keeps Z1P on record)."""
    tf = native_tf(arm_id)
    b1 = W.read_window_bars(bars, "learn", warmup_days=0)
    holdout_guard.refuse(b1, what="history-row bars")
    blackout = H.load_blackout(Path(calendar) if calendar else bars / "calendar")
    r = candidate_rows(arm_id, tf, b1, H.decision_bars(b1, tf), blackout)
    r, _, _ = quote_screen(r, b1)
    mem = HR.memory_of(H.history_minutes(b1), utc_index(r["decision_utc"]))
    r["memory_minutes"] = mem["memory_minutes"].to_numpy()
    r, _ = HR.drop_short_memory(r)
    return r[["arm", "tf", "stop_dist", "atr14_usd"]]


# ---------------------------------------------------------------------------------------------- phases
def build(phase: str, a: argparse.Namespace) -> None:
    out = Path(a.out)
    name = f"rows_{phase}_literal_usd" if a.literal else f"rows_{phase}"
    lo, hi = W.bounds("learn")
    if (lo, hi) != (HR.LEARN_FROM, HR.SEAL):
        raise HR.WindowBreach(f"W2 learn is {lo}..{hi}, history_rows seals {HR.LEARN_FROM}..{HR.SEAL}")
    b1 = W.read_window_bars(Path(a.bars), "learn", warmup_days=0)
    holdout_guard.refuse(b1, what="history-row bars")
    ts = utc_index(b1["ts_utc"])
    if (ts < lo).any() or (utc_index(b1["visible_at"]) > hi).any():
        raise HR.WindowBreach("learn bars reach outside 2010-01-01..2018-01-01")
    blackout = H.load_blackout(Path(a.calendar) if a.calendar else Path(a.bars) / "calendar")
    cells = [(arm, native_tf(arm)) for arm in ARMS] if phase == "native" else \
        [(arm, tf) for tf in VARIANT_TFS for arm in ARMS if tf != native_tf(arm)]
    dbs: dict[str, pd.DataFrame] = {}
    frames = []
    no_level: dict[str, int] = {}
    for arm, tf in cells:
        if tf not in dbs:
            dbs[tf] = H.decision_bars(b1, tf)
        r = candidate_rows(arm, tf, b1, dbs[tf], blackout, literal=a.literal)
        no_level[f"{arm}|{tf}"] = int(r.attrs.get("no_level", 0))
        print(f"{phase} {arm} {tf}: {len(r)} candidates ({no_level[f'{arm}|{tf}']} without {HR.VOL_SESSIONS} "
              f"prior sessions)", flush=True)
        frames.append(r)
    rows = HR.concat_rows(frames, [*HR.ROW_COLS, *EXTRA_COLS])
    rows["decision_utc"] = pd.to_datetime(rows["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
    rows, stale_quote, no_s60_n = quote_screen(rows, b1)
    print(f"stale quotes excluded: {stale_quote}; no S60: {no_s60_n}", flush=True)
    cache = feature_cache(out, tuple(a.feature_cache or ()))
    have = set(zip(cache["tf"].astype(str), epoch_ns(utc_index(cache["decision_utc"])).tolist(), strict=True))
    keys: dict[str, set[int]] = {}
    for tf_key, g in rows.groupby("tf"):
        keys[str(tf_key)] = {t for t in epoch_ns(utc_index(g["decision_utc"])).tolist() if (str(tf_key), t) not in have}
    keys = {k: v for k, v in keys.items() if v}
    minutes = H.history_minutes(b1)
    t0 = time.time()
    fresh = features(minutes, keys, a.workers) if keys else cache.iloc[:0]
    print(f"features: {len(cache)} cached, {len(fresh)} built in {time.time() - t0:.0f}s", flush=True)
    feats = pd.concat([cache, fresh], ignore_index=True) if len(fresh) else cache
    need = set(zip(rows["tf"].astype(str), epoch_ns(utc_index(rows["decision_utc"])).tolist(), strict=True))
    feats["decision_utc"] = pd.to_datetime(feats["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
    feats = feats[[(t, n) in need for t, n in zip(feats["tf"].astype(str),
                                                    epoch_ns(utc_index(feats["decision_utc"])).tolist(), strict=True)]]
    feats = feats.reset_index(drop=True)
    check = validate(minutes, feats)
    costs = HR.HistoryCosts(dtb3=load_fred(Path(a.bars) / "daily" / "fred_DTB3.parquet"),
                            cost_model=HR.LITERAL_COST_MODEL if a.literal else HR.COST_MODEL_VERSION)
    lab = labels(HR.label_bars(b1), rows, costs, a.workers)
    full = rows.merge(lab, on="candidate_id", how="inner").merge(
        feats, on=["tf", "decision_utc"], how="left", validate="many_to_one")
    unresolved = rows.groupby(["arm", "tf"]).size().sub(full.groupby(["arm", "tf"]).size(), fill_value=0)
    full, short = HR.drop_short_memory(full)     # code review LOW 2 on #542: never a memory the engine cannot serve
    full = full.sort_values(["arm", "tf", "decision_utc", "candidate_id"]).reset_index(drop=True)
    for c in sr.FEATURES:
        full[c] = full[c].astype("float64")
    full["available_utc_max"] = pd.to_datetime(full["available_utc_max"], utc=True)
    full["memory_from_utc"] = pd.to_datetime(full["memory_from_utc"], utc=True)
    HR.assert_sealed(full)
    per_arm = {}
    for key, g in full.groupby(["arm", "tf"]):
        arm_k, tf_k = str(key[0]), str(key[1])
        per_arm[f"{arm_k}|{tf_k}"] = {"rows": len(g), "days": int(g["session_day"].nunique()),
                                  "unresolved": int(unresolved.get((arm_k, tf_k), 0)),
                                  "candidates": int(len(rows[(rows["arm"] == arm_k) & (rows["tf"] == tf_k)])),
                                  "full_39_share": round(float(g[list(sr.FEATURES)].notna().all(axis=1).mean()), 4),
                                  "full_37_share": round(float(g[list(ARM_COLUMNS)].notna().all(axis=1).mean()), 4),
                                  "short_memory_dropped": short.get(f"{arm_k}|{tf_k}", 0),
                                  "no_vol_level_dropped": no_level.get(f"{arm_k}|{tf_k}", 0),
                                  "stale_quote_excluded": stale_quote.get(f"{arm_k}|{tf_k}", 0),
                                  "no_s60_excluded": no_s60_n.get(f"{arm_k}|{tf_k}", 0),
                                  "median_vol_k": round(float(np.median(g["vol_k"])), 4) if len(g) else None,
                                  "card_inputs": HR.card_inputs(arm_k)}
    meta = {"phase": phase, "window": "learn", "built_utc": str(pd.Timestamp.now(tz="UTC")),
            **provenance(),
            "feature_version": HR.engine_feature_version(), "engine_minutes": 90_000, "cost_model": costs.version(),
            "cost_priors": {"prior_usd": costs.prior_usd, "commission_rt_per_oz": costs.commission_rt_per_oz,
                            "markup_pct": [costs.markup_long_pct, costs.markup_short_pct], "swap_rate": "FRED DTB3 "
                            "as of session-day start (available_utc)", "server_tz": costs.server_tz},
            "validated_vs_features_at": check, "cells": per_arm, "short_memory_dropped": short,
            "memory_rule": "rows whose engine memory holds fewer than ENGINE_MINUTES minutes are dropped (no warm-up "
                           "is read from test_old)",
            "card_inputs_rule": "sr-v4 card rev 3 R4: frozen c + 1 (intercept), never 0",
            "barriers": "literal $ (pre-declared sensitivity, never selected)" if a.literal else
                        "volatility-matched: stop = stop_usd x k, k = L_tf(t) / L_REF[tf]; slippage prior and commission "
                        "x k; ATR-stop arms k = 1 (quant H1 on #542)",
            "l_ref": HR.L_REF, "l_ref_sessions": list(HR.L_REF_SESSIONS), "l_ref_input_sha": HR.L_REF_INPUT_SHA,
            "vol_sessions": HR.VOL_SESSIONS, "atr_stop_arms": sorted(HR.ATR_STOP_ARMS),
            "excluded_tfs": EXCLUDED_TFS if phase == "variants" else {},
            "stale_quote_excluded": stale_quote, "stale_quote_limit_s": int(HR.STALE_QUOTE.total_seconds()),
            "no_s60_excluded": no_s60_n}
    written = HR.write_rows(full, out, name=name, meta=meta)
    print(f"wrote {written} ({len(full)} rows, sha256 {HR._sha256(written)})", flush=True)
    print(json.dumps({k: (v["rows"], v["full_37_share"]) for k, v in per_arm.items()}), flush=True)


LREF_TFS: tuple[str, ...] = ("1m", "5m", "15m", "1h", "2h", "4h")


def l_ref(raw: Path) -> tuple[dict[str, float], dict[str, str], dict[str, Any]]:
    """L_REF[tf] (quant H1 as corrected on #545): the median ATR14 of every decision bar in the broker stores' sessions
    L_REF_SESSIONS (2026-10-01..11-06), mean of icm and vantage; with the sha256 of every input file."""
    lo, hi = HR.L_REF_SESSIONS
    sha: dict[str, str] = {}
    per: dict[str, dict[str, Any]] = {}
    for broker, account in BROKERS.items():
        for f in sorted((raw / "broker_m1" / account).glob(f"{account}_m1_*.parquet")):
            sha[f.name] = HR._sha256(f)
        b = _broker_minutes(raw, account)
        for tf in LREF_TFS:
            level, n = HR.ref_level(H.decision_bars(b, tf), lo, hi)
            per.setdefault(tf, {})[broker] = {"level": level, "sessions": n}
    ref = {tf: float(np.mean([v["level"] for v in per[tf].values()])) for tf in LREF_TFS}
    return ref, sha, per


def lref(a: argparse.Namespace) -> None:
    ref, sha, per = l_ref(Path(a.bars))
    lo, hi = HR.L_REF_SESSIONS
    spreads = {br: HR.ref_spread(_broker_minutes(Path(a.bars), acc), lo, hi) for br, acc in BROKERS.items()}
    s_ref = float(np.mean([v[0] for v in spreads.values()]))
    print(json.dumps({"L_REF": ref, "L_REF_INPUT_SHA": sha, "per_broker": per, "s_ref": s_ref,
                      "s_ref_per_broker": spreads}, indent=1, sort_keys=True))
    if HR.L_REF and any(abs(HR.L_REF[t] - ref[t]) > 1e-12 * max(1.0, ref[t]) for t in ref):
        raise SystemExit("the frozen L_REF differs from its inputs: refused")
    if sha != HR.L_REF_INPUT_SHA or any(abs(v - s_ref) > 1e-12 for v in HR.S_REF.values()):
        raise SystemExit("the frozen S_REF or the input sha differs from the inputs: refused")


def stamp(a: argparse.Namespace) -> None:
    """Add the frozen reference fields (`history_rows.ref_fields`) to manifests written before they existed. The
    parquet and its sha256 are untouched."""
    for man in sorted(Path(a.out).glob("rows_*.json")):
        meta = json.loads(man.read_text())
        meta.update(HR.ref_fields())
        man.write_text(json.dumps(meta, indent=1, sort_keys=True, default=str))
        print(f"stamped {man.name}", flush=True)


def trim(a: argparse.Namespace) -> None:
    """Apply the memory rule (`history_rows.drop_short_memory`) to rows files built before it: memory recomputed from
    the learn minutes (`history_rows.memory_of`, the rule `engine_rows` uses), short rows dropped, the file and its
    manifest rewritten (sha256 new, counts per arm x tf, `short_memory_dropped`). Features and labels are unchanged."""
    out = Path(a.out)
    b1 = W.read_window_bars(Path(a.bars), "learn", warmup_days=0)
    holdout_guard.refuse(b1, what="history-row bars")
    minutes = H.history_minutes(b1)
    for name in ("rows_native", "rows_variants"):
        p = out / f"{name}.parquet"
        if not p.exists():
            continue
        meta = json.loads((out / f"{name}.json").read_text())
        rows = pd.read_parquet(p)
        mem = HR.memory_of(minutes, utc_index(rows["decision_utc"]))
        rows["memory_from_utc"] = mem["memory_from_utc"].to_numpy()
        rows["memory_minutes"] = mem["memory_minutes"].to_numpy()
        kept, short = HR.drop_short_memory(rows)
        for key, cell in meta.get("cells", {}).items():
            arm_k, tf_k = key.split("|")
            g = kept[(kept["arm"] == arm_k) & (kept["tf"] == tf_k)]
            cell.update(short_memory_dropped=short.get(key, 0), rows=len(g), days=int(g["session_day"].nunique()),
                        full_39_share=round(float(g[list(sr.FEATURES)].notna().all(axis=1).mean()), 4) if len(g) else 0.0,
                        full_37_share=round(float(g[list(ARM_COLUMNS)].notna().all(axis=1).mean()), 4) if len(g) else 0.0)
        keep = {k: v for k, v in meta.items() if k not in ("file", "sha256", "rows", "counts", "source", "seal",
                                                            "cost_model", "replay_version", "structural_nan")}
        keep.update(short_memory_dropped=short, trimmed_utc=str(pd.Timestamp.now(tz="UTC")),
                    memory_rule="rows whose engine memory holds fewer than ENGINE_MINUTES minutes are dropped (no "
                                "warm-up is read from test_old)")
        HR.write_rows(kept, out, name=name, meta=keep)
        print(f"{name}: {len(rows)} -> {len(kept)} rows; dropped {short}", flush=True)


def _broker_minutes(raw: Path, account: str) -> pd.DataFrame:
    files = sorted((raw / "broker_m1" / account).glob(f"{account}_m1_*.parquet"))
    b = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    b = b[[c for c in b.columns if c not in ("available_utc", "month", "source", "symbol", "year")]]
    b = b.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc").reset_index(drop=True)
    return b[utc_index(b["ts_utc"]) >= PARITY_FROM].reset_index(drop=True)


def parity(a: argparse.Namespace) -> None:
    """Features-only parity: the feed's VALUES (a reconciled broker minute's write time is ignored; point in time is
    not what this compares). Both feeds start at PARITY_FROM so the ENGINE_MINUTES windows hold the same minutes. The
    paired feature frames are kept locally (<out>/parity_features) so the verdict can be re-derived (`verdict`)."""
    raw = Path(a.bars)
    duk = pd.read_parquet(raw / "xauusd_1m_dukascopy_2026.parquet", filters=[("ts_utc", ">=", PARITY_FROM)])
    holdout_guard.refuse(duk, what="parity Dukascopy minutes")
    duk = duk.sort_values("ts_utc").reset_index(drop=True)
    rng = np.random.default_rng(SEED)
    keep = Path(a.out) / "parity_features"
    keep.mkdir(parents=True, exist_ok=True)
    spans: dict[str, Any] = {}
    for broker, account in BROKERS.items():
        brk = _broker_minutes(raw, account)
        end = min(utc_index(duk["visible_at"]).max(), utc_index(brk["visible_at"]).max())
        d = duk[utc_index(duk["visible_at"]) <= end].reset_index(drop=True)
        b = brk[utc_index(brk["visible_at"]) <= end].reset_index(drop=True)
        spans[broker] = {"from": str(PARITY_FROM), "to": str(end), "dukascopy_minutes": len(d), "broker_minutes": len(b)}
        for tf in PARITY_TFS:
            closes = np.intersect1d(epoch_ns(utc_index(H.decision_bars(d, tf)["visible_at"])),
                                    epoch_ns(utc_index(H.decision_bars(b, tf)["visible_at"])))
            closes = closes[closes > (PARITY_FROM + pd.Timedelta(days=3)).value]
            pick = np.sort(rng.choice(closes, min(a.sample, len(closes)), replace=False))
            keys = {tf: set(pick.tolist())}
            features(H.history_minutes(d), keys, a.workers, chunk=20).to_parquet(keep / f"{broker}_{tf}_dukascopy.parquet")
            features(H.history_minutes(b), keys, a.workers, chunk=20).to_parquet(keep / f"{broker}_{tf}_broker.parquet")
            print(f"parity features {broker} {tf}: {len(pick)} decisions", flush=True)
    (keep / "spans.json").write_text(json.dumps(spans, indent=1))
    verdict(a)


def candparity(a: argparse.Namespace) -> None:
    """Quant L2 on #542, descriptive: each card arm's rule run on each broker store (2026-10-01..11-06), its candidate
    decision bars after the first 3 days; the engine row on Dukascopy and on the broker at those decisions (features
    only), kept in <out>/parity_features/cand_*; and the live stop / ATR14 of each candidate (quant H1 test)."""
    raw = Path(a.bars)
    duk = pd.read_parquet(raw / "xauusd_1m_dukascopy_2026.parquet", filters=[("ts_utc", ">=", PARITY_FROM)])
    holdout_guard.refuse(duk, what="parity Dukascopy minutes")
    duk = duk.sort_values("ts_utc").reset_index(drop=True)
    blackout = H.load_blackout(Path(a.calendar) if a.calendar else raw / "calendar")
    keep = Path(a.out) / "parity_features"
    keep.mkdir(parents=True, exist_ok=True)
    stops: list[pd.DataFrame] = []
    for broker, account in BROKERS.items():
        brk = _broker_minutes(raw, account)
        end = min(utc_index(duk["visible_at"]).max(), utc_index(brk["visible_at"]).max())
        d = duk[utc_index(duk["visible_at"]) <= end].reset_index(drop=True)
        b = brk[utc_index(brk["visible_at"]) <= end].reset_index(drop=True)
        cand: list[pd.DataFrame] = []
        for arm_id in VOLCHECK_ARMS:          # live stops for the vol-match record; features below for card arms only
            tf = native_tf(arm_id)
            db = H.decision_bars(b, tf)
            arm = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id))
            c = R.candidates(arm, R.RuleContext(bars=db, b1=b, blackout_lo=blackout[0], blackout_hi=blackout[1]))
            if c.empty:
                continue
            idx = c["idx"].to_numpy(int)
            dec = utc_index(db["visible_at"])[idx]
            keep_ = np.asarray(dec > PARITY_FROM + pd.Timedelta(days=3))
            atr = HR.atr14_bars(db)[idx]
            frame = pd.DataFrame({"broker": broker, "arm": arm_id, "tf": tf, "decision_utc": dec,
                                  "stop_usd": c["risk_usd"].to_numpy(float), "atr14_usd": atr})[keep_]
            cand.append(frame)
            print(f"candparity {broker} {arm_id} {tf}: {len(frame)} candidates", flush=True)
        allc = pd.concat(cand, ignore_index=True)
        stops.append(allc)
        for tf_g, g in allc[allc["arm"].isin(ARMS)].groupby("tf"):
            keys = {str(tf_g): set(epoch_ns(utc_index(g["decision_utc"])).tolist())}
            features(H.history_minutes(d), keys, a.workers, chunk=20).to_parquet(keep / f"cand_{broker}_{tf_g}_dukascopy.parquet")
            features(H.history_minutes(b), keys, a.workers, chunk=20).to_parquet(keep / f"cand_{broker}_{tf_g}_broker.parquet")
    allstops = pd.concat(stops, ignore_index=True)
    allstops.to_parquet(keep / "cand_decisions.parquet")
    print(f"wrote {keep / 'cand_decisions.parquet'} ({len(allstops)} candidates)", flush=True)


def volcheck(a: argparse.Namespace) -> None:
    """Quant H1 test, decision-time quantities only (no label column is read): per stop_usd arm, the median stop /
    ATR14 of the vol-matched history rows against the median on the live broker candidates; recorded for the test."""
    rows = pd.read_parquet(Path(a.out) / "rows_native.parquet", columns=["arm", "tf", "stop_dist", "atr14_usd"])
    lit = Path(a.out) / "rows_native_literal_usd.parquet"
    lit_rows = pd.read_parquet(lit, columns=["arm", "stop_dist", "atr14_usd"]) if lit.exists() else None
    live = pd.read_parquet(Path(a.out) / "parity_features" / "cand_decisions.parquet")
    res: dict[str, Any] = {"rule": "|median history stop/ATR14 - median live| / live <= 0.25, per stop_usd arm",
                           "max_rel_diff": HR.VOLMATCH_MAX, **provenance(),
                           "l_ref": HR.L_REF, "arms": {}}
    for arm in VOLCHECK_ARMS:
        h = rows[rows["arm"] == arm]
        source = "rows_native"
        if h.empty and arm not in HR.CARD_C:
            h, source = decision_time_stops(arm, Path(a.bars), a.calendar), "decision-time candidates (not a card arm)"
        lv = live[live["arm"] == arm]
        hm = float(np.median(h["stop_dist"] / h["atr14_usd"]))
        lm = float(np.median(lv["stop_usd"] / lv["atr14_usd"])) if len(lv) else float("nan")
        rel = abs(hm - lm) / lm if lm else float("nan")
        cell: dict[str, Any] = {"tf": native_tf(arm), "atr_stop": arm in HR.ATR_STOP_ARMS, "history_n": len(h), "live_n": len(lv),
                "history_median": hm, "live_median": lm, "rel_diff": rel,
                                "card_arm": arm in HR.CARD_C, "history_source": source}
        # the pre-declared acceptance (quant H1, and ruling 2 for RBR15): pass at <= VOLMATCH_MAX
        cell["pass"] = bool(rel <= HR.VOLMATCH_MAX)         # every arm, RBR15 too (quant ruling 2 on #542)
        if lit_rows is not None and arm in HR.CARD_C:
            g = lit_rows[lit_rows["arm"] == arm]
            cell["literal_usd_history_median"] = float(np.median(g["stop_dist"] / g["atr14_usd"]))
        res["arms"][arm] = cell
        print(arm, json.dumps(cell), flush=True)
    text = json.dumps(res, indent=1, sort_keys=True) + "\n"
    (Path(a.out) / "volmatch.json").write_text(text)
    print(f"wrote {Path(a.out) / 'volmatch.json'}" + (f" and {a.record}" if a.record else ""), flush=True)
    if a.record:
        Path(a.record).write_text(text)


def verdict(a: argparse.Namespace) -> None:
    """The parity report from the kept feature frames: per (broker, tf, column) statistics and verdicts, and per arm
    the card's final order and parity[arm] (`history_rows.arm_order`, both brokers)."""
    keep = Path(a.out) / "parity_features"
    report: dict[str, Any] = {
        "spec": HR.PARITY_SPEC, "built_utc": str(pd.Timestamp.now(tz="UTC")), **provenance(),
        "rules": {"min_n": HR.PARITY_MIN_N, "mask_agree": HR.PARITY_MASK_AGREE, "min_rank_corr": HR.PARITY_MIN_RANK,
                  "max_mean_diff_broker_sd": HR.PARITY_MAX_MEAN_SD, "sd_ratio_dukascopy_over_broker": HR.PARITY_SD_RATIO,
                  "both_brokers": list(HR.PARITY_BROKERS)},
        "feature_version": HR.engine_feature_version(), "sample_per_tf": a.sample,
        "spans": json.loads((keep / "spans.json").read_text()), "brokers": {}, "card": "sr-v4 rev 3 (CARD_C, core-12 "
        "then the rest of P30)"}
    for broker in BROKERS:
        report["brokers"][broker] = {}
        for tf in PARITY_TFS:
            fd = pd.read_parquet(keep / f"{broker}_{tf}_dukascopy.parquet")
            fb = pd.read_parquet(keep / f"{broker}_{tf}_broker.parquet")
            report["brokers"][broker][tf] = HR.parity_stats(fd, fb, list(sr.FEATURES))
            if len(fd) < a.sample:          # fewer common decision closes in the window than the sample asked for
                report.setdefault("short_sample", {}).setdefault(broker, {})[tf] = len(fd)
            n_pass = sum(s["pass"] for s in report["brokers"][broker][tf].values())
            print(f"parity {broker} {tf}: {n_pass}/{len(sr.FEATURES)} columns pass", flush=True)
    report["arms"] = {arm: HR.arm_order(report, arm, native_tf(arm)) for arm in ARMS if arm in HR.CARD_C}
    if (keep / "cand_decisions.parquet").exists():
        dec = pd.read_parquet(keep / "cand_decisions.parquet")
        cb: dict[str, Any] = {"descriptive": True, "note": "quant L2 on #542: the bars where each arm fires; not a "
                                                           "gate", "brokers": {}}
        for broker in BROKERS:
            cb["brokers"][broker] = {}
            for arm in report["arms"]:
                tf = native_tf(arm)
                pd_ = keep / f"cand_{broker}_{tf}_dukascopy.parquet"
                if not pd_.exists():
                    continue
                mine = set(epoch_ns(utc_index(dec[(dec["broker"] == broker) & (dec["arm"] == arm)]["decision_utc"])).tolist())
                fd, fb = pd.read_parquet(pd_), pd.read_parquet(keep / f"cand_{broker}_{tf}_broker.parquet")
                fd = fd[[t in mine for t in epoch_ns(utc_index(fd["decision_utc"]))]]
                fb = fb[[t in mine for t in epoch_ns(utc_index(fb["decision_utc"]))]]
                order = [c for c in report["arms"][arm]["order"] if c != "side"]
                cb["brokers"][broker][arm] = {"tf": tf, "n": len(fd), "columns": HR.parity_stats(fd, fb, order)}
        report["candidate_bars"] = cb
    report["parity"] = {arm: v["pass"] for arm, v in report["arms"].items()}
    text = json.dumps(report, indent=1, sort_keys=True, default=str) + "\n"
    (Path(a.out) / "parity.json").write_text(text)
    print(f"wrote {Path(a.out) / 'parity.json'}" + (f" and {a.record}" if a.record else ""), flush=True)
    if a.record:
        Path(a.record).parent.mkdir(parents=True, exist_ok=True)
        Path(a.record).write_text(text)


def oracle(a: argparse.Namespace) -> None:
    """The card's code parity oracle: >= ORACLE_N stored decisions per native timeframe re-built by
    `history_replay.features_at` (the engine snapshot function); max abs diff and NaN-mask agreement recorded."""
    rows = pd.read_parquet(Path(a.out) / "rows_native.parquet", columns=["tf", "decision_utc", *sr.FEATURES])
    rows = rows.drop_duplicates(["tf", "decision_utc"]).reset_index(drop=True)
    b1 = W.read_window_bars(Path(a.bars), "learn", warmup_days=0)
    _G["minutes"] = H.history_minutes(b1)
    rng = np.random.default_rng(SEED + 1)
    res: dict[str, Any] = {"rows_file": "rows_native.parquet",
                           "rows_sha256": HR._sha256(Path(a.out) / "rows_native.parquet"),
                           "rows_feature_version": HR.engine_feature_version(),
                           "feature_version": HR.serving_feature_version(), **provenance(), "timeframes": {}}
    for tf, g in rows.groupby("tf"):
        pick = g.iloc[np.sort(rng.choice(len(g), min(a.oracle_n, len(g)), replace=False))]
        ns = epoch_ns(utc_index(pick["decision_utc"]))
        jobs = [(str(tf), ns[i::a.workers].tolist()) for i in range(a.workers)]
        with _pool(a.workers) as ex:
            ref = pd.concat(list(ex.map(_ref_job, [j for j in jobs if j[1]])), ignore_index=True)
        ref["decision_utc"] = pd.to_datetime(ref["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
        got = pick.assign(decision_utc=pd.to_datetime(pick["decision_utc"], utc=True).astype("datetime64[ns, UTC]"))
        j = got.merge(ref, on="decision_utc", suffixes=("", "_ref"))
        worst, masks = 0.0, 0
        for c in sr.FEATURES:
            x = j[c].to_numpy(float)
            y = j[f"{c}_ref"].to_numpy(float) if f"{c}_ref" in j else np.full(len(j), np.nan)
            masks += int((np.isfinite(x) != np.isfinite(y)).sum())
            both = np.isfinite(x) & np.isfinite(y)
            if both.any():
                worst = max(worst, float(np.max(np.abs(x[both] - y[both]))))
        res["timeframes"][str(tf)] = {"n": len(j), "max_abs_diff": worst, "mask_differs": masks,
                        "pass": len(j) >= min(a.oracle_n, len(g)) and worst <= 1e-9 and masks == 0}
        print(f"oracle {tf}: {res['timeframes'][str(tf)]}", flush=True)
    res["pass"] = bool(res["timeframes"]) and all(v["pass"] for v in res["timeframes"].values())
    text = json.dumps(res, indent=1, sort_keys=True) + "\n"
    (Path(a.out) / "oracle.json").write_text(text)
    print(f"wrote {Path(a.out) / 'oracle.json'}" + (f" and {a.record}" if a.record else ""), flush=True)
    if a.record:
        Path(a.record).write_text(text)


def _ref_job(job: tuple[str, list[int]]) -> pd.DataFrame:
    tf, ns = job
    return H.features_at(_G["minutes"], tf, pd.DatetimeIndex(pd.to_datetime(np.asarray(ns, np.int64), utc=True)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("phase", choices=("native", "variants", "parity", "verdict", "oracle", "trim", "lref", "candparity", "volcheck", "stamp"))
    ap.add_argument("--bars", default=str(ROOT / "raw"))
    ap.add_argument("--calendar", default=None)
    ap.add_argument("--out", default=str(Path.home() / "tmp" / "hr-rows-1129"))
    ap.add_argument("--workers", type=int, default=2)      # resource cap 2026-11-29
    ap.add_argument("--sample", type=int, default=PARITY_SAMPLE)
    ap.add_argument("--record", default=None, help="parity: also write the report here (the recorded artifact)")
    ap.add_argument("--oracle-n", type=int, default=2000)
    ap.add_argument("--literal", action="store_true", help="native/variants: the literal-$ sensitivity (k = 1)")
    ap.add_argument("--feature-cache", nargs="*", default=None,
                    help="rows files (names under --out) whose feature rows are reused")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the tree state; read and write nothing")
    a = ap.parse_args(argv)
    if a.phase in WRITING_PHASES:
        head, dirty = git_state()
        if a.dry_run:
            print(json.dumps({"phase": a.phase, "out": a.out, "record": a.record, "literal": a.literal,
                              "git_head": head, "git_dirty": dirty, "would_refuse": dirty}), flush=True)
            return 0
        if dirty:
            raise SystemExit(f"{a.phase}: the working tree at {head[:12]} has uncommitted changes: refused (the "
                             f"rows and records must be reproducible from git_head; commit first, or --dry-run)")
    jobs = {"parity": parity, "verdict": verdict, "oracle": oracle, "trim": trim, "lref": lref,
            "candparity": candparity, "volcheck": volcheck, "stamp": stamp}
    if a.phase in jobs:
        jobs[a.phase](a)
    else:
        build(a.phase, a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
