"""Backlog 278 Stage 1: build the history-replay training rows (goldbot/research/history_rows.py) and the Dukascopy vs
broker feature parity report (quant C5 on PR #533; Q1/Q2 on #534; R1/R2 on #537).

Phases (run in this order; each is resumable, its output written atomically):
- `native`:   every pre-named arm (self_retrain.PRENAMED; RBR15 replays RB15's rule; RB1H is out of sr-v4) at its OWN
              timeframe (1m/5m for 8 of 10): the rows its live filter may use (quant Q1).
- `variants`: the same rules on 15m/1h/2h/4h decision bars (not native): rows for the multi-timeframe learner only.
              1d/1w are not built: the engine's 90,000-minute memory never holds MIN_BARS daily bars, so the live
              row is empty there (feature_snapshots TF_QUOTAS 1d/1w = 0) and no parity can hold.
- `parity`:   features only (never an outcome): the engine row (`history_rows.engine_rows`, same ENGINE_MINUTES rule)
              on Dukascopy and on each broker's M1 store at the same decision bars from 2026-10-01 (both feeds read
              from that minute, so the windows match), per (broker, tf, column), and parity[arm] per broker.

Learn window only (2010-01-01..2017-12-31): bars read with no warm-up, decisions and horizons sealed
(`history_rows.assert_sealed`). Output in --out (default ~/tmp/hr-rows-1129): rows_<phase>.parquet + .json, parity.json.
Market data stays local; nothing here is published.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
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

ARMS: tuple[str, ...] = sr.PRENAMED                  # RB1H dropped from sr-v4 (quant #537)
REPLAY_AS: dict[str, str] = {new: old for old, new in sr.HISTORY_OF.items()}
VARIANT_TFS: tuple[str, ...] = ("15m", "1h", "2h", "4h")
PARITY_TFS: tuple[str, ...] = ("1m", "5m", "15m", "1h", "2h", "4h")
PARITY_FROM = pd.Timestamp("2026-10-01", tz="UTC")
BROKERS: dict[str, str] = {"icm": "icm-demo", "vantage": "vantage-demo"}
PARITY_SAMPLE = 240
VALIDATE = 25                                        # decisions per tf re-checked against features_at, bit for bit
SEED = 20261129
ARM_COLUMNS: tuple[str, ...] = tuple(c for c in HR.INPUTS_38 if c != "side")   # default final order (market columns)


def native_tf(arm_id: str) -> str:
    return H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).timeframe


def candidate_rows(arm_id: str, tf: str, b1: pd.DataFrame, db: pd.DataFrame,
                   blackout: tuple[np.ndarray, np.ndarray]) -> pd.DataFrame:
    """The arm's candidates on `tf` decision bars with the live engine's stop, target and hold
    (engine/exploration.py `_pending`: stop = risk_usd, target = target_r x risk_usd, hold = max_bars + 1 bars;
    replay-only arms carry no pyramid adds), sealed to learn."""
    arm = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).model_copy(update={"timeframe": tf})
    c = R.candidates(arm, R.RuleContext(bars=db, b1=b1, blackout_lo=blackout[0], blackout_hi=blackout[1]))
    if c.empty:
        return pd.DataFrame(columns=list(HR.ROW_COLS))
    idx = c["idx"].to_numpy(int)
    dec = utc_index(db["visible_at"])[idx]
    side = c["side"].to_numpy(float)
    risk = c["risk_usd"].to_numpy(float)
    hold = (c["max_bars"].to_numpy(int) + 1) * tf_seconds(tf)
    ns = epoch_ns(dec)
    rows = pd.DataFrame({"candidate_id": [f"{arm_id}:{tf}:{int(t)}:{int(s)}" for t, s in zip(ns, side, strict=True)],
                         "arm": arm_id, "tf": tf, "native": tf == native_tf(arm_id), "side": side,
                         "decision_utc": dec, "session_day": H.session_day(dec).astype(str), "stop_dist": risk,
                         "target_dist": c["target_r"].to_numpy(float) * risk, "max_hold_s": hold.astype(float)})
    rows["horizon_end_utc"] = sr.horizon_end(rows)
    ok = np.asarray((dec >= HR.LEARN_FROM) & (dec < HR.SEAL)) & np.asarray(rows["horizon_end_utc"] < HR.SEAL)
    ok &= np.isfinite(risk) & (risk > 0)
    return rows[ok].reset_index(drop=True)[list(HR.ROW_COLS)]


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
        pick = g.iloc[np.sort(rng.choice(len(g), min(VALIDATE, len(g)), replace=False))]
        ref = H.features_at(minutes, str(tf), pd.DatetimeIndex(pick["decision_utc"])).set_index("decision_utc")
        got = pick.set_index("decision_utc")
        bad = [c for c in sr.FEATURES if not np.array_equal(
            got[c].to_numpy(float), ref[c].to_numpy(float) if c in ref else np.full(len(got), np.nan), equal_nan=True)]
        res[str(tf)] = {"n": len(pick), "columns_differ": bad}
        if bad:
            raise AssertionError(f"{tf}: engine_rows differs from features_at on {bad}")
    return res


# ---------------------------------------------------------------------------------------------- phases
def build(phase: str, a: argparse.Namespace) -> None:
    out = Path(a.out)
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
    for arm, tf in cells:
        if tf not in dbs:
            dbs[tf] = H.decision_bars(b1, tf)
        r = candidate_rows(arm, tf, b1, dbs[tf], blackout)
        print(f"{phase} {arm} {tf}: {len(r)} candidates", flush=True)
        frames.append(r)
    rows = HR.concat_rows(frames, HR.ROW_COLS)
    keys: dict[str, set[int]] = {}
    for tf_key, g in rows.groupby("tf"):
        keys[str(tf_key)] = set(epoch_ns(utc_index(g["decision_utc"])).tolist())
    minutes = H.history_minutes(b1)
    t0 = time.time()
    feats = features(minutes, keys, a.workers)
    print(f"features: {len(feats)} rows in {time.time() - t0:.0f}s", flush=True)
    check = validate(minutes, feats)
    costs = HR.HistoryCosts(dtb3=load_fred(Path(a.bars) / "daily" / "fred_DTB3.parquet"))
    lab = labels(HR.label_bars(b1), rows, costs, a.workers)
    feats["decision_utc"] = pd.to_datetime(feats["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
    rows["decision_utc"] = pd.to_datetime(rows["decision_utc"], utc=True).astype("datetime64[ns, UTC]")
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
                                  "card_inputs": HR.card_inputs(arm_k)}
    meta = {"phase": phase, "window": "learn", "built_utc": str(pd.Timestamp.now(tz="UTC")),
            "git_head": os.popen(f"git -C {ROOT} rev-parse HEAD").read().strip(),
            "feature_version": HR.engine_feature_version(), "engine_minutes": 90_000, "cost_model": costs.version(),
            "cost_priors": {"prior_usd": costs.prior_usd, "commission_rt_per_oz": costs.commission_rt_per_oz,
                            "markup_pct": [costs.markup_long_pct, costs.markup_short_pct], "swap_rate": "FRED DTB3 "
                            "as of session-day start (available_utc)", "server_tz": costs.server_tz},
            "validated_vs_features_at": check, "cells": per_arm, "short_memory_dropped": short,
            "memory_rule": "rows whose engine memory holds fewer than ENGINE_MINUTES minutes are dropped (no warm-up "
                           "is read from test_old)",
            "card_inputs_rule": "sr-v4 card rev 3 R4: frozen c + 1 (intercept), never 0"}
    HR.write_rows(full, out, name=f"rows_{phase}", meta=meta)
    print(json.dumps({k: (v["rows"], v["full_37_share"]) for k, v in per_arm.items()}), flush=True)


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


def verdict(a: argparse.Namespace) -> None:
    """The parity report from the kept feature frames: per (broker, tf, column) statistics and verdicts, and per arm
    the card's final order and parity[arm] (`history_rows.arm_order`, both brokers)."""
    keep = Path(a.out) / "parity_features"
    report: dict[str, Any] = {
        "spec": HR.PARITY_SPEC, "built_utc": str(pd.Timestamp.now(tz="UTC")),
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
    report["parity"] = {arm: v["pass"] for arm, v in report["arms"].items()}
    text = json.dumps(report, indent=1, sort_keys=True, default=str) + "\n"
    (Path(a.out) / "parity.json").write_text(text)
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
    res: dict[str, Any] = {}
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
        res[str(tf)] = {"n": len(j), "max_abs_diff": worst, "mask_differs": masks,
                        "pass": len(j) >= min(a.oracle_n, len(g)) and worst <= 1e-9 and masks == 0}
        print(f"oracle {tf}: {res[str(tf)]}", flush=True)
    (Path(a.out) / "oracle.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")


def _ref_job(job: tuple[str, list[int]]) -> pd.DataFrame:
    tf, ns = job
    return H.features_at(_G["minutes"], tf, pd.DatetimeIndex(pd.to_datetime(np.asarray(ns, np.int64), utc=True)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("phase", choices=("native", "variants", "parity", "verdict", "oracle", "trim"))
    ap.add_argument("--bars", default=str(ROOT / "raw"))
    ap.add_argument("--calendar", default=None)
    ap.add_argument("--out", default=str(Path.home() / "tmp" / "hr-rows-1129"))
    ap.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2) - 4)))
    ap.add_argument("--sample", type=int, default=PARITY_SAMPLE)
    ap.add_argument("--record", default=None, help="parity: also write the report here (the recorded artifact)")
    ap.add_argument("--oracle-n", type=int, default=2000)
    a = ap.parse_args(argv)
    if a.phase in ("parity", "verdict", "oracle", "trim"):
        {"parity": parity, "verdict": verdict, "oracle": oracle, "trim": trim}[a.phase](a)
    else:
        build(a.phase, a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
