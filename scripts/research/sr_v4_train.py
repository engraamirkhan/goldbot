"""sr-v4 trainer (goldbot/research/sr_v4.py; docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md, card
section 9 steps 4-6, with the quant's rulings on PR #555). Two commands:

- `fit`: refuses unless --k-booked names a booked registry trial row {"spec": "sr-v4", "arm": <arm>} for every arm
  (checked against --registry BEFORE any row is read). Then:
  - the rows' provenance (quant M2 on #542): the file's sha256 is the pinned --expected-sha, the cost model exactly
    `hr-r2-vm-v2`, the parity report's feature version, replay r2; the cost priors and rev 5's s_REF from the manifest;
  - --live-costs, its sha256 the pinned --live-costs-sha (ruling 8): each arm's live median cost(x) in R from the
    decision-time columns of its live candidates in 2026-10-01..11-06, at k = 1 with v0's history night_share;
  - the rows through `history_rows.load_history_rows` (the pinned rows_native file only, the vol-match record
    --volmatch, parity-masked at both brokers); per arm its
    final order (`sr_v4.final_order`), the r11 C/F/P session-month tier drop, the decision-time quotes from the 1m
    learn bars (`--bars`, the Dukascopy raw dir; a quote older than 5 min excludes the row, counted), the ±1-bar
    feature frames for the shift leg on a seeded sample (`history_rows.engine_rows`), and `sr_v4.fit_arm` (leak
    suite, walk-forward, history read, v0).
  Writes to --out (local, ADR 0048): <arm>.json (report record), <arm>.v0.json (served LogitModel),
  <arm>.offset.json (OffsetModel), <arm>.oof.parquet (ĝ, cost(x), keep: no label column) and manifest.json.
- `register`: Phase A. Each non-HARMFUL arm's v0 as a SHADOW sr-v4 row of aux.db `self_retrain_models` for every
  broker where its parity passes, only under a code-oracle record (--oracle) naming the fit's rows sha and the engine's
  feature version with a pass at the arm's tf (ruling 7). A row already registered is skipped, so a rerun finishes.
  The engine scores every candidate of the arm with it and gates nothing.

Nothing here books K, reads confirm or the holdout, or reaches an order.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from goldbot.base import load_record_json  # noqa: E402
from goldbot.config import load_settings  # noqa: E402
from goldbot.data.timeutil import utc_index  # noqa: E402
from goldbot.research import history_rows as HR  # noqa: E402
from goldbot.research import objective as O  # noqa: E402
from goldbot.research import self_retrain as sr  # noqa: E402
from goldbot.research import sr_v4 as V4  # noqa: E402

DEFAULT_ROWS = Path.home() / "tmp" / "hr-rows-1129"
DEFAULT_OUT = Path.home() / "tmp" / "sr-v4"


def _registry(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise V4.KNotBooked(f"sr-v4: registry {path} not found: the booked K rows cannot be checked (refused)")
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _arms(a: argparse.Namespace) -> tuple[str, ...]:
    arms = tuple(x.strip() for x in a.arms.split(",") if x.strip()) if a.arms else V4.ARMS
    unknown = sorted(set(arms) - set(V4.ARMS))
    if unknown:
        raise SystemExit(f"not sr-v4 arms: {unknown} (card section 1: {list(V4.ARMS)})")
    return arms


def _tiers(path: Path, instrument: str) -> dict[str, str]:
    from goldbot.research.feature_store import Tiers
    return dict(Tiers.from_csv(path).table.get(instrument, {}))


def shift_frames(minutes: pd.DataFrame, rows: pd.DataFrame, tf: str, *, n: int,
                 seed: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The engine's features one decision bar after (+1) and before (−1) each decision of a seeded sample of `rows`
    (`history_rows.engine_rows`, the engine's own memory rule): candidate_id, the newest bar's availability
    (`available_utc_max`) and the sr-v2 features. The neighbours are bars that exist (`sr_v4.neighbour_bar_closes`):
    a decision at the 21:00 UTC break or a Friday close shifts to the next bar after the gap, never into it (code
    re-check MEDIUM on #555). A decision with no bar on one side (the ends of the data) is left out."""
    sample = rows.sample(n=min(n, len(rows)), random_state=seed).sort_values("decision_utc")
    plus_t, minus_t = V4.neighbour_bar_closes(minutes, tf, utc_index(sample["decision_utc"]))
    keep: np.ndarray = ~(np.asarray(plus_t.isna(), dtype=bool) | np.asarray(minus_t.isna(), dtype=bool))
    sample, plus_t, minus_t = sample[keep], plus_t[keep], minus_t[keep]
    out = []
    for shifted in (plus_t, minus_t):
        f = HR.engine_rows(minutes, tf, shifted)
        f.index = utc_index(f["decision_utc"])
        frame = pd.DataFrame({"candidate_id": sample["candidate_id"].to_numpy(),
                              "available_utc_max": f["available_utc_max"].reindex(shifted).to_numpy()})
        for c in sr.FEATURES:
            frame[c] = f[c].reindex(shifted).to_numpy(dtype=float)
        out.append(frame)
    return out[0], out[1]


def fit(a: argparse.Namespace) -> None:
    cfg = load_settings().research.self_retrain_v4
    arms = _arms(a)
    booked = V4.require_k_booked(a.k_booked, _registry(Path(a.registry)), arms)     # K first: nothing read before
    rows_dir = Path(a.rows_dir)
    meta = json.loads((rows_dir / "rows_native.json").read_text())
    parity_path = Path(a.parity) if a.parity else rows_dir / "parity.json"
    report = json.loads(parity_path.read_text())
    V4.check_rows_provenance(meta, HR._sha256(rows_dir / "rows_native.parquet"), report, expected_sha=a.expected_sha)
    dc = V4.DecisionCost.from_manifest(meta)
    live_path = Path(a.live_costs)
    live_sha = HR._sha256(live_path)
    if live_sha != a.live_costs_sha:
        raise V4.RowsRefused(f"--live-costs sha256 {live_sha[:12]} is not the pinned {str(a.live_costs_sha)[:12]}")
    live_doc = json.loads(live_path.read_text())
    tiers = _tiers(Path(a.tiers), a.instrument)
    rows = HR.load_history_rows(rows_dir, broker=a.broker, parity=parity_path,
                                expected_sha={"rows_native": a.expected_sha}, volmatch=Path(a.volmatch))
    from goldbot.research import history_replay as H
    from goldbot.research import windows as W
    bars = W.read_window_bars(Path(a.bars), "learn", warmup_days=0)
    minutes = H.history_minutes(bars)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"spec": V4.SPEC_VERSION, "prereg": V4.PREREG, "amendment": V4.AMENDMENT,
                                "rows_sha256": meta.get("sha256"), "expected_sha": a.expected_sha,
                                "live_costs_sha256": live_sha, "s_ref": dc.s_ref, "s_ref_sha256": dc.s_ref_sha256,
                                "rows_feature_version": meta.get("feature_version"),
                                "cost_model": meta.get("cost_model"), "parity_sha256": HR._sha256(parity_path),
                                "tiers": str(a.tiers), "built_utc": str(pd.Timestamp.now(tz="UTC")), "arms": {}}
    for arm in arms:
        tf = V4.NATIVE_TF[arm]
        r = rows[(rows["arm_id"] == arm) & (rows["tf"] == tf)].reset_index(drop=True)
        order = V4.final_order(report, arm)
        r, tier_counts = V4.drop_tiered(r, tiers)
        if not {"spread_dec_usd", "price_dec"} <= set(r.columns):        # the rows lane's own quotes, else the bars'
            spread, mid = V4.decision_quotes(bars, utc_index(r["decision_utc"]))
            r = r.assign(spread_dec_usd=spread, price_dec=mid)
        spread = r["spread_dec_usd"].to_numpy(dtype=float)
        unquoted = int((~np.isfinite(spread)).sum())
        r = r[np.isfinite(spread)].reset_index(drop=True)
        ns = V4.night_share_of(V4.v0_rows(r), dc)          # v0's history night_share (exit times only)
        live = V4.check_live_costs(live_doc, file_sha256=live_sha, expected_sha=a.live_costs_sha,
                                   night_share={arm: ns}, arms=(arm,))
        shift = shift_frames(minutes, r, tf, n=a.shift_sample, seed=cfg.seed)
        rec = V4.fit_arm(r, arm, order["order"], cfg, k_row=booked[arm], live_cost_r=live[arm], dc=dc, shift=shift)
        v0: V4.V0 = rec.pop("v0")
        oof: pd.DataFrame = rec.pop("oof")
        sha = V4.v0_sha(v0.served, {"rows_sha256": meta.get("sha256"), "arm": arm, "order": order["order"],
                                    "k_row": booked[arm]}, str(meta.get("cost_model")))
        rec |= {"parity": order, "tiers": tier_counts, "unquoted_dropped": unquoted, "v0_sha": sha,
                "rows_sha256": meta.get("sha256"),
                "parity_by_broker": {b: HR.arm_parity(report, b, tf, order["order"]) for b in HR.PARITY_BROKERS}}
        (out / f"{arm}.v0.json").write_text(v0.served.model_dump_json())
        (out / f"{arm}.offset.json").write_text(v0.offset.model_dump_json())
        oof[["candidate_id", "year", "session_day", "g_hat", "cost_x", "keep"]].to_parquet(out / f"{arm}.oof.parquet")
        (out / f"{arm}.json").write_text(json.dumps(rec | {"n_train_v0": v0.n_train}, indent=1, default=str))
        manifest["arms"][arm] = {"v0_sha": sha, "verdict": rec["verdict"]["verdict"], "rows": len(r)}
        print(f"{arm}: {len(r)} rows, verdict {rec['verdict']['verdict']}, v0 {sha[:12]}", flush=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, default=str))


def register(a: argparse.Namespace) -> None:
    from goldbot.engine.exploration import ledger_db
    fit_dir = Path(a.fit_dir)
    db = ledger_db(a.state_dir)
    act = pd.Timestamp(a.activation, tz="UTC") if a.activation else pd.Timestamp.now(tz="UTC")
    version = V4.serving_feature_version()
    oracle = json.loads(Path(a.oracle).read_text())
    fit_manifest = json.loads((fit_dir / "manifest.json").read_text())
    for p in sorted(fit_dir.glob("*.v0.json")):
        arm = p.name.split(".")[0]
        rec = json.loads((fit_dir / f"{arm}.json").read_text())
        served = load_record_json(sr.LogitModel, p.read_text(), source=str(p))
        offset = load_record_json(O.OffsetModel, (fit_dir / f"{arm}.offset.json").read_text(), source=str(p))
        v0 = V4.V0(offset=offset, served=served, night_share=float(rec["night_share_v0"]),
                   n_train=int(rec["n_train_v0"]), n_eff=float(rec["n_eff_v0"]))
        for broker in a.brokers.split(","):
            mv = V4.model_version_of(broker, arm, rec["v0_sha"])
            if V4.registered(db, mv):
                print(f"{arm} {broker}: {mv} already registered, skipped", flush=True)
                continue
            try:
                v = V4.register_v0(db, broker=broker, arm=arm, v0=v0, sha=rec["v0_sha"], feature_version=version,
                                   verdict=rec["verdict"]["verdict"], parity_pass=bool(rec["parity_by_broker"][broker]),
                                   oracle=oracle, rows_sha=str(rec["rows_sha256"]),
                                   rows_feature_version=str(fit_manifest.get("rows_feature_version")), activation=act,
                                   detail={"k_row": rec["k_row"],
                                           "rows_feature_version": fit_manifest.get("rows_feature_version")})
                print(f"{arm} {broker}: {v}", flush=True)
            except V4.NotServed as exc:
                print(f"{arm} {broker}: not served ({exc})", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("--k-booked", required=True, help="registry row refs (trial numbers or config hashes, comma-separated) "
                   "booking one sr-v4 trial per arm, written by the evaluator before the fit")
    f.add_argument("--expected-sha", required=True, help="the rows_native.parquet sha256 this fit pins (quant M2)")
    f.add_argument("--live-costs", required=True, help="the live median cost(x) document (sr_v4.live_costs_record)")
    f.add_argument("--live-costs-sha", required=True, help="its sha256, pinned (ruling 8)")
    f.add_argument("--registry", default=str(ROOT / load_settings().research.registry))
    f.add_argument("--rows-dir", default=str(DEFAULT_ROWS))
    f.add_argument("--parity", default=None)
    f.add_argument("--volmatch", required=True, help="the rows lane's vol-match acceptance record (H1 on #542)")
    f.add_argument("--bars", required=True, help="the Dukascopy 1m raw dir (windows.read_window_bars, learn)")
    f.add_argument("--tiers", required=True, help="the r11-v2.1 tiers csv (feature_store.Tiers)")
    f.add_argument("--instrument", default="XAUUSD")
    f.add_argument("--broker", default=HR.PARITY_BROKERS[0], help="the loader's parity mask (both brokers required)")
    f.add_argument("--arms", default=None)
    f.add_argument("--shift-sample", type=int, default=V4.SHIFT_SAMPLE, help="rows per arm for the ±1-bar shift leg")
    f.add_argument("--out", default=str(DEFAULT_OUT))
    r = sub.add_parser("register")
    r.add_argument("--fit-dir", default=str(DEFAULT_OUT))
    r.add_argument("--state-dir", required=True)
    r.add_argument("--oracle", required=True, help="the code-oracle record: rows_sha256, rows_feature_version, "
                   "feature_version (the engine's) and timeframes[tf].pass")
    r.add_argument("--brokers", default=",".join(HR.PARITY_BROKERS))
    r.add_argument("--activation", default=None)
    a = ap.parse_args(argv)
    {"fit": fit, "register": register}[a.cmd](a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
