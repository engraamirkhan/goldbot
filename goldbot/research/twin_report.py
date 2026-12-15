"""The nightly arm-vs-random-twin table for the demo learning cohort (autonomous cycle 2026-12-05). REPORT ONLY, K 0:
it never decides, retires, freezes or sizes anything, and no row is evidence.

Not the G3 read. G3 route A closed empty (docs/research/prereg-2026-12-05-g3-route-a-set.md); the 2027-01-15 read is
scripts/research/g3_read.py only. Retired cohort arms are not G3-eligible; any figure here is descriptive. A CI that
excludes 0 is unadjusted (arms, brokers and daily looks), never "beating" the twin.

Why it exists: every arm that trades today trades through the ADR 0095 demo learning cohort (accounts.yaml
`exploration.cohort`), and every cohort member is spec-retired, so `arm_lifecycle.decided` never reads it ("running,
not spec-retired") and aux.db arm_lifecycle_terms has had no row since 2026-11-19. Loosening `decided` would make the
kill-only lifecycle decide on cohort arms, which ADR 0095 keeps "retired for promotion and learning weights"; this
report measures them instead, by the lifecycle's own matching, and stops there.

The measurement, per (broker, cohort arm):
* Candidates: the arm's replayed gold candidates (r2 label, evidence `posterior`, voids out; `arm_lifecycle.
  lifecycle_obs`), taken and refused alike, from the cohort's `since` (the earliest of the broker's cohorts naming it)
  to the report day; a learning arm's own `since` also binds (`arm_lifecycle.day_terms`). The cohort's `since` bounds
  the control's rows too (quant F2): a control label from before the cohort is no twin of it.
* The twin: "the mean r2 replay label of the matched control's candidates ... in the same (UTC hour, side) cell,
  decided on or before the candidate's session day (point in time), each event once" (`arm_lifecycle.twin_means`,
  `exploration_data.one_per_event`). Replay against replay: both sides are r2 `sim_r`, net of the modelled costs
  (bid/ask, session leg charges, stop overshoot, commission, swap); no broker fill enters either side; the gross is
  `mid_r`.
* The control: the arm's named random control in the ARM-SPEC (`ops.jobs.named_controls`), else the strategy
  catalogue's pairing (`api.strategy_labels`), else its learning block's `control`.
* The same-day twin (quant F2, the G3-style statistic): the mean r2 label of the control's candidates in the same
  (UTC hour, side) cell on the SAME session day. Its day term is the matched candidates' mean (arm r2 - same-day twin);
  `excess_same_day_r` is the unweighted mean of those terms over the days where both exist.
* Settle lag (quant F3, `arm_lifecycle.settled_at` with the longer of the day's candidates' holds and `arm_hold`): a
  day not yet settled may still gain labels, so it counts in n_arm, n_unlabelled and n_unsettled_days and never in
  a figure below.
* Figures, over the settled days: matched candidates and session days; the cell excess R vs the cumulative twin
  (`excess_r`, candidate-weighted mean of the day terms, and `excess_day_mean_r`, their unweighted mean; quant F6);
  the arm's and the twin's own mean r2 over the matched candidates (`arm_mean_r` - `twin_mean_r` = `excess_r`; quant
  F4); `day_d` (mean / sd of the day terms against the cumulative twin: a standardised day mean, not a paired-day
  statistic); a day-clustered percentile bootstrap CI of `excess_r` (BOOT_DRAWS whole-day resamples, seeded
  BOOT_SEED); and the approximate money per R (`gbp_per_r`, in the account currency named by `gbp_per_r_currency`:
  median loss at the gate's stop of the arm's closed fills, sent before the report day's end, on the broker's accounts
  whose cohort or learning set names the arm (quant RF3 2026-12-15: never another account's fills of the same id)). The unmatched share is over every labelled candidate, settled or not.
* Replay-only controls (prereg-amendment-2026-12-11-vantage-replay-controls.md): a `control_mode: replay_only`
  control's row is flagged `control=replay`; its decisive delta is the arm's r2 label against the control's r2 label,
  and the arm's fill delta against the same twin (`fill_excess_r`) is reported beside it, never decisive. The control
  accounts are named, and an event recorded under several accounts or brokers counts once.
* Window twins (GD-1, scorecard 2026-12-15: the only arm that can send had no row): a running learning arm on a demo
  probe_only account is a member from its learning `since`, cohort or not. An arm whose learning prereg is in
  WINDOW_TWIN_PREREGS is matched on side only, never on UTC hour: GD-1's prereg (prereg-amendment-2026-11-20-gd1-asia-
  learning.md) draws its control "at one seeded hour a weekday drawn from 07:00..13:00 UTC", so "a clock arm's hour
  (00) never meets its control's (07-13)", and section 6 defines the read as "the arm's r2 replay labels over every
  candidate, taken or refused ... against the control's r2 replay labels over its candidates". Its day term is the
  same-day pair (quant RF1 2026-12-15): the arm's day minus the control's labels on the SAME session day, so the
  control's day-to-day variance is in every term and in the CI; a day with no control label that session day is
  unmatched. `excess_r`, `excess_day_mean_r`, `day_d`, `arm_mean_r`, `twin_mean_r` (the same-day control mean) and
  the CI are read from those pairs. A window control is not a random twin (quant RF2): the excess is Asia vs
  western-day drift, never edge over random, and is never pooled with the random-twin rows; GD1D and GD1P trade one
  signal and are never pooled either. "It never compares the arm's fills with the control", so such a row reports no
  fill delta. The row decides nothing: the arm's section 5 kill rule decides.
* Flags: no control named; "control not recorded on broker" (no control row on that broker); a control with rows but
  no replay label; no arm candidate; unmatched above `arm_lifecycle.MAX_UNMATCHED` (the control's hours or sides do
  not cover the arm's: a GD1-like 00 UTC arm against a 07-13 UTC control reads 100 % unmatched); thinner than the
  lifecycle's MIN_N / MIN_DAYS.
* No freezing: a settled day may still gain a late label, so a re-run of the day can move its figures. That is
  acceptable only because nothing reads this table to decide; any decision on these arms needs its own pre-registered
  read (a new card, K booked per arm, not eligible for the 2027-01-15 G3 read).
* A broker whose candidate read raises gets one flagged row per cohort arm (`read raised <Exc>`); the other brokers
  are still read.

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
from goldbot.research.arm_lifecycle import (
    MAX_UNMATCHED,
    MIN_DAYS,
    MIN_N,
    _learning,
    arm_hold,
    day_terms,
    lifecycle_obs,
    settled_at,
    twin_means,
)
from goldbot.research.arms import Arm
from goldbot.research.exploration_data import one_per_event

log = logging.getLogger(__name__)

BOOT_DRAWS = 2000               # whole-day resamples of the bootstrap CI
BOOT_SEED = 20261205            # fixed: a re-run of the same data gives the same interval
CI_LEVEL = 0.95
RECENT_DAYS = 7                 # the window of the lifecycle-writes count the job reports
NOT_RECORDED = "control not recorded on broker"
REPLAY_FLAG = ("control=replay: a replay_only control (recorded refused, never sent); the decisive delta is arm r2 "
               "label vs control r2 label, the fill delta is reported only")
RULE = "twin report (report only, K 0; goldbot/research/twin_report.py)"
# learning preregs whose control is drawn at other UTC hours by design: the twin cell is the side only (docstring)
WINDOW_TWIN_PREREGS = frozenset({"prereg-amendment-2026-11-20-gd1-asia-learning"})
WINDOW_FLAG = ("window twin (prereg-amendment-2026-11-20-gd1-asia-learning.md sections 4, 6): arm r2 label vs control "
               "r2 label matched on side only, never the (UTC hour, side) cell, the Asia window's excess over the "
               "western day's 7 hours; both sides r2 replay labels net of the modelled costs (bid/ask spread, "
               "measured leg charges, commission, swap), never broker fills; same-day pair: arm day minus the "
               "control's same session day; descriptive, decides nothing (the arm's section 5 kill rule decides; not "
               "the G3 read); a window control, not a random twin: the excess is Asia vs western-day drift, never edge "
               "over random; read arm_mean_r for whether the arm pays; never pooled with the random-twin rows in any "
               "adjustment; GD1D and GD1P trade one signal and are never pooled (quant 2026-12-11).")
WINDOW_NO_FILL = ("fill delta not reported: the window twin's prereg never compares the arm's fills (HAR-selected days) "
                  "with the control (section 6)")
ControlSource = Literal["named", "catalogue", "learning"]


class TwinRow(FrozenRecord):
    """One (broker, cohort arm)'s arm-vs-random-twin figures for a day (aux.db `twin_report.body`). Never evidence."""
    day: str
    broker: str
    arm_id: str
    control_arm: str | None = None
    control_source: ControlSource | None = None
    since: str | None = None                # the cohort's first day on this broker (None: the arm's whole history)
    n_arm: int = 0                          # the arm's replay-labelled candidates in the window, taken and refused
    n_unlabelled: int = 0                   # the arm's candidates in the window with no r2 label yet
    n_unsettled_days: int = 0               # the arm's session days not yet settled: counted, in no figure
    n_control: int = 0                      # the control's replay-labelled candidates in the window, one per event
    n_control_rows: int = 0                 # the control's candidates in the window, labelled or not, one per event
    n_matched: int = 0                      # settled arm candidates with a twin
    unmatched_share: float | None = None    # over every labelled candidate, settled or not
    n_days: int = 0                         # settled session days with at least one matched candidate
    excess_r: float | None = None           # candidate-weighted mean of the day terms (arm r2 - cumulative twin)
    excess_day_mean_r: float | None = None  # unweighted mean of the same day terms (quant F6)
    excess_same_day_r: float | None = None  # unweighted mean of the same-day-twin day terms (quant F2, G3-style)
    n_same_days: int = 0                    # settled days where the arm and its same-day twin both exist
    arm_mean_r: float | None = None         # the matched candidates' mean r2 (quant F4)
    twin_mean_r: float | None = None        # their cumulative twins' mean: arm_mean_r - twin_mean_r = excess_r
    day_d: float | None = None              # mean / sd of the cumulative-twin day terms (not a paired-day statistic)
    ci_lo: float | None = None              # day-clustered bootstrap CI of excess_r (CI_LEVEL); unadjusted
    ci_hi: float | None = None
    gbp_per_r: float | None = None          # median loss at the stop of the arm's closed fills, account currency
    gbp_per_r_currency: str | None = None   # that account currency (None: undeclared or mixed on the cohort accounts)
    n_gbp_per_r: int = 0
    # prereg-amendment-2026-12-11-vantage-replay-controls.md (quant conditions 2, 4, 5): a `control_mode:
    # replay_only` control is flagged `control=replay`; the decisive delta stays arm r2 label vs control r2 label
    # (excess_r, ci_*); the arm's fill-based delta against the same twin is reported beside it and never decides
    control_replay: bool = False
    control_accounts: list[str] = []        # the accounts the control's rows came from (keyed by account)
    fill_excess_r: float | None = None      # mean (arm fill R - its cumulative twin) over matched filled candidates
    n_fill: int = 0
    window_twin: bool = False               # matched on side only (WINDOW_TWIN_PREREGS); never a fill delta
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


def window_twin(arm: Arm) -> bool:
    """Whether `arm`'s learning prereg is in WINDOW_TWIN_PREREGS: its twin is matched on side only (module docstring)."""
    block = _learning(arm)
    if block is None:
        return False
    return block.prereg.split("#", 1)[0].rsplit("/", 1)[-1].removesuffix(".md") in WINDOW_TWIN_PREREGS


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
              since: pd.Timestamp | None, *, day: str) -> tuple[float | None, int]:
    """(the median loss at the gate's stop, account currency, of the arm's closed filled trades on `accounts` (the
    broker's accounts whose cohort or learning set names the arm: `run`) sent before report day `day` ends; their
    number): the arm's 1 R in money, approximately (lots and stops vary per
    trade). The upper bound keeps a re-run of an old day on that day's fills."""
    from goldbot.engine.exploration import LEDGER, _ns
    from goldbot.ops.report_days import day_bounds
    where, args = "arm_id = ? AND closed = 1 AND ts_ns < ?", list[Any]([arm_id, _ns(day_bounds(day)[1])])
    if since is not None:
        where, args = where + " AND ts_ns >= ?", [*args, _ns(since)]
    with db.connection() as conn:
        losses = [t.stop_loss for t in LEDGER.select(conn, where, tuple(args))
                  if t.account_id in accounts and t.fill_price is not None and t.stop_loss is not None
                  and t.stop_loss > 0]
    return (round(float(np.median(losses)), 2) if losses else None), len(losses)


def same_day_means(cands: pd.DataFrame, ctrl: pd.DataFrame, *, by_hour: bool = True) -> np.ndarray:
    """Each candidate's same-day twin: the mean r2 label of the control's candidates in its (UTC hour, side) cell on
    its own session day (NaN: none there). `by_hour` False: the side only (a window twin)."""
    out = np.full(len(cands), np.nan)
    if ctrl.empty or cands.empty:
        return out
    key = ["h", "s", "d"]

    def hour(frame: pd.DataFrame) -> np.ndarray:
        return frame["decision_utc"].dt.hour.to_numpy() if by_hour else np.zeros(len(frame), dtype=int)
    c = pd.DataFrame({"h": hour(ctrl), "s": ctrl["side"].astype(int).to_numpy(),
                      "d": ctrl["session_day"].astype(str).to_numpy(), "r": ctrl["label_sim_r"].to_numpy(dtype=float)})
    cell = c.groupby(key)["r"].mean().rename("t").reset_index()
    a = pd.DataFrame({"h": hour(cands), "s": cands["side"].astype(int).to_numpy(),
                      "d": cands["session_day"].astype(str).to_numpy()})
    return a.merge(cell, on=key, how="left")["t"].to_numpy(dtype=float)


def _settled_days(per: pd.DataFrame, arm: Arm, now: pd.Timestamp) -> set[str]:
    """The session days of `per` (day_terms' day table) whose labels have settled by `now`: `settled_at` with the
    longer of the day's candidates' holds and the arm's own (`arm_hold`), as `arm_lifecycle.freeze` reads them."""
    own, out = arm_hold(arm), set()
    for day, held in zip(per["day"].astype(str), per["hold_s"].to_numpy(dtype=float), strict=True):
        hold = max(own, pd.Timedelta(seconds=float(held))) if np.isfinite(held) else own
        if now >= settled_at(day, hold):
            out.add(day)
    return out


def read_row(obs: pd.DataFrame, arm: Arm, *, broker: str, control: str | None, source: ControlSource | None,
             since: str | None, day: str, now: pd.Timestamp, money: tuple[float | None, int] = (None, 0),
             currency: str | None = None, replay_control: bool = False) -> TwinRow:
    """One (broker, arm)'s row from the broker's candidates `obs` (module docstring). The cohort's `since` bounds the
    arm's and the control's rows alike (quant F2); only settled days enter the figures (quant F3). A window twin
    (`window_twin`) is matched on side only and reports no fill delta."""
    window = obs if since is None else obs[obs["decision_utc"] >= pd.Timestamp(since, tz="UTC")]
    # an arm with no control still gets its day table (unlabelled and unsettled counts): "" names no arm, no twin
    terms, fig = day_terms(window, arm, control=control if control is not None else "", day=day)
    settled = _settled_days(terms, arm, now)
    base: dict[str, Any] = dict(
        day=day, broker=broker, arm_id=arm.id, control_arm=control, control_source=source, since=since,
        n_arm=int(fig["n_cands"]), n_unlabelled=int(terms["n_unlabelled"].sum()),
        n_unsettled_days=int((~terms["day"].astype(str).isin(settled)).sum()),
        gbp_per_r=money[0], gbp_per_r_currency=currency, n_gbp_per_r=money[1], control_replay=replay_control)
    windowed = window_twin(arm)
    base["window_twin"] = windowed
    flags: list[str] = [REPLAY_FLAG] if replay_control else []
    if windowed:
        flags.append(WINDOW_FLAG)
    if not base["n_arm"]:
        flags.append("no replayed arm candidate in the window")
    if control is None:
        flags.append("no control: neither the ARM-SPEC, the catalogue nor a learning block names one")
        return TwinRow(**base, flags=flags)
    rows = window[(window["arm_id"] == control) & (window["session_day"].astype(str) <= day)]
    if "account_id" in rows:
        base["control_accounts"] = sorted({str(a) for a in rows["account_id"]})
    # one row per event whatever account or broker recorded it (quant condition 5): the event key without the broker
    rows = rows.drop(columns=["broker"], errors="ignore")
    base["n_control_rows"] = len(one_per_event(rows))
    ctrl = one_per_event(rows[rows["label_sim_r"].notna()])
    base["n_control"] = len(ctrl)
    if not base["n_control_rows"]:
        return TwinRow(**base, flags=[*flags, NOT_RECORDED])
    if not base["n_control"]:
        return TwinRow(**base, flags=[*flags, "control has no replay label on broker"])
    # the settled matched candidates, the same set day_terms' terms are built from
    a = window[(window["arm_id"] == arm.id) & (window["session_day"].astype(str) <= day)]
    block = _learning(arm)
    if block is not None:
        a = a[a["decision_utc"] >= pd.Timestamp(block.since, tz="UTC")]
    unmatched = fig.get("unmatched_share")
    if windowed:                                # day_terms matched by (UTC hour, side); over every labelled one
        labelled = a[a["label_sim_r"].notna()]
        unmatched = (float(1 - np.isfinite(same_day_means(labelled, ctrl, by_hour=False)).mean())
                     if len(labelled) else None)
    base["unmatched_share"] = unmatched
    cands = a[a["label_sim_r"].notna() & a["session_day"].astype(str).isin(settled)].reset_index(drop=True)
    r = cands["label_sim_r"].to_numpy(dtype=float)
    same = same_day_means(cands, ctrl, by_hour=not windowed)
    # quant RF1: a window twin's pair is the control's same session day; every other row keeps the cumulative twin
    twin = same if windowed else twin_means(cands, ctrl)
    ok = np.isfinite(twin)
    per = pd.DataFrame({"day": cands["session_day"].astype(str).to_numpy()[ok], "term": r[ok] - twin[ok]})
    matched = per.groupby("day", sort=True)["term"].agg(term="mean", n="count").reset_index()
    x, n = matched["term"].to_numpy(dtype=float), matched["n"].to_numpy(dtype=float)
    base.update(n_matched=int(n.sum()), n_days=len(matched))
    if len(x):
        base.update(excess_r=round(float((x * n).sum() / n.sum()), 4), excess_day_mean_r=round(float(x.mean()), 4),
                    arm_mean_r=round(float(r[ok].mean()), 4), twin_mean_r=round(float(twin[ok].mean()), 4))
    if len(x) >= 2 and float(np.std(x, ddof=1)) > 0:
        base["day_d"] = round(float(x.mean() / np.std(x, ddof=1)), 4)
    base["ci_lo"], base["ci_hi"] = day_bootstrap(matched)
    if windowed:
        flags.append(WINDOW_NO_FILL)
    elif "label_fill_r" in cands:               # reported beside the label delta, never decisive
        fill = pd.to_numeric(cands["label_fill_r"], errors="coerce").to_numpy(dtype=float)
        has = ok & np.isfinite(fill)
        if has.any():
            base.update(fill_excess_r=round(float((fill[has] - twin[has]).mean()), 4), n_fill=int(has.sum()))
    both = np.isfinite(same)
    if both.any():
        sd = pd.Series(r[both] - same[both]).groupby(cands["session_day"].astype(str).to_numpy()[both]).mean()
        base.update(excess_same_day_r=round(float(sd.mean()), 4), n_same_days=len(sd))
    if unmatched is not None and unmatched > MAX_UNMATCHED and windowed:
        flags.append(f"unmatched {unmatched:.0%} > {MAX_UNMATCHED:.0%}: no control label on the candidate's session "
                     "day")
    elif unmatched is not None and unmatched > MAX_UNMATCHED:
        flags.append(f"unmatched {unmatched:.0%} > {MAX_UNMATCHED:.0%}: the control's (UTC hour, side) cells do not "
                     "cover the arm's")
    if base["n_arm"] and (base["n_matched"] < MIN_N or base["n_days"] < MIN_DAYS):
        flags.append(f"thin: {base['n_matched']} matched candidates over {base['n_days']} days (the lifecycle reads "
                     f"from {MIN_N} / {MIN_DAYS})")
    return TwinRow(**base, flags=flags)


def run(db: Database, *, members: Mapping[str, Mapping[str, str | None]], arms: Mapping[str, Arm],
        named: Mapping[str, str], catalogue: Mapping[str, str],
        accounts: Mapping[str, Mapping[str, Collection[str]]], day: str,
        now: pd.Timestamp, obs: Mapping[str, pd.DataFrame] | None = None,
        currency: Mapping[str, str | None] | None = None) -> list[TwinRow]:
    """Every cohort arm of every broker (`members`: broker -> arm id -> the cohort's `since`), read and written to
    aux.db `twin_report`. `accounts`: broker -> arm id -> the accounts whose cohort or learning set names the arm (the
    fills `gbp_per_r` reads, quant RF3). `obs`: the brokers' candidates (default `arm_lifecycle.lifecycle_obs`); `currency`: broker ->
    the cohort accounts' account currency. A read that raises (a broker's candidates, or one arm) is a flagged row per
    arm it covers, with the exception named; the others are still read."""
    out: list[TwinRow] = []
    for broker in sorted(members):
        try:
            frame = obs[broker] if obs is not None and broker in obs else lifecycle_obs(db, broker)
        except Exception as exc:                # noqa: BLE001 - one broker's failure must not hide the others' rows
            log.exception("twin report: the candidate read of %s raised", broker)
            out.extend(TwinRow(day=day, broker=broker, arm_id=arm_id, since=since,
                               flags=[f"read raised {type(exc).__name__}"])
                       for arm_id, since in sorted(members[broker].items()))
            continue
        for arm_id in sorted(members[broker]):
            since = members[broker][arm_id]
            arm = arms.get(arm_id)
            if arm is None:
                out.append(TwinRow(day=day, broker=broker, arm_id=arm_id, since=since,
                                   flags=["arm not in the ARM-SPEC: not read"]))
                continue
            control, source = control_for(arm, named, catalogue)
            try:
                money = gbp_per_r(db, arm_id, accounts.get(broker, {}).get(arm_id, ()),
                                  pd.Timestamp(since, tz="UTC") if since is not None else None, day=day)
                ctrl_arm = arms.get(control) if control is not None else None
                out.append(read_row(frame, arm, broker=broker, control=control, source=source, since=since, day=day,
                                    now=now, money=money, currency=(currency or {}).get(broker),
                                    replay_control=ctrl_arm is not None and ctrl_arm.control_mode == "replay_only"))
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


__all__ = ["BOOT_DRAWS", "BOOT_SEED", "CI_LEVEL", "NOT_RECORDED", "WINDOW_TWIN_PREREGS", "TwinRow", "control_for",
           "day_bootstrap", "gbp_per_r", "read_row", "recent_lifecycle_writes", "record", "rows_of", "run",
           "same_day_means", "summary", "window_twin"]
