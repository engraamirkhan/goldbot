"""The nightly arm-vs-random-twin table for the demo learning cohort (autonomous cycle 2026-12-05). REPORT ONLY, K 0:
it never decides, retires, freezes or sizes anything, and no row is evidence.

Why it exists: every arm that trades today trades through the ADR 0095 demo learning cohort (accounts.yaml
`exploration.cohort`), and every cohort member is spec-retired, so `arm_lifecycle.decided` never reads it ("running,
not spec-retired") and aux.db arm_lifecycle_terms has had no row since 2026-11-19. Loosening `decided` would make the
kill-only lifecycle decide on cohort arms, which ADR 0095 keeps "retired for promotion and learning weights"; this
report measures them instead, by the lifecycle's own matching, and stops there.

The measurement, per (broker, cohort arm):
* Candidates: the arm's replayed gold candidates (r2 label, evidence `posterior`, voids out; `arm_lifecycle.
  lifecycle_obs`), taken and refused alike, from the cohort's `since` (the earliest of the broker's cohorts naming it)
  to the report day; a learning arm's own `since` also binds (`arm_lifecycle.day_terms`).
* The twin: "the mean r2 replay label of the matched control's candidates ... in the same (UTC hour, side) cell,
  decided on or before the candidate's session day (point in time), each event once" (`arm_lifecycle.twin_means`,
  `exploration_data.one_per_event`). Replay against replay: no fill cost enters either side.
* The control: the arm's named random control in the ARM-SPEC (`ops.jobs.named_controls`), else the strategy
  catalogue's pairing (`api.strategy_labels`), else its learning block's `control`.
* Figures: candidates, control candidates (one per event), matched candidates and the unmatched share, matched session
  days, the cell excess R (candidate-weighted mean of the day terms), the paired-day d (mean / sd of the day terms),
  a day-clustered percentile bootstrap CI of the excess (BOOT_DRAWS whole-day resamples, seeded BOOT_SEED), and the
  approximate GBP per R (median loss at the gate's stop of the arm's closed fills on the broker's cohort accounts).
* Flags: no control named; "control not recorded on broker" (no control row on that broker); a control with rows but
  no replay label; no arm candidate; unmatched above `arm_lifecycle.MAX_UNMATCHED` (the control's hours or sides do
  not cover the arm's: a GD1-like 00 UTC arm against a 07-13 UTC control reads 100 % unmatched); thinner than the
  lifecycle's MIN_N / MIN_DAYS.
* No settle lag and no freezing: a recent day may still gain labels, so a re-run of the day can move its figures. That
  is acceptable only because nothing reads this table to decide; any decision on these arms needs its own
  pre-registered read.

Writes aux.db `twin_report` only (one row per day, broker and arm; a re-run of the day replaces the day). Never
arm_lifecycle_terms, arm_lifecycle_reads or exploration_arm_status; no order path.
"""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord, load_record_json
from goldbot.db.connection import Database
from goldbot.research.arm_lifecycle import MAX_UNMATCHED, MIN_DAYS, MIN_N, _learning, day_terms, lifecycle_obs
from goldbot.research.arms import Arm
from goldbot.research.exploration_data import one_per_event

log = logging.getLogger(__name__)

BOOT_DRAWS = 2000               # whole-day resamples of the bootstrap CI
BOOT_SEED = 20261205            # fixed: a re-run of the same data gives the same interval
CI_LEVEL = 0.95
RECENT_DAYS = 7                 # the window of the lifecycle-writes count the job reports
NOT_RECORDED = "control not recorded on broker"
RULE = "twin report (report only, K 0; goldbot/research/twin_report.py)"
ControlSource = Literal["named", "catalogue", "learning"]


class TwinRow(FrozenRecord):
    """One (broker, cohort arm)'s arm-vs-random-twin figures for a day (aux.db `twin_report.body`). Never evidence."""
    day: str
    broker: str
    arm_id: str
    control_arm: str | None = None
    control_source: ControlSource | None = None
    since: str | None = None                # the cohort's first day on this broker (None: the arm's whole history)
    n_arm: int = 0                          # the arm's replayed candidates in the window, taken and refused
    n_control: int = 0                      # the control's replay-labelled candidates up to the day, one per event
    n_control_rows: int = 0                 # the control's candidates on the broker, labelled or not, one per event
    n_matched: int = 0                      # arm candidates with a twin
    unmatched_share: float | None = None
    n_days: int = 0                         # session days with at least one matched candidate
    excess_r: float | None = None           # candidate-weighted mean of the day terms (arm r2 - twin)
    day_d: float | None = None              # paired-day d: mean / sd of the day terms
    ci_lo: float | None = None              # day-clustered bootstrap CI of excess_r (CI_LEVEL)
    ci_hi: float | None = None
    gbp_per_r: float | None = None          # median loss at the stop of the arm's closed fills (account currency)
    n_gbp_per_r: int = 0
    flags: list[str] = []
    evidence: Literal[False] = False        # report only: never read for edge, never K
    rule: str = RULE


def control_for(arm: Arm, named: Mapping[str, str],
                catalogue: Mapping[str, str]) -> tuple[str | None, ControlSource | None]:
    """The arm's control and where it came from: the ARM-SPEC's named control, else the catalogue's pairing, else its
    learning block's `control`."""
    if arm.id in named:
        return named[arm.id], "named"
    if arm.id in catalogue:
        return catalogue[arm.id], "catalogue"
    block = _learning(arm)
    if block is not None and block.control:
        return block.control, "learning"
    return None, None


def day_bootstrap(terms: pd.DataFrame) -> tuple[float | None, float | None]:
    """The CI_LEVEL percentile interval of the candidate-weighted mean excess, resampling whole session days (rows of
    `terms`: term, n) with replacement, BOOT_DRAWS times from BOOT_SEED. (None, None) below two days."""
    k = len(terms)
    if k < 2:
        return None, None
    term, n = terms["term"].to_numpy(dtype=float), terms["n"].to_numpy(dtype=float)
    idx = np.random.default_rng(BOOT_SEED).integers(0, k, size=(BOOT_DRAWS, k))
    stats = (term * n)[idx].sum(axis=1) / n[idx].sum(axis=1)
    tail = (1 - CI_LEVEL) / 2 * 100
    lo, hi = np.percentile(stats, [tail, 100 - tail])
    return round(float(lo), 4), round(float(hi), 4)


def gbp_per_r(db: Database, arm_id: str, accounts: Collection[str],
              since: pd.Timestamp | None) -> tuple[float | None, int]:
    """(the median loss at the gate's stop, account currency, of the arm's closed filled trades on `accounts`; their
    number): the arm's 1 R in money, approximately (lots and stops vary per trade)."""
    from goldbot.engine.exploration import LEDGER, _ns
    where, args = "arm_id = ? AND closed = 1", list[Any]([arm_id])
    if since is not None:
        where, args = where + " AND ts_ns >= ?", [*args, _ns(since)]
    with db.connection() as conn:
        losses = [t.stop_loss for t in LEDGER.select(conn, where, tuple(args))
                  if t.account_id in accounts and t.fill_price is not None and t.stop_loss is not None
                  and t.stop_loss > 0]
    return (round(float(np.median(losses)), 2) if losses else None), len(losses)


def read_row(obs: pd.DataFrame, arm: Arm, *, broker: str, control: str | None, source: ControlSource | None,
             since: str | None, day: str, money: tuple[float | None, int] = (None, 0)) -> TwinRow:
    """One (broker, arm)'s row from the broker's candidates `obs` (module docstring)."""
    start = pd.Timestamp(since, tz="UTC") if since is not None else None
    window = obs if start is None else obs[(obs["arm_id"] != arm.id) | (obs["decision_utc"] >= start)]
    terms, fig = day_terms(window, arm, control=control, day=day)
    base: dict[str, Any] = dict(day=day, broker=broker, arm_id=arm.id, control_arm=control, control_source=source,
                                since=since, n_arm=int(fig["n_cands"]), gbp_per_r=money[0], n_gbp_per_r=money[1])
    flags: list[str] = []
    if not base["n_arm"]:
        flags.append("no replayed arm candidate in the window")
    if control is None:
        flags.append("no control: neither the ARM-SPEC, the catalogue nor a learning block names one")
        return TwinRow(**base, flags=flags)
    rows = obs[(obs["arm_id"] == control) & (obs["session_day"].astype(str) <= day)]
    base["n_control_rows"] = len(one_per_event(rows))
    base["n_control"] = len(one_per_event(rows[rows["label_sim_r"].notna()]))
    if not base["n_control_rows"]:
        return TwinRow(**base, flags=[*flags, NOT_RECORDED])
    if not base["n_control"]:
        return TwinRow(**base, flags=[*flags, "control has no replay label on broker"])
    matched = terms[(terms["n"] > 0) & np.isfinite(terms["term"].to_numpy(dtype=float))]
    unmatched = fig.get("unmatched_share")
    x, n = matched["term"].to_numpy(dtype=float), matched["n"].to_numpy(dtype=float)
    base.update(unmatched_share=unmatched, n_matched=int(n.sum()), n_days=len(matched))
    if len(x):
        base["excess_r"] = round(float((x * n).sum() / n.sum()), 4)
    if len(x) >= 2 and float(np.std(x, ddof=1)) > 0:
        base["day_d"] = round(float(x.mean() / np.std(x, ddof=1)), 4)
    base["ci_lo"], base["ci_hi"] = day_bootstrap(matched)
    if unmatched is not None and unmatched > MAX_UNMATCHED:
        flags.append(f"unmatched {unmatched:.0%} > {MAX_UNMATCHED:.0%}: the control's (UTC hour, side) cells do not "
                     "cover the arm's")
    if base["n_arm"] and (base["n_matched"] < MIN_N or base["n_days"] < MIN_DAYS):
        flags.append(f"thin: {base['n_matched']} matched candidates over {base['n_days']} days (the lifecycle reads "
                     f"from {MIN_N} / {MIN_DAYS})")
    return TwinRow(**base, flags=flags)


def run(db: Database, *, members: Mapping[str, Mapping[str, str | None]], arms: Mapping[str, Arm],
        named: Mapping[str, str], catalogue: Mapping[str, str], accounts: Mapping[str, Collection[str]], day: str,
        now: pd.Timestamp, obs: Mapping[str, pd.DataFrame] | None = None) -> list[TwinRow]:
    """Every cohort arm of every broker (`members`: broker -> arm id -> the cohort's `since`), read and written to
    aux.db `twin_report`. `obs`: the brokers' candidates (default `arm_lifecycle.lifecycle_obs`). A read that raises
    is a row with the exception named; the others are still read."""
    out: list[TwinRow] = []
    for broker in sorted(members):
        frame = obs[broker] if obs is not None and broker in obs else lifecycle_obs(db, broker)
        for arm_id in sorted(members[broker]):
            since = members[broker][arm_id]
            arm = arms.get(arm_id)
            if arm is None:
                out.append(TwinRow(day=day, broker=broker, arm_id=arm_id, since=since,
                                   flags=["arm not in the ARM-SPEC: not read"]))
                continue
            control, source = control_for(arm, named, catalogue)
            try:
                money = gbp_per_r(db, arm_id, accounts.get(broker, ()),
                                  pd.Timestamp(since, tz="UTC") if since is not None else None)
                out.append(read_row(frame, arm, broker=broker, control=control, source=source, since=since, day=day,
                                    money=money))
            except Exception as exc:            # noqa: BLE001 - one arm's failure must not hide the others' rows
                log.exception("twin report: the read of %s on %s raised", arm_id, broker)
                out.append(TwinRow(day=day, broker=broker, arm_id=arm_id, control_arm=control,
                                   control_source=source, since=since,
                                   flags=[f"read raised {type(exc).__name__}"]))
    record(db, day, out, now=now)
    return out


def record(db: Database, day: str, rows: list[TwinRow], *, now: pd.Timestamp) -> None:
    """The day's rows, replacing any an earlier run of the same day wrote (an arm that left the cohort leaves too)."""
    ns = int(pd.Timestamp(now).value)
    with db.write() as conn:
        conn.execute("DELETE FROM twin_report WHERE day = ?", (day,))
        conn.executemany("INSERT INTO twin_report (day, broker, arm_id, recorded_ns, body) VALUES (?, ?, ?, ?, ?)",
                         [(r.day, r.broker, r.arm_id, ns, r.model_dump_json()) for r in rows])


def rows_of(db: Database, day: str) -> list[TwinRow]:
    """The day's rows (the scorecard, reports and tests); read tolerantly (ADR 0010)."""
    with db.connection() as conn:
        got = conn.execute("SELECT body FROM twin_report WHERE day = ? ORDER BY broker, arm_id", (day,)).fetchall()
    return [load_record_json(TwinRow, b, source="twin_report") for (b,) in got]


def recent_lifecycle_writes(db: Database, now: pd.Timestamp, days: int = RECENT_DAYS) -> dict[str, int]:
    """How many arm_lifecycle_terms and arm_lifecycle_reads rows were written in the `days` before `now`: the
    scorecard's check that the decided path is still producing anything (it wrote no term from 2026-11-19 on)."""
    since = int((pd.Timestamp(now) - pd.Timedelta(days=days)).value)
    with db.connection() as conn:
        return {f"lifecycle_{t}_{days}d": int(conn.execute(f"SELECT COUNT(*) FROM arm_lifecycle_{t} "  # noqa: S608
                                                           "WHERE recorded_ns >= ?", (since,)).fetchone()[0])
                for t in ("terms", "reads")}


def summary(rows: list[TwinRow]) -> dict[str, Any]:
    """The job's result: rows, how many carry a flag, how many have an excess, the flags by kind; never evidence."""
    kinds: dict[str, int] = {}
    for r in rows:
        for f in r.flags:
            k = f.split(":", 1)[0].split(" ", 1)[0] if not f.startswith(NOT_RECORDED) else NOT_RECORDED
            kinds[k] = kinds.get(k, 0) + 1
    return {"rows": len(rows), "flagged": sum(bool(r.flags) for r in rows),
            "with_excess": sum(r.excess_r is not None for r in rows), "flags_by_kind": kinds, "evidence": False}


__all__ = ["BOOT_DRAWS", "BOOT_SEED", "CI_LEVEL", "NOT_RECORDED", "TwinRow", "control_for", "day_bootstrap",
           "gbp_per_r", "read_row", "recent_lifecycle_writes", "record", "rows_of", "run", "summary"]
