"""The G3 read of 2027-01-15: kill or continue (docs/research/prereg-2026-11-26-g3-read.md, the signed text decides).

Two modes, both on a COPY of aux.db taken through the SQLite backup API from a `mode=ro` connection (the live file is
never opened for writing; the copy lives in a private temp directory, deleted after):

* `--counts` (the 2026-12-13 dry run, the 2027-01-10 eligibility snapshot, pre-flights): per-arm row counts against the
  card's floors, route A (>= 30 paired days, >= 100 arm candidates) and route B (the signed sr-v2 floors
  n_oos >= 200, n_kept >= 100, n_days >= 10, n_control >= 50), and `--project` linear projections to later cutoffs.
  G3-0: "counts and eligibility only; no outcome field is computed or printed". Every value it prints is an integer,
  a flag, a date or an id: no float, no R, no p, no edge (`assert_counts_only` refuses anything else).
* `--verdict` (2027-01-15 12:00 UTC, once): refused before that instant. Exactly one of CONTINUE-A, CONTINUE-B,
  MAINTENANCE ("if both routes pass, the verdict is CONTINUE-B"). G3-D: "evidence that cannot be produced (missed
  runs, a broken chain, a snapshot outage, a script failure) gives MAINTENANCE, never postponed".

Route A (G3-A, ruling D20): per eligible arm (the set closed on 2026-12-06, `--route-a` YAML: arm_id, broker, card,
merge_sha, merged_utc, twin_id), each candidate's r2 net R clipped at +-10 R and kept in; arm and twin averaged per
session day; d_t = arm_t - twin_t on days both exist; statistic mean(d_t); a stationary bootstrap (mean block 5,
B = 10,000) of the ordered paired-day series, one numpy default_rng(20270115) stream, arms in arm_id order;
p = (1 + #{boot mean <= 0}) / (1 + B); Holm across the eligible arms at alpha 0.025 one-sided; and the arm's own mean
net R per candidate > 0. `insufficient` is decided from the 01-10 counts snapshot (`--snapshot`) before any outcome
is computed, and books 0 K (not in the Holm family). An arm retired after the close stays in the family as a fail.

Route B (G3-B): after the 2027-01-10 run (data cutoff 2027-01-08 21:00 UTC), at least one sr-v2 `self_retrain_models`
row of that run is `active`, every broker's run of that cutoff is `ok` with its K rows written, and "the evaluator
re-derives the passing run by re-running the frozen module at the same cutoff; the decision must reproduce": the
weekly job's own inputs (goldbot/ops/jobs.py `self_retrain`) rebuilt on the copy, `self_retrain.compute_broker` per
broker and one `decide`; a stored ACTIVE row counts only when the re-derived decision is ACTIVE too.

Integrity (G3-C): only demo rows are read (exploration_obs / exploration_replay carry no synthetic, dense, augmented
or phase-offset row). Any row decided before 2026-10-01 (the sealed holdout 2025-10-01..2026-09-30, the confirm window
and test_old all lie before it) or a label still open into the holdout is refused (`holdout_guard`). Quarantined,
void and capped-day rows are excluded as in sr-v2; no day is dropped by hand.

  python scripts/research/g3_read.py --counts --state-dir /opt/goldbot/state --cutoff 2026-12-04T21:00Z \
      [--route-a FILE] [--project 2026-12-25T21:00Z 2027-01-01T21:00Z 2027-01-08T21:00Z] [--json OUT]
  python scripts/research/g3_read.py --verdict --state-dir /opt/goldbot/state --route-a FILE --snapshot COUNTS.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
import yaml
from pydantic import field_validator

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data import holdout_guard as G
from goldbot.db.connection import Database
from goldbot.research import self_retrain as sr
from goldbot.research.exploration_data import GOLD, REPLAY_V2, read_obs

CARD = "docs/research/prereg-2026-11-26-g3-read.md"
READ_AT = pd.Timestamp("2027-01-15 12:00", tz="UTC")           # G3-0: the read, once
READ_CUTOFF = pd.Timestamp("2027-01-08 21:00", tz="UTC")       # G3-0: only labels resolved by then count
SET_CLOSED = dt.date(2026, 12, 6)                              # G3-A: the eligible set is closed on 2026-12-06
CLOSE_END = pd.Timestamp("2026-12-07 00:00", tz="UTC")         # "merged on or before 2026-12-06"
DEMO_FROM = G.HOLDOUT_END                                      # no judged row before the holdout's end
VERDICTS = ("CONTINUE-A", "CONTINUE-B", "MAINTENANCE")
# route A (G3-A), fixed at signing
CLIP_R = 10.0
MIN_PAIRED_DAYS = 30
MIN_ARM_CANDIDATES = 100
ALPHA_A = 0.025
MEAN_BLOCK = 5.0
BOOT_A = 10_000
SEED_A = 20270115
# route B (G3-B): the signed sr-v2 card and its SPEC_VERSION code decide
SPEC_B = "sr-v2"
FLOORS_B: dict[str, int] = {"n_oos": sr.MIN_OOS, "n_kept": sr.MIN_KEPT, "n_days": sr.MIN_OOS_DAYS,
                            "n_control": sr.MIN_CONTROL}
FLOORS_A: dict[str, int] = {"n_arm_candidates": MIN_ARM_CANDIDATES, "n_paired_days": MIN_PAIRED_DAYS}
RATE_DAYS = 10                  # projections: the last 10 days' rate before the counts cutoff
# what counts mode may never print (G3-0): any outcome of a row, its statistic, or its model score
OUTCOME_KEYS = frozenset({"r", "d", "p", "sim_r", "label_sim_r", "label_mid_r", "label_r1", "mean_all", "mean_kept",
                          "mean_control", "mean_arm", "mean_d", "edge_vs_nomodel", "edge_vs_control", "edge_gross",
                          "edge_r1", "p_nomodel", "p_control", "p_holm", "p_raw", "auc", "boot_no_kept",
                          "dup_bar_share", "forward", "confirm"})
POWER_NOTE = ("A1/A22 (amendment): a route-A pass at 100 candidates has about 6 % power for a true +0.05 R excess; "
              "route B's forward check on 30 rows is a harm check (a true +0.05 R edge fails it 39-41 % of the time, "
              "a true -0.10 R edge passes it 29-32 %), not a confirmation")


# ---------------------------------------------------------------------------------------------- the eligible set
class TwinnedArm(FrozenRecord):
    """One route-A eligible arm as closed on 2026-12-06 (G3-A): its card, merge, and side- and hour-matched replay
    twin. Rows are read on `broker` only (evidence is never pooled across brokers, ADR 0043) and from `merged_utc`
    on (candidates decided before the card merged are not forward rows of the card)."""
    arm_id: str
    broker: str
    card: str
    merge_sha: str
    merged_utc: UtcTimestamp
    twin_id: str
    retired_after_close: bool = False    # "an arm retired after that stays in the Holm family and reads as fail"

    @field_validator("merged_utc")
    @classmethod
    def _merged_by_close(cls, v: pd.Timestamp) -> pd.Timestamp:
        if v >= CLOSE_END:
            raise ValueError(f"card merged {v}: after the {SET_CLOSED} close, not eligible (G3-A)")
        return v


class RouteASet(FrozenRecord):
    """The closed eligible set (`--route-a` YAML: closed_on, arms). Empty is a valid set (route A then cannot pass)."""
    closed_on: dt.date
    arms: tuple[TwinnedArm, ...] = ()


def load_route_a(path: Path | None) -> RouteASet | None:
    if path is None:
        return None
    return RouteASet.model_validate(yaml.safe_load(Path(path).read_text()) or {})


# ---------------------------------------------------------------------------------------------- integrity
def copy_ro(src: Path, dst_dir: Path) -> Path:
    """aux.db copied through the backup API from a read-only connection (consistent, never a write to `src`)."""
    dst = dst_dir / "aux.db"
    with sqlite3.connect(f"file:{quote(str(src))}?mode=ro", uri=True, timeout=30) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    return dst


def refuse_sealed(db: Database, broker: str) -> None:
    """G3-C: the read never reads the holdout, the confirm window or test_old. A demo row decided before 2026-10-01
    (all of them lie before it) is refused outright, never filtered (HoldoutSealed)."""
    with db.connection() as conn:
        n = int(conn.execute("SELECT COUNT(*) FROM exploration_obs WHERE broker = ? AND decision_ns < ?",
                             (broker, int(DEMO_FROM.value))).fetchone()[0])
    if n:
        raise G.HoldoutSealed(f"g3 read: {n} {broker} row(s) decided before {DEMO_FROM.date()} (holdout, confirm "
                              "window or test_old): refused")


def assert_counts_only(tree: Any, path: str = "") -> None:
    """Counts mode prints integers, flags, dates and ids only: a float or an outcome key anywhere raises."""
    if isinstance(tree, Mapping):
        for k, v in tree.items():
            if str(k) in OUTCOME_KEYS:
                raise ValueError(f"g3 counts: outcome key {path}/{k} refused")
            assert_counts_only(v, f"{path}/{k}")
    elif isinstance(tree, (list, tuple)):
        for i, v in enumerate(tree):
            assert_counts_only(v, f"{path}[{i}]")
    elif isinstance(tree, (float, np.floating)):
        raise ValueError(f"g3 counts: a float at {path} refused (no outcome in counts mode)")


# ---------------------------------------------------------------------------------------------- the job's inputs
def job_inputs(ctx: Any, db: Database, slot: pd.Timestamp) -> dict[str, Any]:
    """The weekly job's own inputs for `compute_broker` (goldbot/ops/jobs.py `self_retrain`, same calls in the same
    order, on the copy): evidence hold-outs, named controls, arm rules, capped book days, the nominal-snapshot audit
    (its failure admits no nominal snapshot, as in the job), and the brokers (recorded ones and configured ones)."""
    from goldbot.ops import jobs
    from goldbot.research.snapshot_audit import audit
    with db.connection() as conn:
        seen = {str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs WHERE broker IS NOT NULL")}
        accounts = {str(a) for (a,) in conn.execute("SELECT DISTINCT account_id FROM exploration_obs")}
    _, held = jobs.evidence_exclusions(ctx, db, slot)
    controls, rules = jobs.named_controls(), sr.arm_rules()
    capped = sr.capped_days(ctx.store, accounts, start=sr.CAP_FROM, end=slot)
    try:
        audited = audit(db, ctx.store, since=sr.NOMINAL_FROM, symbol_of=jobs.gold_symbols(ctx.accounts))
        nominal_ok, rank3, audit_state = set(audited["clean"]), set(audited.get("rank3_beyond_24h", set())), "ok"
    except Exception as exc:  # noqa: BLE001 - as the job: written-pit rows only, reported
        nominal_ok, rank3, audit_state = set(), set(), f"error:{type(exc).__name__}"
    holdout = ctx.settings.research.holdout_window()
    if holdout != (G.HOLDOUT_START, G.HOLDOUT_END):
        raise G.HoldoutSealed(f"g3 read: settings holdout {holdout} is not the sealed "
                              f"{G.HOLDOUT_START.date()}..{G.HOLDOUT_END.date()}: refused")
    return {"brokers": sorted(seen | {str(a.broker) for a in ctx.accounts}), "held": held, "controls": controls,
            "rules": rules, "capped": capped, "nominal_ok": nominal_ok, "rank3": rank3, "holdout": holdout,
            "audit": audit_state}


def _read_kwargs(inp: Mapping[str, Any]) -> dict[str, Any]:
    return {"holdout": inp["holdout"], "held_out": inp["held"], "nominal_ok": inp["nominal_ok"],
            "capped": inp["capped"], "rank3_beyond_24h": inp["rank3"]}


# ---------------------------------------------------------------------------------------------- route A rows
def route_a_rows(db: Database, arm: TwinnedArm, *, cutoff: pd.Timestamp, held: Collection[str],
                 capped: Collection[tuple[str, str]]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(arm rows, twin rows): the broker's gold candidates with an r2 label resolved and a full horizon by `cutoff`,
    not quarantined, void or held out (`read_obs` posterior), not on a capped book day, decided from the card's
    merge. Columns: session_day, decision_utc, r (clipped at +-CLIP_R)."""
    refuse_sealed(db, arm.broker)
    obs = read_obs(db, broker=arm.broker, as_of=cutoff, evidence="posterior", held_out=held, instrument=GOLD,
                   replay_version=REPLAY_V2)
    obs = obs[obs["label_sim_r"].notna() & obs["arm_id"].astype(str).isin({arm.arm_id, arm.twin_id})]
    obs = obs.reset_index(drop=True)
    G.refuse_labels(obs, what="g3 route A")
    if len(obs):
        day = pd.to_datetime(obs["decision_utc"], utc=True).dt.strftime("%Y-%m-%d")
        cap = {(str(a), str(d)) for a, d in capped}
        hit = np.array([(str(a), d) in cap for a, d in zip(obs["account_id"], day, strict=True)], dtype=bool)
        dec = pd.to_datetime(obs["decision_utc"], utc=True)
        keep = ~hit & ~np.asarray(sr.horizon_end(obs) > cutoff, dtype=bool) & (dec >= arm.merged_utc).to_numpy()
        obs = obs[keep].reset_index(drop=True)
    out = pd.DataFrame({"arm_id": obs["arm_id"].astype(str), "session_day": obs["session_day"].astype(str),
                        "decision_utc": obs["decision_utc"],
                        "r": np.clip(obs["label_sim_r"].to_numpy(dtype=float), -CLIP_R, CLIP_R)})
    return (out[out["arm_id"] == arm.arm_id].reset_index(drop=True),
            out[out["arm_id"] == arm.twin_id].reset_index(drop=True))


def route_a_counts(arm_rows: pd.DataFrame, twin_rows: pd.DataFrame) -> dict[str, int]:
    """Label-blind: candidates and the days on which both arm and twin have one."""
    both = set(arm_rows["session_day"]) & set(twin_rows["session_day"])
    return {"n_arm_candidates": int(len(arm_rows)), "n_twin_candidates": int(len(twin_rows)),
            "n_paired_days": len(both)}


def insufficient_a(counts: Mapping[str, Any] | None) -> str | None:
    """Why an arm is `insufficient` (G3-A pass item 1), from the 01-10 snapshot's counts; None when it is not."""
    if counts is None:
        return "not in the 01-10 counts snapshot"
    for k, floor in FLOORS_A.items():
        if int(counts.get(k) or 0) < floor:
            return f"{k} {int(counts.get(k) or 0)} < {floor}"
    return None


def paired_days(arm_rows: pd.DataFrame, twin_rows: pd.DataFrame) -> np.ndarray:
    """d_t = arm day mean - twin day mean on the days both exist, in session-day order."""
    a = arm_rows.groupby("session_day")["r"].mean()
    t = twin_rows.groupby("session_day")["r"].mean()
    both = sorted(set(a.index) & set(t.index))
    return (a.loc[both].to_numpy(dtype=float) - t.loc[both].to_numpy(dtype=float)) if both else np.zeros(0)


def stationary_means(d: np.ndarray, rng: np.random.Generator, *, boot: int = BOOT_A,
                     mean_block: float = MEAN_BLOCK) -> np.ndarray:
    """`boot` means of stationary-bootstrap resamples of the ordered series `d` (pairs kept together): each draw walks
    forward one day at a time and with probability 1 / mean_block restarts at a uniform day, wrapping at the end
    (research/autodisc/stats.py `stationary_bootstrap_indices`, drawing from the shared stream `rng`)."""
    n = len(d)
    restart = rng.random((boot, n)) < 1.0 / mean_block
    restart[:, 0] = True
    jump = rng.integers(0, n, (boot, n))
    pos = np.arange(n)
    last = np.maximum.accumulate(np.where(restart, pos, 0), axis=1)
    idx = (np.take_along_axis(jump, last, axis=1) + (pos - last)) % n
    return np.asarray(d[idx].mean(axis=1), dtype=float)


def route_a(units: Mapping[str, tuple[pd.DataFrame, pd.DataFrame]], *, snapshot: Mapping[str, Any],
            retired: Collection[str] = frozenset(), boot: int = BOOT_A) -> dict[str, Any]:
    """G3-A over the closed set: `units` arm_id -> (arm rows, twin rows); `snapshot` arm_id -> its 01-10 counts.
    Insufficient arms are decided first, from the snapshot, and read no outcome; the others in arm_id order on one
    default_rng(SEED_A) stream; Holm across them (a retired-after-close arm stays in at p = 1, a fail)."""
    rng = np.random.default_rng(SEED_A)
    arms: dict[str, dict[str, Any]] = {}
    family: dict[str, float] = {}
    for arm_id in sorted(units):
        why = insufficient_a(snapshot.get(arm_id))
        if why is not None:
            arms[arm_id] = {"status": "insufficient", "reason": why, "k": 0}
            continue
        if arm_id in retired:
            arms[arm_id] = {"status": "fail", "reason": "retired after the 2026-12-06 close", "k": 1}
            family[arm_id] = 1.0
            continue
        a, t = units[arm_id]
        d = paired_days(a, t)
        means = stationary_means(d, rng, boot=boot) if len(d) else np.zeros(0)
        p = float((1 + int((means <= 0).sum())) / (1 + boot)) if len(d) else 1.0
        arms[arm_id] = {"n_arm_candidates": int(len(a)), "n_paired_days": int(len(d)), "mean_d": float(d.mean())
                        if len(d) else None, "mean_arm": float(a["r"].mean()) if len(a) else None, "p_raw": p, "k": 1}
        family[arm_id] = p
    adj = sr.holm(family)
    for arm_id, p_adj in adj.items():
        v = arms[arm_id]
        v["p_holm"] = p_adj
        if v.get("status") == "fail":
            continue
        fails = []
        if p_adj > ALPHA_A:
            fails.append(f"Holm p {p_adj:.4f} > {ALPHA_A}")
        if v["mean_arm"] is None or v["mean_arm"] <= 0:
            fails.append(f"arm mean net R {v['mean_arm']} <= 0")
        v["status"], v["reason"] = ("pass", "") if not fails else ("fail", "; ".join(fails))
    return {"arms": arms, "k": len(family), "passed": sorted(a for a, v in arms.items() if v["status"] == "pass")}


# ---------------------------------------------------------------------------------------------- route B
def _count_spec() -> sr.Spec:
    """sr-v2 with only its counts computed (quant Q2's `count_metrics`): the same rows, folds and floors."""
    return sr.SR_V2.model_copy(update={"oos_judged_only": True})


def route_b_counts(db: Database, inp: Mapping[str, Any], *, cutoff: pd.Timestamp,
                   project: Sequence[pd.Timestamp] = (), ends: Mapping[str, pd.Timestamp] | None = None
                   ) -> dict[str, Any]:
    """Per broker: the funnel counts, and per strategy arm its sr-v2 OOS counts against the signed floors, with
    linear projections to `project` cutoffs from the last RATE_DAYS days' rows (capped at the arm's end_utc).
    No outcome is computed: the walk-forward fits (they decide n_kept) but no mean, edge or p is taken."""
    out: dict[str, Any] = {}
    for broker in inp["brokers"]:
        refuse_sealed(db, broker)
        rows, counts = sr.load_rows(db, broker=broker, cutoff=cutoff, spec=_count_spec(), **_read_kwargs(inp))
        arms = sr.read_arms(rows, named_controls=inp["controls"], rules=inp["rules"], cutoff=cutoff,
                            spec=_count_spec()) if len(rows) else {}
        strat = rows[~rows["is_control"].astype(bool)].copy() if len(rows) else rows
        if len(strat):
            strat["arm_id"] = strat["arm_id"].astype(str).map(lambda a: sr.HISTORY_OF.get(a, a))
        since = cutoff - pd.Timedelta(days=RATE_DAYS)
        per_arm: dict[str, Any] = {}
        for arm, v in sorted(arms.items()):
            m = {k: int(v["metrics"].get(k) or 0) for k in (*FLOORS_B, "n_rows")}
            why = sr.eligible(m)
            row: dict[str, Any] = {**m, "prenamed": arm in sr.PRENAMED, "meets_floors": why is None,
                                   "short_of": why}
            if project:
                mine = strat[(strat["arm_id"] == arm) & (pd.to_datetime(strat["decision_utc"], utc=True) > since)]
                ctrl = sr.control_rows(rows, arm, named=inp["controls"], since=since, rules=inp["rules"])
                rate = {"rows": len(mine), "days": int(mine["session_day"].nunique()) if len(mine) else 0,
                        "control": len(ctrl)}
                row["rate_last_10d"] = rate
                row["projected"] = {f"{t:%Y-%m-%d}": project_counts(m, rate, cutoff=cutoff, target=t,
                                                                    end=(ends or {}).get(arm)) for t in project}
            per_arm[arm] = row
        out[broker] = {"funnel": {k: int(v) for k, v in counts.items() if k != "by_tf"}, "arms": per_arm}
    return out


def project_counts(now: Mapping[str, int], rate: Mapping[str, int], *, cutoff: pd.Timestamp, target: pd.Timestamp,
                   end: pd.Timestamp | None) -> dict[str, Any]:
    """Linear: each count plus its last-RATE_DAYS rate times the calendar days to `target` (no rows after the arm's
    `end`). n_kept keeps today's kept share (2/3 by construction, `DROP_SHARE`, when nothing is out of sample yet).
    Integers (floored) and the floors' verdict; an estimate, never a read."""
    stop = min(target, end) if end is not None else target
    span = max((stop - cutoff) / pd.Timedelta(days=1), 0.0)
    f = span / RATE_DAYS
    n_oos = now["n_oos"] + int(rate["rows"] * f)
    share = now["n_kept"] / now["n_oos"] if now["n_oos"] else 1.0 - sr.DROP_SHARE
    got = {"n_oos": n_oos, "n_kept": int(n_oos * share), "n_days": now["n_days"] + int(rate["days"] * f),
           "n_control": now["n_control"] + int(rate["control"] * f)}
    return {**got, "meets_floors": sr.eligible(got) is None}


def arm_ends(paths: Sequence[Path] | None = None) -> dict[str, pd.Timestamp]:
    """Each spec row's params.end_utc (the arm records no candidate after it)."""
    from goldbot.research import arms as arm_spec
    if paths is None:
        paths = [arm_spec.REPO_ROOT / "config" / "spec_arms.yaml", arm_spec.REPO_ROOT / "config" / "exploration_arms.yaml"]
    out: dict[str, pd.Timestamp] = {}
    for p in paths:
        if not Path(p).exists():
            continue
        for r in (yaml.safe_load(Path(p).read_text()) or {}).get("arms", []):
            end = ((r.get("params") or {}).get("end_utc") if isinstance(r, dict) else None)
            if end and "id" in r:
                out[str(r["id"])] = pd.Timestamp(str(end)).tz_convert("UTC") if pd.Timestamp(str(end)).tzinfo \
                    else pd.Timestamp(str(end), tz="UTC")
    return out


def route_b(db: Database, ctx: Any, *, cutoff: pd.Timestamp = READ_CUTOFF) -> dict[str, Any]:
    """G3-B: the sr-v2 run of `cutoff` per broker; a pass needs every broker's run `ok` with K rows written, at least
    one ACTIVE row of that run now, and the re-derived decision (the frozen module re-run on the job's inputs at the
    run's slot) ACTIVE for it. sr-v3 rows are reported, never counted (see the hand-back: its qualification is not
    machine-checkable)."""
    if sr.SPEC_VERSION != SPEC_B:
        raise RuntimeError(f"self_retrain SPEC_VERSION {sr.SPEC_VERSION} is not the signed {SPEC_B}: refused")
    with db.connection() as conn:
        runs = conn.execute("SELECT run_id, broker, status, slot_ns, detail FROM self_retrain_runs WHERE "
                            "spec_version = ? AND cutoff_ns = ?", (SPEC_B, int(cutoff.value))).fetchall()
        seen = {str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs WHERE broker IS NOT NULL "
                                                 "AND decision_ns <= ?", (int(cutoff.value),))}
        other = int(conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE status = 'active' AND spec_version "
                                 "!= ?", (SPEC_B,)).fetchone()[0])
    res: dict[str, Any] = {"cutoff": cutoff.isoformat(), "runs": {}, "active": [], "reproduced": [],
                           "active_other_spec": other, "passed": False}
    if not runs:
        return res | {"reason": f"no {SPEC_B} run with cutoff {cutoff.isoformat()} (missed run: MAINTENANCE)"}
    fails = []
    for run_id, broker, status, _slot, detail in runs:
        k_ok = bool((json.loads(detail or "{}") or {}).get("k_ok", False))
        res["runs"][str(broker)] = {"run_id": run_id, "status": status, "k_ok": k_ok}
        if status != "ok":
            fails.append(f"{broker} run {status} (a failed broker read: fail closed)")
        elif not k_ok:
            fails.append(f"{broker} K rows not written")
    fails += [f"{b}: no run at the cutoff" for b in sorted(seen - set(res["runs"]))]
    ids = [str(r[0]) for r in runs]
    with db.connection() as conn:
        active = conn.execute(f"SELECT broker, arm_id, model_version FROM self_retrain_models WHERE spec_version = ? "
                              f"AND status = 'active' AND run_id IN ({', '.join('?' * len(ids))}) ORDER BY broker, "
                              "arm_id", (SPEC_B, *ids)).fetchall()
    res["active"] = [{"broker": str(b), "arm": str(a), "model_version": str(v)} for b, a, v in active]
    if fails:
        return res | {"reason": "; ".join(fails)}
    if not active:
        return res | {"reason": "no ACTIVE model after the run"}
    slots = {int(r[3]) for r in runs}
    if len(slots) != 1:
        return res | {"reason": f"the brokers' runs have {len(slots)} slots: not one run"}
    slot = pd.Timestamp(slots.pop(), unit="ns", tz="UTC")
    inp = job_inputs(ctx, db, slot)
    reads = []
    for broker in inp["brokers"]:
        refuse_sealed(db, broker)
        reads.append(sr.compute_broker(db, broker=broker, cutoff=cutoff, named_controls=inp["controls"],
                                       rules=inp["rules"], **_read_kwargs(inp)))
    decisions = sr.decide(reads, serve=bool(ctx.settings.research.self_retrain.serve))
    res["reproduced"] = [a for a in res["active"] if (decisions.get((a["broker"], a["arm"])) or {}).get("status")
                         == "active"]
    res["nominal_audit"] = inp["audit"]
    res["passed"] = bool(res["reproduced"])
    return res | {"reason": "" if res["passed"] else "stored ACTIVE decision(s) did not reproduce"}


# ---------------------------------------------------------------------------------------------- the read
def verdict(a_passed: bool, b_passed: bool) -> str:
    """G3-0: exactly one; both routes passing reads CONTINUE-B."""
    return "CONTINUE-B" if b_passed else ("CONTINUE-A" if a_passed else "MAINTENANCE")


def module_sha() -> str:
    return hashlib.sha256(Path(sr.__file__).read_bytes()).hexdigest()


def _ctx(state_dir: Path, data_root: str | None) -> Any:
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.ops.accounts import enabled_accounts
    settings = load_settings()
    return SimpleNamespace(settings=settings, store=Store(data_root or settings.data_root), state_dir=state_dir,
                           accounts=enabled_accounts(logins=False))


def counts(db: Database, ctx: Any, *, cutoff: pd.Timestamp, route_a_set: RouteASet | None,
           project: Sequence[pd.Timestamp] = ()) -> dict[str, Any]:
    """Counts mode (G3-0 dry run and the 01-10 snapshot): integers, flags, dates and ids only."""
    if cutoff > READ_CUTOFF:
        raise ValueError(f"counts cutoff {cutoff} is after the read's data cutoff {READ_CUTOFF}")
    inp = job_inputs(ctx, db, cutoff)
    out: dict[str, Any] = {"card": CARD, "cutoff": cutoff.isoformat(), "module_sha256": module_sha(),
                           "floors_route_a": FLOORS_A, "floors_route_b": FLOORS_B, "nominal_audit": inp["audit"],
                           "route_a": {}, "route_b": route_b_counts(db, inp, cutoff=cutoff, project=project,
                                                                    ends=arm_ends())}
    for arm in (route_a_set.arms if route_a_set else ()):
        a, t = route_a_rows(db, arm, cutoff=cutoff, held=inp["held"], capped=inp["capped"])
        c = route_a_counts(a, t)
        out["route_a"][arm.arm_id] = {**c, "twin_id": arm.twin_id, "broker": arm.broker,
                                      "insufficient": insufficient_a(c)}
    out["route_a_set"] = "none given" if route_a_set is None else f"closed {route_a_set.closed_on}, " \
                                                                  f"{len(route_a_set.arms)} arm(s)"
    assert_counts_only(out)
    return out


def read(db: Database, ctx: Any, *, route_a_set: RouteASet, snapshot: Mapping[str, Any], now: pd.Timestamp
         ) -> dict[str, Any]:
    """Verdict mode. Refused before READ_AT (no outcome is computed early). Any failure to produce the evidence of a
    route reads as that route not passing and is reported (G3-D: MAINTENANCE, never postponed)."""
    if now < READ_AT:
        raise PermissionError(f"g3 verdict: the read is {READ_AT.isoformat()}, now {now.isoformat()}: refused "
                              "(counts mode only before it)")
    out: dict[str, Any] = {"card": CARD, "read_at": now.isoformat(), "cutoff": READ_CUTOFF.isoformat(),
                           "module_sha256": module_sha(), "power": POWER_NOTE, "errors": {}}
    a_ok = b_ok = False
    try:
        if route_a_set.closed_on != SET_CLOSED:
            raise ValueError(f"eligible set closed {route_a_set.closed_on}, the card closes it {SET_CLOSED}")
        if snapshot.get("cutoff") != READ_CUTOFF.isoformat() or snapshot.get("card") != CARD:
            raise ValueError("the counts snapshot is not the card's 01-10 snapshot at the read's cutoff")
        inp = job_inputs(ctx, db, READ_CUTOFF)
        snap = snapshot.get("route_a") or {}
        units: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
        for arm in route_a_set.arms:
            if insufficient_a(snap.get(arm.arm_id)) is None and not arm.retired_after_close:
                units[arm.arm_id] = route_a_rows(db, arm, cutoff=READ_CUTOFF, held=inp["held"], capped=inp["capped"])
            else:      # decided from the snapshot, before any outcome: no row is read
                units[arm.arm_id] = (pd.DataFrame(), pd.DataFrame())
        out["route_a"] = route_a(units, snapshot=snap, retired={a.arm_id for a in route_a_set.arms
                                                               if a.retired_after_close})
        a_ok = bool(out["route_a"]["passed"])
    except Exception as exc:  # noqa: BLE001 - evidence that cannot be produced: the route does not pass
        out["errors"]["route_a"] = f"{type(exc).__name__}: {exc}"
    try:
        out["route_b"] = route_b(db, ctx)
        b_ok = bool(out["route_b"]["passed"])
    except Exception as exc:  # noqa: BLE001 - as above
        out["errors"]["route_b"] = f"{type(exc).__name__}: {exc}"
    out["verdict"] = verdict(a_ok, b_ok)
    return out


def _ts(s: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def main(argv: Sequence[str] | None = None, *, ctx_factory: Callable[[Path, str | None], Any] = _ctx,
         clock: Callable[[], pd.Timestamp] = lambda: pd.Timestamp.now(tz="UTC")) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--counts", action="store_true", help="per-arm counts against the floors, never an outcome")
    mode.add_argument("--verdict", action="store_true", help="the 2027-01-15 read (refused before it)")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--cutoff", default=None, help="counts mode only (default: the read's 2027-01-08 21:00 UTC)")
    ap.add_argument("--route-a", default=None, help="the closed eligible set (YAML); required for verdict")
    ap.add_argument("--snapshot", default=None, help="verdict: the 01-10 counts snapshot (JSON of counts mode)")
    ap.add_argument("--project", nargs="*", default=[], help="counts: later cutoffs to project route-B counts to")
    ap.add_argument("--json", default=None)
    a = ap.parse_args(argv)
    if a.verdict and (a.route_a is None or a.snapshot is None or a.cutoff is not None or a.project):
        ap.error("verdict needs --route-a and --snapshot, and takes no --cutoff or --project (fixed by the card)")
    work = Path(tempfile.mkdtemp(prefix="g3_read_"))
    try:
        db = Database(copy_ro(Path(a.state_dir) / "aux.db", work), "aux", migrate=False)
        ctx = ctx_factory(Path(a.state_dir), a.data_root)
        route_a_set = load_route_a(Path(a.route_a) if a.route_a else None)
        if a.counts:
            out = counts(db, ctx, cutoff=_ts(a.cutoff) if a.cutoff else READ_CUTOFF, route_a_set=route_a_set,
                         project=[_ts(p) for p in a.project])
        else:
            assert route_a_set is not None
            out = read(db, ctx, route_a_set=route_a_set, snapshot=json.loads(Path(a.snapshot).read_text()),
                       now=clock())
        text = json.dumps(out, indent=1, sort_keys=True, default=str)
        print(text)
        if a.json:
            Path(a.json).write_text(text + "\n")
        return 0 if a.counts or not out["errors"] else 3
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
