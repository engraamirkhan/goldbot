"""sr-v4 trainer (goldbot/research/sr_v4.py; docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md, card
section 9 steps 4-6). Two commands:

- `fit`: refuses unless --k-booked names a booked registry trial row {"spec": "sr-v4", "arm": <arm>} for every arm
  (checked against --registry BEFORE any row is read). Then the rows' provenance (quant M2 on #542): the file's sha256
  is the pinned --expected-sha, the card rev 4 cost model, the parity report's feature version, replay r2; the cost
  priors; --live-costs (each arm's live median cost(x) in R, rev 4 HARMFUL_COSTS); the history rows through
  `history_rows.load_history_rows` (native rows only, parity-masked at both brokers); per arm its final order
  (`sr_v4.final_order`), the r11 C/F/P tier drop, the decision-time quotes from the 1m learn bars (`--bars`, the
  Dukascopy raw dir `history_replay_rows.py` reads), and `sr_v4.fit_arm` (leak suite, walk-forward, history read, v0).
  Writes to --out (local, ADR 0048): <arm>.json (report record), <arm>.v0.json (served LogitModel),
  <arm>.offset.json (OffsetModel), <arm>.oof.parquet (ĝ, cost(x), keep: no label column) and manifest.json.
- `register`: Phase A. Each non-HARMFUL arm's v0 as a SHADOW sr-v4 row of aux.db `self_retrain_models` for every
  broker where its parity passes; the engine scores every candidate of the arm with it and gates nothing.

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


def fit(a: argparse.Namespace) -> None:
    cfg = load_settings().research.self_retrain_v4
    arms = _arms(a)
    booked = V4.require_k_booked(a.k_booked, _registry(Path(a.registry)), arms)     # K first: nothing read before
    rows_dir = Path(a.rows_dir)
    meta = json.loads((rows_dir / "rows_native.json").read_text())
    parity_path = Path(a.parity) if a.parity else rows_dir / "parity.json"
    report = json.loads(parity_path.read_text())
    V4.check_rows_provenance(meta, HR._sha256(rows_dir / "rows_native.parquet"), report, expected_sha=a.expected_sha)
    dc = V4.DecisionCost()
    dc.check_manifest(meta)
    live_path = Path(a.live_costs)
    live = {str(k): float(v) for k, v in json.loads(live_path.read_text()).items()}
    missing = sorted(set(arms) - set(live))
    if missing:
        raise SystemExit(f"--live-costs has no live median cost(x) for {missing} (card rev 4 HARMFUL_COSTS)")
    tiers = _tiers(Path(a.tiers), a.instrument)
    rows = HR.load_history_rows(rows_dir, broker=a.broker, parity=parity_path, names=("rows_native",))
    from goldbot.research import windows as W
    bars = W.read_window_bars(Path(a.bars), "learn", warmup_days=0)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"spec": V4.SPEC_VERSION, "prereg": V4.PREREG, "amendment": V4.AMENDMENT,
                                "rows_sha256": meta.get("sha256"), "expected_sha": a.expected_sha,
                                "live_costs": live, "live_costs_sha256": HR._sha256(live_path), "rows_feature_version": meta.get("feature_version"),
                                "cost_model": meta.get("cost_model"), "parity_sha256": HR._sha256(parity_path),
                                "tiers": str(a.tiers), "built_utc": str(pd.Timestamp.now(tz="UTC")), "arms": {}}
    for arm in arms:
        r = rows[(rows["arm_id"] == arm) & (rows["tf"] == V4.NATIVE_TF[arm])].reset_index(drop=True)
        order = V4.final_order(report, arm)
        r, tier_counts = V4.drop_tiered(r, tiers)
        spread, mid = V4.decision_quotes(bars, utc_index(r["decision_utc"]))
        r = r.assign(spread_dec_usd=spread, price_dec=mid)
        unquoted = int((~np.isfinite(spread)).sum())
        r = r[np.isfinite(spread)].reset_index(drop=True)
        rec = V4.fit_arm(r, arm, order["order"], cfg, k_row=booked[arm], live_cost_r=live[arm], dc=dc)
        v0: V4.V0 = rec.pop("v0")
        oof: pd.DataFrame = rec.pop("oof")
        sha = V4.v0_sha(v0.served, {"rows_sha256": meta.get("sha256"), "arm": arm, "order": order["order"],
                                    "k_row": booked[arm]}, str(meta.get("cost_model")))
        rec |= {"parity": order, "tiers": tier_counts, "unquoted_dropped": unquoted, "v0_sha": sha,
                "parity_by_broker": {b: HR.arm_parity(report, b, V4.NATIVE_TF[arm], order["order"])
                                     for b in HR.PARITY_BROKERS}}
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
    for p in sorted(fit_dir.glob("*.v0.json")):
        arm = p.name.split(".")[0]
        rec = json.loads((fit_dir / f"{arm}.json").read_text())
        served = load_record_json(sr.LogitModel, p.read_text(), source=str(p))
        offset = load_record_json(O.OffsetModel, (fit_dir / f"{arm}.offset.json").read_text(), source=str(p))
        v0 = V4.V0(offset=offset, served=served, night_share=float(rec["night_share_v0"]),
                   n_train=int(rec["n_train_v0"]), n_eff=float(rec["n_eff_v0"]))
        for broker in a.brokers.split(","):
            try:
                v = V4.register_v0(db, broker=broker, arm=arm, v0=v0, sha=rec["v0_sha"], feature_version=version,
                                   verdict=rec["verdict"]["verdict"], parity_pass=bool(rec["parity_by_broker"][broker]),
                                   activation=act, detail={"k_row": rec["k_row"], "rows_feature_version":
                                                           json.loads((fit_dir / "manifest.json").read_text())
                                                           .get("rows_feature_version")})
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
    f.add_argument("--live-costs", required=True, help="JSON {arm: live median cost(x) in R} (rev 4 HARMFUL_COSTS)")
    f.add_argument("--registry", default=str(ROOT / load_settings().research.registry))
    f.add_argument("--rows-dir", default=str(DEFAULT_ROWS))
    f.add_argument("--parity", default=None)
    f.add_argument("--bars", required=True, help="the Dukascopy 1m raw dir (windows.read_window_bars, learn)")
    f.add_argument("--tiers", required=True, help="the r11-v2.1 tiers csv (feature_store.Tiers)")
    f.add_argument("--instrument", default="XAUUSD")
    f.add_argument("--broker", default=HR.PARITY_BROKERS[0], help="the loader's parity mask (both brokers required)")
    f.add_argument("--arms", default=None)
    f.add_argument("--out", default=str(DEFAULT_OUT))
    r = sub.add_parser("register")
    r.add_argument("--fit-dir", default=str(DEFAULT_OUT))
    r.add_argument("--state-dir", required=True)
    r.add_argument("--brokers", default=",".join(HR.PARITY_BROKERS))
    r.add_argument("--activation", default=None)
    a = ap.parse_args(argv)
    {"fit": fit, "register": register}[a.cmd](a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
