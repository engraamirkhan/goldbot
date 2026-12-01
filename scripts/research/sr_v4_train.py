"""sr-v4 trainer (goldbot/research/sr_v4.py; docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md, card
section 9 steps 4-6, with the quant's rulings on PR #555). Commands:

- `live-slip-export` (BRAIN, read-only), `live-rows` (Mac) and `live-costs` (Mac) build the --live-costs document
  (goldbot/research/sr_v4_live.py; runbook in docs/research/sr-v4-live-costs.md). `live-costs` reads label_exit_utc
  for v0's night_share, so it refuses exactly as `fit` does unless --k-booked names booked rows, and it computes
  night_share through `arm_rows` + `v0_night_share`, the fit's own path (the fit re-checks it to 1e-12).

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
from goldbot.data import holdout_guard  # noqa: E402
from goldbot.data.timeutil import utc_index  # noqa: E402
from goldbot.research import history_rows as HR  # noqa: E402
from goldbot.research import objective as O  # noqa: E402
from goldbot.research import self_retrain as sr  # noqa: E402
from goldbot.research import sr_v4 as V4  # noqa: E402

DEFAULT_ROWS = Path.home() / "tmp" / "hr-rows-1130"     # the pinned build (rev 6: f025cff1)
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


class Inputs:
    """What `fit` and `live-costs` both read, in the same order and under the same checks: the rows' manifest and
    provenance (quant M2), the parity report, the decision-cost priors, the tiers and the loader's rows."""

    def __init__(self, a: argparse.Namespace):
        rows_dir = Path(a.rows_dir)
        self.meta: dict[str, Any] = json.loads((rows_dir / "rows_native.json").read_text())
        self.parity_path = Path(a.parity) if a.parity else rows_dir / "parity.json"
        self.report: dict[str, Any] = json.loads(self.parity_path.read_text())
        V4.check_rows_provenance(self.meta, HR._sha256(rows_dir / "rows_native.parquet"), self.report,
                                 expected_sha=a.expected_sha)
        self.dc = V4.DecisionCost.from_manifest(self.meta)
        self.tiers = _tiers(Path(a.tiers), a.instrument)
        self.rows = HR.load_history_rows(rows_dir, broker=a.broker, parity=self.parity_path,
                                         expected_sha={"rows_native": a.expected_sha}, volmatch=Path(a.volmatch))


def arm_rows(inp: Inputs, arm: str, bars: pd.DataFrame | None) -> tuple[pd.DataFrame, dict[str, Any], dict[str, int],
                                                                         int]:
    """One arm's fit rows, the ONE path `fit` and `live-costs` share (so v0's night_share in the --live-costs document
    is the fit's to the bit): the arm at its native tf, its final order, the r11 C/F/P tier drop, the decision quotes
    (the rows lane's own, else `sr_v4.decision_quotes` on the learn bars) and the unquoted drop. Returns (rows, order,
    tier counts, unquoted dropped)."""
    tf = V4.NATIVE_TF[arm]
    r = inp.rows[(inp.rows["arm_id"] == arm) & (inp.rows["tf"] == tf)].reset_index(drop=True)
    order = V4.final_order(inp.report, arm)
    r, tier_counts = V4.drop_tiered(r, inp.tiers)
    if not {"spread_dec_usd", "price_dec"} <= set(r.columns):        # the rows lane's own quotes, else the bars'
        if bars is None:
            raise V4.RowsRefused(f"{arm}: rows without decision quotes and no --bars to take them from")
        spread, mid = V4.decision_quotes(bars, utc_index(r["decision_utc"]))
        r = r.assign(spread_dec_usd=spread, price_dec=mid)
    spread = r["spread_dec_usd"].to_numpy(dtype=float)
    unquoted = int((~np.isfinite(spread)).sum())
    return r[np.isfinite(spread)].reset_index(drop=True), order, tier_counts, unquoted


def v0_night_share(r: pd.DataFrame, dc: V4.DecisionCost) -> float:
    """v0's history night_share (exit times of v0's training rows only; ruling 1), as `sr_v4.fit_v0` computes it."""
    return V4.night_share_of(V4.v0_rows(r), dc)


def _learn_bars(path: str) -> pd.DataFrame:
    from goldbot.research import windows as W
    return W.read_window_bars(Path(path), "learn", warmup_days=0)


def fit(a: argparse.Namespace) -> None:
    cfg = load_settings().research.self_retrain_v4
    arms = _arms(a)
    booked = V4.require_k_booked(a.k_booked, _registry(Path(a.registry)), arms)     # K first: nothing read before
    inp = Inputs(a)
    meta, report, dc, parity_path = inp.meta, inp.report, inp.dc, inp.parity_path
    # Erratum 1: every arm's realised capacity before the live costs, the bars or the output dir are touched, so a
    # refused arm leaves no artifact (label-free: the rows' decision and horizon times only)
    # rows without the rows lane's own quotes take them from the bars (read only, nothing written yet)
    quoted = {"spread_dec_usd", "price_dec"} <= set(getattr(inp.rows, "columns", ()))
    pre_bars = None if quoted else _learn_bars(a.bars)
    fit_rows = {arm: arm_rows(inp, arm, pre_bars) for arm in arms}       # the fit reads exactly these rows
    for arm, (r, order, _t, _u) in fit_rows.items():
        V4.check_capacity(r, arm, order["order"], cfg)
    live_path = Path(a.live_costs)
    live_sha = HR._sha256(live_path)
    if live_sha != a.live_costs_sha:
        raise V4.RowsRefused(f"--live-costs sha256 {live_sha[:12]} is not the pinned {str(a.live_costs_sha)[:12]}")
    live_doc = json.loads(live_path.read_text())
    from goldbot.research import history_replay as H
    bars = pre_bars if pre_bars is not None else _learn_bars(a.bars)
    minutes = H.history_minutes(bars)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"spec": V4.SPEC_VERSION, "prereg": V4.PREREG, "amendment": V4.AMENDMENT,
                                "rows_sha256": meta.get("sha256"), "expected_sha": a.expected_sha,
                                "live_costs_sha256": live_sha, "s_ref": dc.s_ref, "s_ref_sha256": dc.s_ref_sha256,
                                # quant N1: the priors this fit priced cost(x) with; register-serving pins their sha
                                "cost_priors": V4.cost_priors(dc), "cost_priors_sha256": V4.cost_priors_sha256(dc),
                                "rows_feature_version": meta.get("feature_version"),
                                "cost_model": meta.get("cost_model"), "parity_sha256": HR._sha256(parity_path),
                                "tiers": str(a.tiers), "built_utc": str(pd.Timestamp.now(tz="UTC")), "arms": {}}
    for arm in arms:
        tf = V4.NATIVE_TF[arm]
        r, order, tier_counts, unquoted = fit_rows[arm]
        ns = v0_night_share(r, dc)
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


def live_costs(a: argparse.Namespace) -> None:
    """The --live-costs document (`sr_v4.live_costs_record`) from the `live-rows` parquet: per arm its live rows at
    the brokers `sr_v4_live.live_brokers` names, priced at k = 1 with each row's slippage cell and v0's night_share
    through `arm_rows` + `v0_night_share`, the fit's own path. night_share reads label_exit_utc (an outcome), so K is
    checked first, exactly as `fit`, before any row is read."""
    from goldbot.research import sr_v4_live as L
    arms = _arms(a)
    booked = V4.require_k_booked(a.k_booked, _registry(Path(a.registry)), arms)     # K first: nothing read before
    inp = Inputs(a)
    bars = _learn_bars(a.bars) if a.bars else None
    live_path = Path(a.live_rows)
    live = pd.read_parquet(live_path)
    missing = (V4.LIVE_COST_COLUMNS | {"broker", "arm"}) - set(live.columns)
    if missing:
        raise V4.RowsRefused(f"--live-rows without {sorted(missing)}: not a `live-rows` output")
    per_arm: dict[str, pd.DataFrame] = {}
    night_share: dict[str, float] = {}
    rule: dict[str, Any] = {}
    for arm in arms:
        r, order, tier_counts, unquoted = arm_rows(inp, arm, bars)
        night_share[arm] = v0_night_share(r, inp.dc)
        brokers, why = L.live_brokers(inp.report, arm, order["order"])
        per_arm[arm] = live[(live["arm"] == arm) & live["broker"].isin(brokers)].reset_index(drop=True)
        rule[arm] = {"brokers": list(brokers), "reason": why, "tiers": tier_counts, "unquoted_dropped": unquoted,
                     "fit_rows": len(r)}
        print(f"{arm}: night_share {night_share[arm]:.12f} over {len(V4.v0_rows(r))} v0 rows; "
              f"{len(per_arm[arm])} live rows ({why})", flush=True)
    meta_path = live_path.with_suffix(".json")
    prov = {"rows_sha256": inp.meta.get("sha256"), "parity_sha256": HR._sha256(inp.parity_path),
            "live_rows_sha256": HR._sha256(live_path),
            "live_rows_meta": json.loads(meta_path.read_text()) if meta_path.exists() else None,
            "k_rows": {arm: {"trial": row.get("trial"), "config_hash": row.get("config_hash")}
                       for arm, row in booked.items()},
            "arms": rule, "built_utc": str(pd.Timestamp.now(tz="UTC"))}
    for arm in arms:      # quant on #570: the pooled and the icm-only median, both recorded (provenance only)
        icm = live[(live["arm"] == arm) & (live["broker"] == L.FALLBACK_BROKER)].reset_index(drop=True)
        pooled = V4.live_costs_record({arm: per_arm[arm]}, night_share=night_share, dc=inp.dc)["arms"][arm]
        icm_only = (V4.live_costs_record({arm: icm}, night_share=night_share, dc=inp.dc)["arms"][arm]["median_cost_r"]
                    if len(icm) else None)
        rule[arm]["median_cost_r"] = {"pooled": pooled["median_cost_r"], "icm_only": icm_only}
    doc = V4.live_costs_record(per_arm, night_share=night_share, dc=inp.dc, provenance=prov)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")
    print(f"wrote {out} sha256 {HR._sha256(out)} (pass it to fit as --live-costs-sha)", flush=True)


def live_rows(a: argparse.Namespace) -> None:
    """Mac, no outcome read and no K needed: each card arm's candidates on each broker's M1 store
    (`sr_v4_live.broker_candidates`, candparity's path) with their decision-time columns (`sr_v4_live.live_rows`):
    the broker's quote, DTB3 and the r2 slippage cell from the brain's `live-slip-export`. Writes --out (parquet) and
    its .json (counts and input shas)."""
    from goldbot.research import history_replay as H
    from goldbot.research import sr_v4_live as L
    raw = Path(a.bars)
    slip_path = Path(a.slip)
    slip = load_record_json(L.LiveSlip, slip_path.read_text(), source=str(slip_path))
    blackout = H.load_blackout(Path(a.calendar) if a.calendar else raw / "calendar")
    start = pd.Timestamp(V4.LIVE_COST_WINDOW[0], tz="UTC")
    cands, bars_by_broker = [], {}
    for broker in HR.PARITY_BROKERS:
        b = L.broker_minutes(raw, L.BROKER_ACCOUNTS[broker], start=start)
        bars_by_broker[broker] = b
        for arm in _arms(a):
            c = L.broker_candidates(arm, b, blackout, after=start + L.WARMUP)
            cands.append(c.assign(broker=broker))
            print(f"live-rows {broker} {arm}: {len(c)} candidates", flush=True)
    rows, counts = L.live_rows(pd.concat(cands, ignore_index=True), bars_by_broker, slip)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows.to_parquet(out)
    meta = {"spec": L.SLIP_SPEC, "window": list(V4.LIVE_COST_WINDOW), "rows": len(rows),
            "per_arm_broker": {str(k): int(n) for k, n in (rows["arm"] + "|" + rows["broker"]).value_counts().sort_index().items()},
            "excluded": counts, "slip_sha256": HR._sha256(slip_path), "warmup_days": L.WARMUP.days,
            "built_utc": str(pd.Timestamp.now(tz="UTC"))}
    out.with_suffix(".json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    print(f"wrote {out} ({len(rows)} rows), excluded {counts}", flush=True)


def live_slip_export(a: argparse.Namespace) -> None:
    """BRAIN, read-only (aux.db is read through a mode=ro URI into a private temp copy; nothing is written to it,
    and a missing aux.db refuses before anything is created): the r2 slippage cells of each parity
    broker for every session day of the live-cost window (`sr_v4_live.live_slip`) over the labeller's own legs
    (`exploration_data.ledger_legs` -> `bar_implied_stop_legs`), and DTB3 from the end of the holdout (FRED's public
    CSV, or --fredgraph-csv). Aggregates only: no trade row, account login or host."""
    import tempfile

    from goldbot.data.account_bars import account_bars_1m
    from goldbot.data.macro import fetch_fred_csv, fred_available_utc, parse_fredgraph_csv
    from goldbot.data.store import Store
    from goldbot.db.connection import Database
    from goldbot.ops import accounts as ACC
    from goldbot.ops.jobs import gold_symbols
    from goldbot.research import exploration_data as EX
    from goldbot.research import sr_v4_live as L
    db_file = Path(a.state_dir) / "aux.db"
    if not db_file.is_file():                       # before anything is opened or created (code review LOW 1, #570)
        raise FileNotFoundError(f"{db_file} not found: wrong --state-dir? (nothing created)")
    settings = load_settings()
    days = L.window_days()
    as_of = EX.session_start(days[-1])
    accs = [acc for acc in ACC.load_accounts(logins=False).values()]
    broker_of = {str(acc.account_id): str(acc.broker) for acc in accs}
    with tempfile.TemporaryDirectory(prefix="sr-v4-live-slip-") as tmp:
        copy = L.readonly_copy(db_file, Path(tmp))      # aux.db itself is only ever read through a mode=ro URI
        legs, excluded = EX.ledger_legs(Database.open(copy.parent, "aux", migrate=False), broker_of=broker_of,
                                        as_of=as_of)
    legs, cut = L.cut_holdout_legs(legs)                # before the stop legs: no holdout leg asks for bars
    store = Store(settings.data_root)
    symbols = gold_symbols(accs)
    bars_of = {}
    for account in sorted(set(legs.loc[legs["leg"] == "stop", "account_id"].astype(str))) if len(legs) else []:
        bars_of[account] = account_bars_1m(store, account_id=account, broker=broker_of[account],
                                           symbol=symbols.get(account, "XAUUSD"), start=L.LEG_BARS_FROM, end=as_of,
                                           as_of=as_of)
    legs, stop_no_bar = EX.bar_implied_stop_legs(legs, bars_of)
    obs = parse_fredgraph_csv(Path(a.fredgraph_csv).read_text(), "DTB3") if a.fredgraph_csv else \
        fetch_fred_csv("DTB3", start=str(holdout_guard.HOLDOUT_END.date()))
    # quant F2 on #570: a value DATED in the holdout (2026-09-30, public 2026-10-01 23:00) is cut by either route
    obs = obs[pd.DatetimeIndex(pd.to_datetime(obs["value_date"])).tz_localize(None)
              >= holdout_guard.HOLDOUT_END.tz_localize(None)].reset_index(drop=True)
    dtb3 = pd.DataFrame({"available_utc": fred_available_utc("DTB3", obs["value_date"]),
                         "rate_pct": obs["value"].to_numpy(float),
                         "value_date": pd.DatetimeIndex(pd.to_datetime(obs["value_date"])).tz_localize("UTC")})
    slip = L.live_slip(legs, brokers=HR.PARITY_BROKERS, days=days, min_fills=settings.research.min_fills_for_slippage,
                       prior_usd=settings.costs.slippage_prior_usd, dtb3=dtb3,
                       legs_excluded={**excluded, "stop_no_bar": stop_no_bar}, legs_cut_holdout=cut)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(slip.model_dump_json(indent=1) + "\n")
    print(f"wrote {out} sha256 {HR._sha256(out)}: {len(days)} days x {list(slip.charges)}; "
          f"{len(slip.dtb3)} DTB3 points; legs cut (holdout) {slip.legs_cut_holdout}, excluded {slip.legs_excluded}",
          flush=True)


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
    c = sub.add_parser("live-costs", help="the --live-costs document; K booked first (reads label_exit_utc)")
    c.add_argument("--k-booked", required=True, help="the same registry row refs the fit will name")
    c.add_argument("--expected-sha", required=True, help="the rows_native.parquet sha256 the fit pins")
    c.add_argument("--registry", default=str(ROOT / load_settings().research.registry))
    c.add_argument("--rows-dir", required=True, help="the pinned rows build the fit reads (e.g. ~/tmp/hr-rows-1130)")
    c.add_argument("--parity", default=None)
    c.add_argument("--volmatch", required=True)
    c.add_argument("--tiers", required=True)
    c.add_argument("--bars", default=None, help="the Dukascopy 1m raw dir, needed only when the rows lack quotes")
    c.add_argument("--instrument", default="XAUUSD")
    c.add_argument("--broker", default=HR.PARITY_BROKERS[0], help="must equal the fit's --broker")
    c.add_argument("--arms", default=None)
    c.add_argument("--live-rows", required=True, help="the `live-rows` parquet")
    c.add_argument("--out", required=True, help="the document (JSON); its sha256 is printed")
    lr = sub.add_parser("live-rows", help="Mac: live candidates' decision-time rows (no outcome read)")
    lr.add_argument("--bars", required=True, help="the raw dir holding broker_m1/<account>/ and calendar/")
    lr.add_argument("--calendar", default=None)
    lr.add_argument("--slip", required=True, help="the brain's `live-slip-export` JSON")
    lr.add_argument("--arms", default=None)
    lr.add_argument("--out", required=True, help="parquet; counts and input shas beside it (.json)")
    x = sub.add_parser("live-slip-export", help="BRAIN, read-only: r2 slippage cells per broker x day + DTB3")
    x.add_argument("--state-dir", default="state")
    x.add_argument("--fredgraph-csv", default=None, help="a fredgraph.csv of DTB3 fetched elsewhere (no FRED access)")
    x.add_argument("--out", required=True)
    r = sub.add_parser("register")
    r.add_argument("--fit-dir", default=str(DEFAULT_OUT))
    r.add_argument("--state-dir", required=True)
    r.add_argument("--oracle", required=True, help="the code-oracle record: rows_sha256, rows_feature_version, "
                   "feature_version (the engine's) and timeframes[tf].pass")
    r.add_argument("--brokers", default=",".join(HR.PARITY_BROKERS))
    r.add_argument("--activation", default=None)
    a = ap.parse_args(argv)
    {"fit": fit, "register": register, "live-costs": live_costs, "live-rows": live_rows,
     "live-slip-export": live_slip_export}[a.cmd](a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
