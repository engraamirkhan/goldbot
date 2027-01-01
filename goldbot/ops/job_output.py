"""What one run of a scheduled job produced (finding JOB-PRODUCES-NOTHING). A job that answers `no_file`, `stale` or
`skipped` finishes without an error, so health's `job:<name>` read OK for ever (long_history_refresh did for 48 runs).
Rule: "a job result says whether it produced anything, and health WARNs after a stated number of days without output,
with a list of jobs allowed to be idle and why".

  RULES    one `OutputRule` per job of goldbot.ops.jobs.JOBS (the unit suite fails on a job without one): how its result
           is read, and how many days without output health accepts (`days`).
  Output   the verdict on one result. `produced`; `idle`: there was legitimately nothing to do, with the reason (a
           switched-off feature, a reclaimed MT5 box, a closed market, an empty queue); `nothing`: it should have
           produced and did not, with what it said. A skip reason this module does not know is `nothing`, never idle.
  judge    the scheduler stores each run's `OutputMark` beside the result (JobState.output, never inside it: a result
           keyed by account is read key by key elsewhere). `since` is the first run of the stretch without output.
           Output ends it, and so does an idle run that had nothing left to do (an empty queue, a feature switched
           off): what began it is over. An idle run that could not have produced (`blocked`: a closed market, a
           reclaimed box) says nothing about the fault and keeps it. No idle run starts one.
  overdue  health's line for a job whose stretch is at least `days` old, unless it is excused: every account without
           output is one whose reclaimed box health already reports (`reclaimed:<account>`), or the work is done by the
           job's other slot (`other_slot`: the two daily-break slots of tick_record).

A learning job's own, stricter contract is goldbot/ops/learning_contract.py. A job that is retired has no row (the
scheduler prunes it) and one that fails or never runs is `job:<name>`'s FAIL already. Bookkeeping only: nothing here is
read by an engine, the RiskGate or an exit.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any, Literal

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp, load_record
from goldbot.data.broker_capture import REFERENCE_ACCOUNT
from goldbot.ops.learning_contract import market_closed

State = Literal["produced", "idle", "nothing"]
WHY_CHARS = 160


class Output(FrozenRecord):
    state: State
    why: str = ""
    accounts: tuple[str, ...] = ()       # the accounts that gave no output, when the job works per account
    blocked: bool = False                # idle because it could not have produced: the stretch goes on (`judge`)


class OutputMark(FrozenRecord):
    """The verdict on a job's last successful run, stored in its scheduler state."""
    state: State
    why: str = ""
    accounts: tuple[str, ...] = ()
    since: UtcTimestamp | None = None    # when the first run of this stretch without output finished


Result = Mapping[str, Any]
PRODUCED = Output(state="produced")

# the skip reasons that are legitimate: their first words, as the jobs write them (tests/test_job_output.py gets each
# one from the job itself). Every other "skipped" is `nothing`
NO_BOX = "reclaimed (P9-RECLAIM-EXPECTED"                   # feed_reconcile, broker_ledger, tick_record: no MT5 box
IDLE_SKIPS = (
    NO_BOX,
    "always open: recorded by its engine",                  # tick_record: a 24/7 account
    "no enabled account has exploration on",                # daily_review: switched off in accounts.yaml
    "no demo probe_only account has exploration on",        # arm_lifecycle: as above
    "research.arm_lifecycle.enabled is false",              # arm_lifecycle: switched off in settings
    "no exploration fill in the window",                    # cost_refresh_check: nothing traded, nothing to compare
    "no enabled account of a broker in the table",          # cost_refresh_check
    "no closed gold exploration fill or probe in the window",   # cost_refresh_check
    "window overlaps the table's measurement window",       # cost_refresh_check: a table younger than the window
    "no review due",                                        # monthly_review: a host first started after the catch-up days
)
WEEKEND_DECISION = "is a weekend day: no decision"          # limits_job: the market is shut on the day decided for


def _nothing(why: str, *accounts: str) -> Output:
    return Output(state="nothing", why=why[:WHY_CHARS], accounts=accounts)


def _idle(why: str, *, blocked: bool = False) -> Output:
    return Output(state="idle", why=why[:WHY_CHARS], blocked=blocked)


def _skip(r: Result) -> Output | None:
    """The verdict on `{"skipped": why}`; None when the result is not a skip."""
    if "skipped" not in r or not isinstance(r["skipped"], str):
        return None
    why = r["skipped"]
    if why.startswith(NO_BOX) or WEEKEND_DECISION in why:
        return _idle(why, blocked=True)
    return _idle(why) if why.startswith(IDLE_SKIPS) else _nothing(f"skipped: {why}")


def _n(v: Any) -> float:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0.0


def counts(*keys: str, zero: str | None = None) -> Callable[[Result], Output]:
    """Produced when any of `keys` is above 0. All zero: idle with `zero` as the reason when that is how the job says
    it had nothing to do, else nothing."""
    def read(r: Result) -> Output:
        if any(_n(r.get(k)) > 0 for k in keys):
            return PRODUCED
        return _idle(zero) if zero is not None and all(k in r for k in keys) else _nothing(", ".join(f"{k} 0" for k in keys))
    return read


def has(key: str) -> Callable[[Result], Output]:
    """Produced when the result carries a value under `key` (a snapshot id, the day a review covers)."""
    return lambda r: PRODUCED if r.get(key) else _nothing(f"no {key} in the result")


def per_account(read: Callable[[Result], Output], *, none: str | None = None,
                pick: Callable[[str, Result], bool] = lambda k, v: True) -> Callable[[Result], Output]:
    """A result keyed by account: nothing while any account gave nothing (named, so one that works never hides one that
    does not), produced when one did and the rest were idle. `none`: why a result without any account is idle."""
    def whole(r: Result) -> Output:
        rows = {str(k): v for k, v in r.items() if isinstance(v, Mapping) and pick(str(k), v)}
        if not rows:
            return _idle(none) if none is not None and not r else _nothing("no account in the result")
        got = {k: _skip(v) or read(v) for k, v in rows.items()}
        if bad := {k: o for k, o in got.items() if o.state == "nothing"}:
            return _nothing("; ".join(f"{k}: {o.why}" for k, o in bad.items()), *bad)
        if any(o.state == "produced" for o in got.values()):
            return PRODUCED
        return next((o for o in got.values() if o.blocked), next(iter(got.values())))
    return whole


def _ticks(r: Result) -> Output:
    """One account's tick pull: closed server days written, or none left to write."""
    if r.get("written"):
        return PRODUCED
    return _idle("every closed day is already on disk") if _n(r.get("behind")) <= 0 and "deferred" not in r \
        else _nothing(f"0 days written, {_n(r.get('behind')):.0f} behind")


def _cost_refresh(r: Result) -> Output:
    """Each cost-of-record table's half is judged, not applicable, or skipped; one judged half is output."""
    halves = [v for k, v in r.items() if k.split("@")[0] in ("v1", "v3") and isinstance(v, Mapping)]
    got = [_idle(str(h["not_applicable"])) if "not_applicable" in h else _skip(h) or PRODUCED for h in halves]
    for state in ("produced", "nothing"):
        if hit := next((o for o in got if o.state == state), None):
            return hit
    return next((o for o in reversed(got)), _nothing("no cost table judged"))


def _saturday(r: Result) -> Output:
    """The weekly bar sync (specialist retraining is retired: settings research.specialist_retrain). It loads the same
    yearly files again, so its row counts prove nothing: the output is a newer last bar."""
    got, before, after = r.get("bars_synced"), r.get("newest_bar_before_utc"), r.get("newest_bar_utc")
    if not isinstance(got, Mapping) or not after:
        return _nothing(f"bars not synced: {got if isinstance(got, str) else 'no bars'}")
    return PRODUCED if not before or pd.Timestamp(after) > pd.Timestamp(before) else _nothing(f"no bar after {before}")


def _m1_copy(r: Result) -> Output:
    """The month files are rewritten from the store every night, so their row count proves nothing: the output is a
    captured session day (`capture_ok`; its own judge knows the closed days)."""
    return PRODUCED if r.get("capture_ok") is True else _nothing(str(r.get("capture") or "no capture read"),
                                                                 REFERENCE_ACCOUNT)


def _outbox(r: Result) -> Output:
    got = r.get("outbox")
    if got == "empty":
        return _idle("the outbox is empty")
    return PRODUCED if got == "cleared" else _nothing(f"outbox {got}")


def _drift(r: Result) -> Output:
    if r.get("errors"):
        return _nothing(f"errors for {', '.join(sorted(map(str, r['errors'])))}")
    return counts("agents", "self_retrain", zero="no champion or self-retrain model to watch")(r)


def _monthly(r: Result) -> Output:
    return _nothing(f"{r.get('month')} not built: {r['error']}") if r.get("error") else has("month")(r)


class OutputRule(FrozenRecord):
    read: Callable[[Result], Output]
    days: int                            # health WARNs once a stretch without output is this old
    market_days: bool = False            # its output is a trading day's: a run for a closed day is idle
    other_slot: str | None = None        # the job that does this one's work when this slot finds the market open


DAILY, WEEKDAYS, WEEKLY = 3, 5, 14       # three nights; three weeknights over a weekend; the third weekly run

RULES: dict[str, OutputRule] = {
    # its cost tables; the exploration learner inside it is retired (ruling 2026-12-15) and judged by nothing here
    "nightly_costs": OutputRule(read=per_account(counts("ticks_last_day"), pick=lambda k, v: "ticks" in v), days=WEEKDAYS,
                                market_days=True),
    "cost_refresh_check": OutputRule(read=_cost_refresh, days=WEEKDAYS),
    "saturday_retrain": OutputRule(read=_saturday, days=WEEKLY),
    "calendar_archive": OutputRule(read=counts("events_current"), days=DAILY),
    "calendar_archive_sunday": OutputRule(read=counts("events_current"), days=WEEKLY),
    "drift_watch": OutputRule(read=_drift, days=DAILY),
    "feed_reconcile": OutputRule(read=per_account(counts("broker_minutes")), days=WEEKDAYS, market_days=True),
    "broker_m1_copy": OutputRule(read=_m1_copy, days=WEEKDAYS),
    "broker_ledger": OutputRule(read=per_account(has("status")), days=DAILY),
    "backup": OutputRule(read=has("snapshot"), days=DAILY),
    "restore_drill": OutputRule(read=counts("files"), days=WEEKLY),
    # gold's record per account; the other instruments (`<account>:<symbol>`) are pulled at the weekend only and are
    # judged by health ticks:<account>
    "tick_record": OutputRule(read=per_account(_ticks, pick=lambda k, v: ":" not in k), days=DAILY,
                              other_slot="tick_record_winter"),
    "tick_record_winter": OutputRule(read=per_account(_ticks, pick=lambda k, v: ":" not in k), days=DAILY,
                                     other_slot="tick_record"),
    "limits_job": OutputRule(read=per_account(has("limits"), none="no account is adaptive (ADR 0031 parked)"),
                             days=DAILY),
    "daily_review": OutputRule(read=has("day"), days=DAILY),
    "loop_check": OutputRule(read=has("status"), days=DAILY),
    "findings_check": OutputRule(read=counts("findings"), days=DAILY),
    "registry_outbox": OutputRule(read=_outbox, days=DAILY),
    "har_days": OutputRule(read=lambda r: _idle("research.har_abstention.enabled is false") if r.get("status") == "off"
                           else has("for_day")(r), days=DAILY),
    "har_days_retry": OutputRule(read=lambda r: _idle("research.har_abstention.enabled is false")
                                 if r.get("status") == "off" else has("for_day")(r), days=DAILY),
    "journal_compact": OutputRule(read=lambda r: counts("partitions", zero="no closed partition to compact")(r)
                                  if not r.get("deferred") or _n(r.get("partitions")) else
                                  _nothing(f"0 partitions, {r['deferred']} deferred"), days=DAILY),
    "arm_lifecycle": OutputRule(read=counts("arms", zero="no decided arm to read"), days=DAILY),
    "monthly_review": OutputRule(read=_monthly, days=DAILY),
    "swap_reconcile": OutputRule(read=counts("reconciled", zero="no closed weekend crypto hold to reconcile"),
                                 days=DAILY),
    "news_coverage": OutputRule(read=counts("rows_last_day"), days=DAILY),
}


def read(job: str, result: Result | None, slot: pd.Timestamp) -> Output | None:
    """The verdict on one result of `job` for `slot`; None for a job without a rule. Never raises: a result that
    cannot be read is `nothing`."""
    rule = RULES.get(job)
    if rule is None:
        return None
    r = dict(result or {})
    try:
        out = _skip(r) or rule.read(r)
    except Exception as exc:              # noqa: BLE001 - an unreadable result shows no output
        out = _nothing(f"result not understood ({type(exc).__name__})")
    day = slot.tz_convert("UTC").date()
    if out.state == "nothing" and rule.market_days and market_closed(day):
        return _idle(f"market closed {day:%Y-%m-%d}: {out.why}", blocked=True)
    return out


def judge(job: str, result: Result | None, previous: OutputMark | None, now: pd.Timestamp,
          slot: pd.Timestamp) -> OutputMark | None:
    """`read` with the stretch: the mark of the run that finished at `now`, after the run marked `previous`."""
    out = read(job, result, slot)
    if out is None:
        return None
    since = previous.since if previous is not None else None
    if out.state == "produced" or out.state == "idle" and not out.blocked:
        since = None
    elif out.state == "nothing" and since is None:
        since = now
    return OutputMark(state=out.state, why=out.why, accounts=out.accounts, since=since)


def mark_of(state: Any) -> OutputMark | None:
    """The mark in a job's status document; None for a run before the marks (never judged) or an unreadable one."""
    raw = state.get("output") if isinstance(state, Mapping) else None
    try:
        return load_record(OutputMark, dict(raw), source="scheduler.output") if isinstance(raw, Mapping) else None
    except ValueError:
        return None


def _days(mark: OutputMark | None, now: pd.Timestamp) -> float:
    return 0.0 if mark is None or mark.state != "nothing" or mark.since is None else (now - mark.since) / pd.Timedelta(days=1)


def line(job: str, jobs: Mapping[str, Any], now: pd.Timestamp, reclaimed: Collection[str] = ()) -> tuple[bool, str] | None:
    """(overdue, what health adds to `job:<name>`) from the scheduler's status; None when the last run produced or is
    not judged. `reclaimed`: the accounts whose MT5 box health reports as gone."""
    mark, rule = mark_of(jobs.get(job)), RULES.get(job)
    if mark is None or rule is None or mark.state == "produced":
        return None
    if mark.state == "idle":
        return False, f"idle: {mark.why}"
    if mark.accounts and set(mark.accounts) <= set(reclaimed):
        return False, f"idle: no broker box for {', '.join(mark.accounts)} (reclaimed)"
    since = f" since {mark.since:%Y-%m-%d %H:%M} UTC" if mark.since is not None else ""
    if _days(mark, now) < rule.days:
        return False, f"no output{since} ({mark.why}); WARN after {rule.days} days"
    other = rule.other_slot
    if other is not None and mark_of(jobs.get(other)) is not None \
            and _days(mark_of(jobs.get(other)), now) < RULES[other].days:
        return False, f"idle: {other} does this work ({mark.why})"
    return True, f"produced nothing{since} (limit {rule.days} days): {mark.why}"


__all__ = ["IDLE_SKIPS", "RULES", "Output", "OutputMark", "OutputRule", "judge", "line", "mark_of", "read"]
