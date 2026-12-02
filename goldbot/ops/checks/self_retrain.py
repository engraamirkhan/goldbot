"""The self-retrain health check (owner 2026-11-24; goldbot/research/self_retrain.py).

  self_retrain   WARN when the weekly retrain is switched off, has not run for more than 8 days, its newest run failed,
                 or it trained on 0 labels with features ("learning must never be silently off": memory
                 learning-never-silently-off, verify-learning-outputs). Also WARN, judged by output (S5, plan
                 2026-11-25 W1-C; `extra_warnings`): the newest run started more than its max_late_hours after its
                 slot (11-24: 40.9 h late against 6 h, reported ok) and is still recent (LATE_WARN_FOR: a late run
                 is news for a day, after that the WARN read as "self_retrain stopped", SRE 11-27), it trained on under MIN_LABEL_USE of its labels
                 (11-20: 812 of 9,289; since 2026-11-29 of its ADMISSIBLE labels when the run recorded them: rows
                 decided before the spec's NOMINAL_FROM can never carry a point-in-time snapshot, prereg amendment
                 2026-11-25 section 6, so they are reported with the raw share in every reason, not counted as a
                 plumbing loss; ADR 0112), a broker had 0 labels in a run row that is not a skip (a broker with no
                 horizon-complete gold candidate by the cutoff is recorded as a SKIP, "no labels", prereg section 3
                 note 2026-12-02: named in the reason, raising neither this nor the 0-served WARN; one with such
                 candidates and 0 r2 labels is a failed row of its own status, labels_missing, "run failed"; a failed
                 row has no counts and never reads "0 labels" here, diagnostics 2026-12-02; a run in which every broker skipped still
                 WARNs on 0 labels; label coverage of the horizon-complete candidates is reported, never judged), or
                 a broker has 0 served models (per
                 broker, ADR 0111 / quant C3 on #536: no filter that `shadow_scoring.gating_models` accepts on a
                 gate-eligible arm of a model_gate account, `shadow_scoring.gate_eligible_arms`; nothing it learnt
                 reaches a decision there; ACTIVE is the promotion, not what serves). WARN only, never FAIL: an
                 honest gate that activates nothing must not be pushed
                 to loosen (statistical gates are not limits); a run that stops altogether FAILs through
                 learning:self_retrain. The reason names the run it comes from; these WARNs are expected until the
                 label unlock (#451, plan W1-D) and sr-v3 (W3-2) land. Otherwise ok, with the label, feature, arm, weight and active-model counts.
                 While the job is on, every reason leads with "next slot <slot> UTC" (computed from scheduler.self_retrain), so
                 a WARN about an old run is never read as a stopped job. ADR 0116 (quant C1 on 023727d2): WARN
                 for a broker with exploration_obs rows in the newest run's week but no row in it, unless it is in
                 research.self_retrain.retired_brokers (`unrun_brokers`: dropped, not retired).

Present once the job has stored a run, or whenever the job is switched off; before the first run, job:self_retrain
(the scheduler's check, `run_if_never_run`) says whether the job ran. Reads aux.db read-only. No order path.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

import pandas as pd

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "self_retrain"
MIN_LABEL_USE = 0.5     # SRE plan item 1: "labels-used/labels-available is under 50%" warns
LATE_WARN_FOR = pd.Timedelta(days=1)   # SRE 11-27: a late start WARNs only while the run is this recent


def _brain(ctx: HealthContext) -> bool:
    """Only where the exploration store lives (aux.db) and settings loaded."""
    from goldbot.db.connection import db_path
    return ctx.settings is not None and db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=162, when=_brain)
def check_self_retrain(ctx: HealthContext) -> Check | None:
    """WARN on an off, missed, failed or empty weekly self-retrain (module docstring)."""
    from goldbot.db.connection import db_path
    from goldbot.research import self_retrain as sr
    assert ctx.settings is not None
    enabled = ctx.settings.research.self_retrain.enabled
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            runs = sr.latest_runs(con)
            served = served_by_broker(con)
            unrun = unrun_brokers(con, runs, retired=ctx.settings.research.self_retrain.retired_brokers)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read self_retrain_runs: {type(exc).__name__}")
    if enabled and not runs:
        return None
    for r in runs:
        r["n_served"] = None if served is None else served.get(str(r["broker"]), 0)
    status, reason = sr.health(runs, ctx.now, enabled=enabled)
    sch = getattr(ctx.settings.scheduler, "self_retrain", None)
    head = ""
    if enabled and sch is not None:
        from goldbot.ops.scheduler import schedule_of
        head = f"next slot {schedule_of(sch).next_slot(ctx.now):%Y-%m-%d %H:%M} UTC; "
    extra = (extra_warnings(runs, max_late_h=float(sch.max_late_hours) if sch is not None else 6.0, now=ctx.now)
             if enabled else [])
    if enabled:                    # quant C1 on 023727d2 (ADR 0116): a broker dropped without a retirement record
        extra += [f"{b}: rows in exploration_obs this week but no run row (dropped from self-retrain; not in "
                  "research.self_retrain.retired_brokers, ADR 0116)" for b in unrun]
    use = label_use(runs) if enabled else ""      # ADR 0112 decision 2: both branches (quant C3 on #533)
    if extra:          # dated (SRE review of #456 M4): the run they come from, so a stale WARN reads as one
        run = pd.Timestamp(max(int(r["run_ns"]) for r in runs), unit="ns", tz="UTC")
        return Check(name=NAME, status="warn",
                     reason=(head + f"run of {run:%Y-%m-%d}: " + "; ".join(extra) + f"; {reason}"
                             + (f"; {use}" if use else ""))[:1200])
    return Check(name=NAME, status="ok" if status == "ok" else "warn",
                 reason=(head + reason + (f"; {use}" if use else ""))[:1200])


def unrun_brokers(con: sqlite3.Connection, runs: Sequence[Mapping[str, Any]], *, retired: Collection[str]
                  ) -> list[str]:
    """Brokers with exploration_obs rows decided in the newest run's week (from its slot minus 7 days) that have no
    row in that run and are not retired by a decision record (research.self_retrain.retired_brokers, ADR 0116): the
    run dropped them (exploration off on every account of theirs?) and learning there stopped silently. [] before
    any run or before the table exists."""
    if not runs or con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'exploration_obs'"
                               ).fetchone() is None:
        return []
    since = max(int(r["slot_ns"]) for r in runs) - pd.Timedelta(days=7).value
    seen = {str(b) for (b,) in con.execute("SELECT DISTINCT broker FROM exploration_obs WHERE broker IS NOT NULL "
                                           "AND decision_ns >= ?", (since,))}
    return sorted(seen - {str(r["broker"]) for r in runs} - set(retired))


def _counts(run: Mapping[str, Any]) -> Mapping[str, Any]:
    try:
        d = json.loads(str(run.get("detail") or "{}"))
    except ValueError:
        return {}
    c = d.get("counts") if isinstance(d, dict) else None
    return c if isinstance(c, dict) else {}


class _Use(NamedTuple):
    broker: str
    labels: int
    used: int
    base: int              # admissible labels when the run recorded them, else all labels (a run before the split)
    admissible: bool
    pre: int               # decided before the spec's point-in-time floor
    strategy_used: int | None
    strategy_base: int | None


def _broker_use(run: Mapping[str, Any]) -> _Use:
    """One broker's label use (coverage 2026-11-29, ADR 0112; per broker, quant C2 on #533: one broker never masks
    another). Strategy rows separately (quant C6): they are what the per-arm filter trains on."""
    c = _counts(run)
    labels, used = int(run.get("n_labels") or 0), int(run.get("n_with_features") or 0)
    adm = "admissible" in c
    s_used, s_base = c.get("strategy_with_features"), c.get("strategy_admissible")
    return _Use(str(run.get("broker")), labels, used, int(c["admissible"] or 0) if adm else labels, adm,
                int(c.get("pre_nominal_from") or 0),
                None if s_used is None else int(s_used), None if s_base is None else int(s_base))


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f} %" if b else "-"


def label_use(runs: Sequence[Mapping[str, Any]]) -> str:
    """Each broker's label use for the reason: of its admissible labels, of its strategy rows, then of all labels with
    the rows the spec's point-in-time floor excludes (reported every run, never hidden; ADR 0112 decision 2)."""
    parts: list[str] = []
    for r in runs:
        if r.get("status") == "skipped":          # brain 2026-11-29: no labels is a skip, not a 0 % label use
            parts.append(f"{r['broker']}: skipped ({r.get('skip') or 'no labels'})")
            continue
        if r.get("status") not in (None, "ok"):   # a failed row has no counts: never "trained on 0 of 0"
            parts.append(f"{r['broker']}: run failed ({r.get('status')})")
            continue
        u = _broker_use(r)
        raw = f"{u.used} of {u.labels} labels ({_pct(u.used, u.labels)})"
        if not u.admissible:
            parts.append(f"{u.broker}: trained on {raw}")
            continue
        strat = ("" if u.strategy_base is None or u.strategy_used is None else
                 f"; strategy rows {u.strategy_used} of {u.strategy_base} admissible "
                 f"({_pct(u.strategy_used, u.strategy_base)})")
        parts.append(f"{u.broker}: trained on {u.used} of {u.base} admissible labels ({_pct(u.used, u.base)}){strat}; "
                     f"{raw}; {u.pre} decided before the spec's point-in-time floor (no write-stamped snapshot can "
                     f"exist for them)")
        cov = _counts(r).get("label_coverage")        # quant review of df017896: reported only, no threshold
        if cov is not None:
            parts[-1] += f"; label coverage {100 * float(cov):.1f} % of its horizon-complete candidates"
    return "; ".join(parts)


def extra_warnings(runs: Sequence[Mapping[str, Any]], *, max_late_h: float, now: pd.Timestamp) -> list[str]:
    """The output rules of the newest run (module docstring), each a short reason; [] when none applies. The late
    start counts only while the newest run is within LATE_WARN_FOR of `now`."""
    if not runs:
        return []
    out: list[str] = []
    late_h = max((int(r["run_ns"]) - int(r["slot_ns"])) / 3.6e12 for r in runs)
    recent = int(now.value) - max(int(r["run_ns"]) for r in runs) <= LATE_WARN_FOR.value
    if recent and late_h > max_late_h:
        out.append(f"newest run started {late_h:.1f} h late (> {max_late_h:g} h)")
    for u in (_broker_use(r) for r in runs):     # per broker (quant C2 on #533)
        kind = "admissible labels" if u.admissible else "labels"
        if u.admissible and u.base == 0 and u.labels > 0:        # quant C1 on #533: never silent
            out.append(f"{u.broker}: 0 admissible labels of {u.labels} (all decided before the spec's point-in-time "
                       f"floor)")
        elif u.base and u.used / u.base < MIN_LABEL_USE:
            out.append(f"{u.broker}: trained on {u.used} of {u.base} {kind} ({100 * u.used / u.base:.1f} % of "
                       f"{kind}, < {100 * MIN_LABEL_USE:.0f} %)")
    ran = [r for r in runs if r.get("status") != "skipped"]   # a skip (no labels) is no failure: health.reason names it
    # diagnostics 2026-12-02: a failed row has no counts (None) and already reads "run failed": never "0 labels" too
    out += [f"{r['broker']}: 0 labels" for r in ran if r.get("status") == "ok" and not int(r.get("n_labels") or 0)]
    for r in ran:      # per broker (quant C3 / code review LOW on #536: one broker never masks another)
        if "n_served" in r and r["n_served"] is None:
            out.append(f"{r['broker']}: served filters not counted (accounts or arm spec unreadable)")
        elif not int(r.get("n_served", r.get("n_active")) or 0):
            out.append(f"{r['broker']}: 0 served models: nothing it learnt reaches a decision")
    return out


def served_by_broker(con: sqlite3.Connection) -> dict[str, int] | None:
    """Per broker, the filters that can reach a decision (`self_retrain.served_counts` over
    `shadow_scoring.gate_eligible_arms` of config/accounts.yaml); None when the accounts or the arm spec cannot be
    read (the reason then says so, never a silent 0)."""
    from goldbot.engine.shadow_scoring import GATE_SPECS, gate_eligible_arms
    from goldbot.ops.accounts import load_accounts
    from goldbot.research.self_retrain import served_counts
    try:
        accounts = list(load_accounts(logins=False).values())
        eligible = gate_eligible_arms(accounts)
        bound = gate_eligible_arms(accounts, sr_v4_bound=True)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return served_counts(con, eligible=eligible, specs=GATE_SPECS, bound=bound)
