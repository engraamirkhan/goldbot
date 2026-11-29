"""Self-retrain label coverage census (coverage 2026-11-29): where the r2 labels go between "labelled" and "trained on".

Runs the weekly job's admission (`self_retrain.load_rows`, with the job's own inputs: the nominal-snapshot audit, the
capped book days, the evidence hold-outs are NOT applied, so `labels` can read a little higher than the run's) for
every broker at the cutoff of `--slot`, on a COPY of aux.db taken through the SQLite backup API from a `mode=ro`
connection (the live file is never opened for writing). Prints, per broker, the funnel and every bucket a label can
fall in, broken down by account, arm role (strategy / control), timeframe and decision week. Counts only: no label
value, R or outcome is read or printed. Writes nothing outside `--work` (default: a private temp directory, deleted after).

  sudo -u goldbot /opt/goldbot/.venv/bin/python /opt/goldbot/scripts/research/self_retrain_coverage.py \
      --state-dir /opt/goldbot/state --slot 2026-11-29T15:00Z [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd


def copy_ro(src: Path, dst_dir: Path) -> Path:
    """aux.db copied through the backup API from a read-only connection (consistent, never a write to `src`)."""
    dst = dst_dir / "aux.db"
    with sqlite3.connect(f"file:{quote(str(src))}?mode=ro", uri=True, timeout=30) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    return dst


def buckets(db: Any, obs: pd.DataFrame, rows: pd.DataFrame, *, cutoff: pd.Timestamp, capped: set[tuple[str, str]],
            nominal_ok: set[str], broker: str, spec: Any = None) -> pd.Series:
    """Each label's bucket, in the funnel order of `load_rows` (one bucket per label). `spec` (default sr-v2) as the
    job's: its point-in-time floor is skipped for its `nominal_early_brokers`, as `load_rows` does."""
    from goldbot.research import self_retrain as sr
    spec = sr.SR_V2 if spec is None else spec
    nominal_from = spec.nominal_from
    dec = pd.to_datetime(obs["decision_utc"], utc=True)
    day = dec.dt.strftime("%Y-%m-%d")
    out = pd.Series("with_features", index=obs.index, dtype=object)
    used = set(rows["candidate_id"].astype(str))
    with db.connection() as conn:
        snap = dict(conn.execute("SELECT candidate_id, status || ':' || COALESCE(pit, '-') "
                                 "FROM exploration_feature_snapshots").fetchall())
    cid = obs["candidate_id"].astype(str)
    st = cid.map(snap).fillna("none")
    is_cap = pd.Series([(str(a), d) in capped for a, d in zip(obs["account_id"], day, strict=True)], index=obs.index,
                       dtype=bool)
    is_open = pd.Series(np.asarray(sr.horizon_end(obs) > cutoff, dtype=bool), index=obs.index, dtype=bool)
    out[~cid.isin(used)] = "nominal_not_audited_clean"
    out[~cid.isin(used) & st.str.startswith("ok:written")] = "written_excluded_other"
    out[~cid.isin(used) & st.str.startswith("ok:nominal") & ~cid.isin(nominal_ok)] = "nominal_not_audited_clean"
    out[~cid.isin(used) & (st == "none")] = "no_snapshot"
    out[~cid.isin(used) & st.str.startswith(("insufficient_bars", "error"))] = "snapshot_failed"
    early = pd.Series(np.asarray(dec < nominal_from, dtype=bool) & (broker not in spec.nominal_early_brokers),
                      index=obs.index, dtype=bool)
    out[~cid.isin(used) & early & ~st.str.startswith("ok:written")] = "pre_nominal_from"
    out[is_open] = "open_horizon"
    out[is_cap] = "capped_day"
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--slot", default=None, help="the run slot (default: now); the cutoff is the Friday 21:00 before")
    ap.add_argument("--work", default=None)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.db.connection import Database
    from goldbot.ops.accounts import load_accounts
    from goldbot.ops.jobs import gold_symbols
    from goldbot.research import self_retrain as sr
    from goldbot.research.exploration_data import GOLD, REPLAY_V2, model_cutoff, read_obs
    from goldbot.research.snapshot_audit import audit

    settings = load_settings()
    store = Store(a.data_root or settings.data_root)
    slot = pd.Timestamp(a.slot or pd.Timestamp.now(tz="UTC")).tz_convert("UTC")
    cutoff, _ = model_cutoff(slot)
    accounts = list(load_accounts(logins=False).values())
    work = Path(a.work) if a.work else Path(tempfile.mkdtemp(prefix="sr_coverage_"))
    work.mkdir(parents=True, exist_ok=True)
    try:
        copy_ro(Path(a.state_dir) / "aux.db", work)
        db = Database.open(work, "aux", migrate=False)
        with db.connection() as conn:
            brokers = sorted(str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs "
                                                              "WHERE broker IS NOT NULL"))
            accs = {str(x) for (x,) in conn.execute("SELECT DISTINCT account_id FROM exploration_obs")}
        audited = audit(db, store, since=sr.NOMINAL_FROM, symbol_of=gold_symbols(accounts))
        nominal_ok = set(audited["clean"])
        capped = sr.capped_days(store, accs, start=sr.CAP_FROM, end=slot)
        report: dict[str, Any] = {"slot": slot.isoformat(), "cutoff": cutoff.isoformat(), "audit": audited["counts"],
                                  "brokers": {}}
        for broker in brokers:
            rows, counts = sr.load_rows(db, broker=broker, cutoff=cutoff, holdout=settings.research.holdout_window(),
                                        nominal_ok=nominal_ok, capped=capped,
                                        rank3_beyond_24h=set(audited.get("rank3_beyond_24h", set())))
            obs = read_obs(db, broker=broker, as_of=cutoff, evidence="posterior", instrument=GOLD,
                           replay_version=REPLAY_V2)
            obs = obs[obs["label_sim_r"].notna()].reset_index(drop=True)
            b = buckets(db, obs, rows, cutoff=cutoff, capped=capped, nominal_ok=nominal_ok, broker=broker,
                        spec=sr.SR_V2)
            dec = pd.to_datetime(obs["decision_utc"], utc=True)
            tab = pd.DataFrame({"bucket": b, "account": obs["account_id"].astype(str), "tf": obs["tf"].astype(str),
                                "role": np.where(obs["is_control"].astype(bool), "control", "strategy"),
                                "week": dec.dt.tz_convert(None).dt.to_period("W-SUN").astype(str),
                                "arm": obs["arm_id"].astype(str)})
            by = {k: tab.groupby([k, "bucket"]).size().unstack(fill_value=0) for k in ("account", "role", "tf", "week")}
            arms = tab[tab["role"] == "strategy"].groupby(["arm", "bucket"]).size().unstack(fill_value=0)
            report["brokers"][broker] = {"counts": {k: v for k, v in counts.items() if k != "by_tf"},
                                         "buckets": tab["bucket"].value_counts().to_dict(),
                                         **{f"by_{k}": v.to_dict(orient="index") for k, v in by.items()},
                                         "by_strategy_arm": arms.to_dict(orient="index")}
            print(f"\n== {broker}: cutoff {cutoff:%Y-%m-%d %H:%M} UTC")
            print(json.dumps(report["brokers"][broker]["counts"]))
            for k, v in by.items():
                print(f"-- by {k}\n{v.to_string()}")
            print(f"-- strategy arms\n{arms.to_string()}")
        # from the per-label buckets, so the census also reads right against a release from before the funnel split
        bk = [v["buckets"] for v in report["brokers"].values()]
        tot_l = sum(sum(int(n) for n in b.values()) for b in bk)
        tot_u = sum(int(b.get("with_features", 0)) for b in bk)
        tot_a = tot_l - sum(int(b.get(k, 0)) for b in bk for k in ("capped_day", "open_horizon", "pre_nominal_from"))
        print(f"\nTOTAL: {tot_u} of {tot_l} labels ({100 * tot_u / max(tot_l, 1):.1f} %); "
              f"{tot_u} of {tot_a} admissible ({100 * tot_u / max(tot_a, 1):.1f} %)")
        if a.json:
            Path(a.json).write_text(json.dumps(report, indent=1, default=int))
    finally:
        if not a.work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
