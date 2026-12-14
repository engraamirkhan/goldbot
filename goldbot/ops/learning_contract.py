"""The output contract of every learning job (plan 2026-12-11 "learning-stage replacement" lane 2; ml-proposal
section 5). Design rule: "a result that publishes 0 / writes 0 rows / changes 0 weights, or has any not_started, is
WARN; 3 consecutive WARNs or an empty result is FAIL; a job still scheduled after its spec is closed is FAIL".

Why (brain 2026-12-10): rl_update returned {"published": 0, "rows": 0, "not_started": ["icm:dp_v1_unserved", ...]},
rl_targets left every variant not_activated, rl_shadow wrote 0 rows, and self_retrain served 0 models for weeks, and
the scheduler recorded each run last_ok true. A learning job is judged by what it produced, never by its completion
(S5, memory learning-never-silently-off).

  LEARNING_JOBS   the scheduler jobs under the contract, each with its spec and how its result is measured (`Output`:
                  rows in, weights, published, not_started; None where the job has no such output). A new learning job
                  (the geo-v1 fine-tune) returns the standard keys `rows_in`, `weights_changed`, `published` and
                  `not_started` and is registered here with `standard_output`.
  CLOSED_SPECS    specs closed by a recorded decision. A job of a closed spec in the scheduler is FAIL (`review`) and in
                  goldbot.ops.jobs.JOBS fails the unit suite (`closed_but_scheduled`), so re-scheduling one never ships
                  silently. Its code stays; reopening needs a new card and its own spec id.
  annotate        the scheduler stores each run's `Mark` in the run's result under CONTRACT_KEY: the status, what was
                  zero, the WARN streak and since when (the first run of the streak). The streak lives in the result
                  because the scheduler keeps one state row per job.
  empty results   "an empty result is FAIL" holds for a job whose code always returns output. recalibrate returns {}
                  exactly when no model is champion or challenger (goldbot.ops.jobs.recalibrate), the root cause
                  self_retrain's "0 served" WARN already names, so its {} reads as not_started "no champion/challenger"
                  (`LearningJob.empty`; SRE review 2026-12-11 HIGH 2).
  gated           a job whose card pre-registers a waiting state (`LearningJob.gated`: geo-v1's fine-tune and refit
                  before K is booked, before a champion, before the history read passed) reads ok while its only
                  not_started reasons are gated, the gate shown ("gated until <day>"). Each gate carries the card's
                  deadline (`gated_until`); after it the same result is judged as normal, WARN then FAIL (SRE review
                  2026-12-11 HIGH 1: a pre-registered wait must not FAIL the contract on its third night).
  closed days     a job whose output is the day's trades (`market_days`: nightly_costs' labels) run for a UTC day the
                  gold market was closed (a weekend or a CME metals holiday, early halt included: 24 and 25 Dec) does
                  not count in the streak; its zero is shown with "market closed <day> (not counted)" and the earlier
                  mark is carried (SRE review LOW 5: a quiet Christmas must not FAIL the learner). Errs towards not
                  counting: a real stall FAILs one trading day later at most.
  review          what health (the `learning_jobs` check, its own line so a standing FAIL never masks a later
                  feedback_loop FAIL; the daily loop_check issue) and the findings register (`learning_jobs_produce`)
                  read from the scheduler's status: one `Finding` per learning job whose last result carries a Mark, and
                  one FAIL per scheduled job of a closed spec. A result without a Mark was recorded by a release before
                  the contract and is not judged (SRE review HIGH 2: it would fire on the first health pass after
                  deploy); the job's next run carries one.

Read-only apart from the result annotation: no order path, no setting, no model status.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping
from datetime import date, timedelta
from typing import Any, Literal

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp, load_record
from goldbot.data.cme_holidays import cme_metals_holidays

CONTRACT_KEY = "output_contract"
FAIL_AFTER_WARNS = 3                  # "3 consecutive WARNs ... is FAIL"
Status = Literal["ok", "warn", "fail"]


class Output(FrozenRecord):
    """What one run of a learning job produced; None: the job has no such output (never judged as zero)."""
    rows: int | None = None
    weights: int | None = None
    published: int | None = None
    not_started: tuple[str, ...] = ()

    def zero(self) -> list[str]:
        """What was zero, in a fixed order: the words health and the findings register print."""
        out = [f"{name} 0" for name, v in (("rows", self.rows), ("weights", self.weights),
                                           ("published", self.published)) if v == 0]
        return out + [f"not_started {x}" for x in self.not_started]


class Mark(FrozenRecord):
    """The contract's verdict on one run, stored in its result (CONTRACT_KEY)."""
    status: Status
    zero: list[str]
    streak: int                       # runs in a row with something zero, this one included (0 when ok)
    since: UtcTimestamp | None        # when the first of them finished


class ClosedSpec(FrozenRecord):
    spec: str
    closed: date
    decision: str                     # the document that closed it (path first)


Measure = Callable[[Mapping[str, Any]], Output]


class LearningJob(FrozenRecord):
    spec: str
    measure: Measure
    empty: Output | None = None       # what {} means for a job that returns it legitimately; None: {} is FAIL at once
    market_days: bool = False         # its output is the day's trades: a run for a market-closed day is not counted
    gated: frozenset[str] = frozenset()           # not_started reasons its card pre-registers as waiting, not stalled
    gated_until: dict[str, date | None] = {}      # gate -> the card's deadline (its last ok UTC day); None: none
    terminal: dict[str, int] = {}                 # `<end>:<YYYY-MM-DD>` ends the spec: WARN this many days, then FAIL
    gated_days: dict[str, int] = {}               # `<gate>:<YYYY-MM-DD>` -> ok for this many days after that day

    def ended(self, out: Output, day: date) -> tuple[Status, str] | None:
        """The verdict when every not_started reason of `out` is a terminal end state `<end>:<YYYY-MM-DD>` (SRE
        re-verify S7 N3): WARN up to that day + `terminal[end]` (the time to record the closure in CLOSED_SPECS, whose
        FAIL then takes the jobs out of JOBS), FAIL after it, and FAIL at once for an end without a readable day (no
        deadline can be set). None otherwise (judged as normal)."""
        if not out.not_started:
            return None
        ends: list[date | None] = []
        for r in out.not_started:
            name, _, detail = r.partition(":")
            if name not in self.terminal:
                return None
            try:
                ends.append(date.fromisoformat(detail) + timedelta(days=self.terminal[name]))
            except ValueError:
                ends.append(None)
        if None in ends:
            return "fail", "terminal: the spec is closed by its kill rule, latch day unreadable; record the closure"
        by = min(d for d in ends if d is not None)
        if day <= by:
            return "warn", f"terminal: the spec is closed by its kill rule; record the closure in CLOSED_SPECS by {by}"
        return "fail", f"terminal: the spec is closed by its kill rule; closure not recorded in CLOSED_SPECS by {by}"

    def gate(self, out: Output, day: date) -> str | None:
        """"gated until <deadline>" when every not_started reason of `out` is one of `gated`, by exact name (SRE
        re-verify S6 C1: a gate with a detail appended is not the gate), or a dated wait `<gate>:<YYYY-MM-DD>` of
        `gated_days` (its deadline: that day + the days), and `day` is past none of their deadlines; None otherwise
        (judged as normal)."""
        if not out.not_started:
            return None
        ends: list[date] = []
        for r in out.not_started:
            name, _, detail = r.partition(":")
            if name in self.gated_days:         # a dated wait: ok up to its day + gated_days (S6 C5)
                try:
                    ends.append(date.fromisoformat(detail) + timedelta(days=self.gated_days[name]))
                except ValueError:
                    return None
            elif r in self.gated:
                if (d := self.gated_until.get(r)) is not None:
                    ends.append(d)
            else:
                return None
        if any(day > d for d in ends):
            return None
        return f"gated until {min(ends):%Y-%m-%d}" if ends else "gated"


def _int(v: Any) -> int:
    """A count; 0 for anything else, NaN and infinities included (trading-safety review LOW 3)."""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return 0
    return int(v) if math.isfinite(v) else 0


def _list(v: Any) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list | tuple) else ()


def _map(r: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    v = r.get(key)
    return v if isinstance(v, Mapping) else {}


def standard_output(r: Mapping[str, Any]) -> Output:
    """The standard keys every new learning job returns (ml-proposal section 5.1)."""
    return Output(rows=_int(r.get("rows_in")), weights=_int(r.get("weights_changed")),
                  published=_int(r.get("published")), not_started=_list(r.get("not_started")))


def _rl_update(r: Mapping[str, Any]) -> Output:
    return Output(rows=_int(r.get("rows")), published=_int(r.get("published")), not_started=_list(r.get("not_started")))


def _rl_shadow(r: Mapping[str, Any]) -> Output:
    return Output(rows=_int(r.get("shadow")))


def _rl_targets(r: Mapping[str, Any]) -> Output:
    return Output(rows=sum(_int(v) for v in _map(r, "written").values()),
                  not_started=_list(r.get("pending")) + _list(r.get("not_activated")))


def _self_retrain(r: Mapping[str, Any]) -> Output:
    """Per broker (research/self_retrain.apply): labels in, weights fitted, active (served) models; a broker skipped
    for no labels is not_started. A broker whose read failed carries `error` (feedback_loop's jobs line) and counts
    nothing here."""
    brokers = _map(r, "brokers")
    rows = [o for o in brokers.values() if isinstance(o, Mapping) and not o.get("error")]
    skipped = tuple(f"{b}:{o['skipped']}" for b, o in sorted(brokers.items())
                    if isinstance(o, Mapping) and o.get("skipped"))
    if r.get("enabled") is False:
        skipped += ("self_retrain:switched off",)
    return Output(rows=sum(_int(o.get("labels")) for o in rows), weights=sum(_int(o.get("weights")) for o in rows),
                  published=sum(_int(o.get("active")) for o in rows), not_started=skipped)


def _nightly_learner(r: Mapping[str, Any]) -> Output:
    """nightly_costs' exploration learner (the bandit/broker weights): labels written and brokers with weights."""
    e = _map(r, "exploration")
    return Output(rows=sum(_int(v) for v in _map(e, "labelled").values()),
                  weights=sum(1 for o in _map(e, "brokers").values() if isinstance(o, Mapping) and o.get("weights")))


def _recalibrate(r: Mapping[str, Any]) -> Output:
    done = [o for o in r.values() if isinstance(o, Mapping) and o.get("action") == "recalibrated"]
    return Output(published=len(done))


# the geo-v1 gates (goldbot/ops/geo_jobs.py not_started reasons) and the card's deadline of each
GEO_K_BOOKED_BY = date(2026, 12, 21)
GEO_G3_BY = date(2027, 1, 15)
# shadow_pointer (quant ruling 2026-12-11): a SHADOW waits for its one look (>= 20 session days) and neither job
# touches it until then; the amended G3 wants SHADOW or CHAMPION by GEO_G3_BY and CHAMPION by GEO_CHAMPION_BY, so a
# shadow is a gate up to the latter (a shadow entered in January cannot have had its look by GEO_G3_BY)
GEO_CHAMPION_BY = date(2027, 2, 15)
GEO_FINETUNE_GATES: dict[str, date | None] = {"k_not_booked": GEO_K_BOOKED_BY, "no_champion": GEO_G3_BY,
                                              "shadow_pointer": GEO_CHAMPION_BY}
# the history read's two waits only, by exact name (SRE re-verify S6 C1; goldbot/ops/geo_jobs.py `history_reason`):
# an unreadable ledger, another spec_sha or a FAIL verdict is not a wait and is judged as normal
GEO_REFIT_GATES: dict[str, date | None] = {"k_not_booked": GEO_K_BOOKED_BY,
                                           "history_not_passed:no_completion_row": GEO_G3_BY,
                                           "history_not_passed:not_booked_in_ledger": GEO_G3_BY,
                                           "shadow_pointer": GEO_CHAMPION_BY}
# the kill latch (card section 8; code review S6 C4): procedure-wide and terminal for the spec. `killed:<latch day>`
# is a deliberate end state, not a stalled learner: WARN (never the three-WARN loop) for 7 days from the latch, the
# research-director's time to record the closure in CLOSED_SPECS, then FAIL (SRE re-verify S7 N3); once recorded,
# the closed-spec FAIL in `review` holds until the jobs leave goldbot.ops.jobs.JOBS
GEO_TERMINAL: dict[str, int] = {"killed": 7}
# the pre-registered freeze after two reverts in 7 days (card section 10; code review S6 C5): `weekly_only:<freeze
# day>` waits for the weekly refit, so it is ok for 7 days after the freeze and judged as normal after that
GEO_FINETUNE_DATED: dict[str, int] = {"weekly_only": 7}

LEARNING_JOBS: dict[str, LearningJob] = {
    "nightly_costs": LearningJob(spec="exploration-learner", measure=_nightly_learner, market_days=True),
    "recalibrate": LearningJob(spec="recalibration-p9", measure=_recalibrate,
                               empty=Output(not_started=("no champion/challenger",))),
    "self_retrain": LearningJob(spec="sr-v2", measure=_self_retrain),
    "rl_shadow": LearningJob(spec="rl-v1", measure=_rl_shadow),
    "rl_targets": LearningJob(spec="rl-v1", measure=_rl_targets),
    "rl_update": LearningJob(spec="rl-v1", measure=_rl_update),
    # geo-v1 (card section 10; goldbot/ops/geo_jobs.py): the standard keys. The labeller changes no weights and
    # publishes nothing, so only its rows and not_started are judged; it and the fine-tune follow market days
    "geo_label": LearningJob(spec="geo-v1", market_days=True, measure=lambda r: Output(
        rows=_int(r.get("rows_in")), not_started=_list(r.get("not_started")))),
    # card section 8 dates (SRE review 2026-12-11 HIGH 1): K booked by 2026-12-21; G3, a served model, by 2027-01-15
    "geo_finetune": LearningJob(spec="geo-v1", measure=standard_output, market_days=True,
                                gated=frozenset(GEO_FINETUNE_GATES), gated_until=dict(GEO_FINETUNE_GATES),
                                terminal=GEO_TERMINAL, gated_days=dict(GEO_FINETUNE_DATED)),
    "geo_refit": LearningJob(spec="geo-v1", measure=standard_output,
                             gated=frozenset(GEO_REFIT_GATES), gated_until=dict(GEO_REFIT_GATES),
                             terminal=GEO_TERMINAL),
}

CLOSED_SPECS: dict[str, ClosedSpec] = {
    "rl-v1": ClosedSpec(spec="rl-v1", closed=date(2026, 12, 5),
                        decision="docs/research/prereg-2026-11-30-rl-v1.md (closed by dependency, K 0; H-112)"),
    # prereg section 5 "Continue / stop": ABSTAIN -> no serving; the spec closes with K booked. Its jobs left JOBS and
    # the scheduler settings 2026-12-14; the code, aux tables and labels stay for audit
    "geo-v1": ClosedSpec(spec="geo-v1", closed=date(2026, 12, 12),
                         decision="docs/research/prereg-2026-12-11-geo-v1.md (section 5: history read ABSTAIN, keep "
                                  "share 0.0, read_key 8ef570a0ee5e; K booked, row 3472)"),
}


def _previous(previous: Mapping[str, Any] | None) -> Mark | None:
    raw = previous.get(CONTRACT_KEY) if isinstance(previous, Mapping) else None
    try:
        return load_record(Mark, dict(raw), source=CONTRACT_KEY) if isinstance(raw, Mapping) else None
    except ValueError:
        return None


def market_closed(day: date) -> bool:
    """The gold market was closed on UTC `day`, or halted early: a weekend or a CME metals holiday (module docstring
    "closed days")."""
    return day.weekday() >= 5 or day in cme_metals_holidays(day.year)


def judge(job: str, result: Mapping[str, Any] | None, previous: Mapping[str, Any] | None,
          now: pd.Timestamp, slot: pd.Timestamp | None = None) -> Mark | None:
    """The contract's verdict on `job`'s run for `slot` (default: `now`) that returned `result` and finished at `now`,
    after the run whose result was `previous` (its Mark carries the streak). None for a job outside the contract."""
    spec = LEARNING_JOBS.get(job)
    if spec is None:
        return None
    body = {k: v for k, v in (result or {}).items() if k != CONTRACT_KEY}
    empty = not body and spec.empty is None
    out = None if empty else spec.measure(body) if body else spec.empty or Output()
    zero = ["empty result"] if out is None else out.zero()
    if not zero:
        return Mark(status="ok", zero=[], streak=0, since=None)
    before = _previous(previous)
    day = (slot if slot is not None else now).tz_convert("UTC").date()
    if out is not None and (gate := spec.gate(out, day)) is not None:
        return Mark(status="ok", zero=[*zero, gate], streak=0, since=None)
    if out is not None and (end := spec.ended(out, day)) is not None:
        # a deliberate end state (geo-v1's kill latch; code review S6 C4, SRE re-verify S7 N3): no three-WARN loop,
        # WARN until the closure's deadline, then FAIL
        return Mark(status=end[0], zero=[*zero, end[1]], streak=1, since=now)
    if not empty and spec.market_days and market_closed(day):
        zero = [*zero, f"market closed {day:%Y-%m-%d} (not counted)"]
        if before is None or before.status == "ok":
            return Mark(status="ok", zero=zero, streak=0, since=None)
        return Mark(status=before.status, zero=zero, streak=before.streak, since=before.since)
    going = before is not None and before.status != "ok" and before.since is not None
    streak = before.streak + 1 if going and before is not None else 1
    since = before.since if going and before is not None else now
    status: Status = "fail" if empty or streak >= FAIL_AFTER_WARNS else "warn"
    return Mark(status=status, zero=zero, streak=streak, since=since)


def annotate(job: str, result: dict[str, Any] | None, previous: Mapping[str, Any] | None,
             now: pd.Timestamp, slot: pd.Timestamp | None = None) -> dict[str, Any] | None:
    """`result` with the run's Mark under CONTRACT_KEY (the scheduler's run record); unchanged outside the contract."""
    mark = judge(job, result, previous, now, slot)
    if mark is None:
        return result
    return {**(result or {}), CONTRACT_KEY: mark.model_dump(mode="json")}


def closed_but_scheduled(jobs: Collection[str]) -> list[str]:
    """The scheduled jobs (names) whose spec is closed."""
    return sorted(j for j in jobs if j in LEARNING_JOBS and LEARNING_JOBS[j].spec in CLOSED_SPECS)


class Finding(FrozenRecord):
    job: str
    status: Status
    reason: str


def _reason(job: str, mark: Mark) -> str:
    if mark.status == "ok":
        return f"{job}: {', '.join(mark.zero)}" if mark.zero else f"{job}: produced"
    since = f" since {mark.since:%Y-%m-%d %H:%M} UTC" if mark.since is not None else ""
    runs = f" ({mark.streak} runs in a row)" if mark.streak > 1 else ""
    return f"{job}: {', '.join(mark.zero)}{since}{runs}"


def review(jobs: Mapping[str, Any]) -> list[Finding]:
    """Every learning job in the scheduler's status (`jobs`: name -> state) by the Mark its last run stored (a result
    without one predates the contract and is not judged), plus a FAIL for each job of a closed spec. Sorted by job
    name."""
    out: list[Finding] = []
    for name in sorted(jobs):
        state = jobs[name]
        if name not in LEARNING_JOBS or not isinstance(state, Mapping):
            continue
        spec = LEARNING_JOBS[name].spec
        if spec in CLOSED_SPECS:
            c = CLOSED_SPECS[spec]
            out.append(Finding(job=name, status="fail", reason=(
                f"{name}: still scheduled though its spec {spec} closed {c.closed:%Y-%m-%d} ({c.decision}); remove it "
                "from goldbot.ops.jobs.JOBS")))
            continue
        result = state.get("last_result")
        mark = _previous(result) if isinstance(result, Mapping) else None
        if mark is not None:                          # never ran (job:<name>) or ran before the contract: not judged
            out.append(Finding(job=name, status=mark.status, reason=_reason(name, mark)))
    return out
