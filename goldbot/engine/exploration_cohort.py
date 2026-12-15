"""The demo learning cohort in the engine (ADR 0095; docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md).

Owner 2026-11-24, "it is quite concerning that it is not trading at all"; team decision (PD + research director + CFO):
the retired arms the self-retrain judges "send REAL DEMO ORDERS again on icm-probe only, 0.01 lot, as a capped
learning cohort, while their controls stay replay_only". The account names its cohort (accounts.yaml
`exploration.cohort`, `ops.accounts.LearningCohort`, refused at load off a demo probe_only account and for an arm that
is a control or not at the minimum lot). In the engine:

* At the start (`start`) a named arm joins only when it is configured here, its frozen row is retired
  (`retired_day`: the cohort is for retired arms; their retirement stands for promotion and learning weights), it
  is gold, not a control (role control or a control_share), in `control_mode: broker` (a replay_only row is
  structurally unable to send and stays so), not hash-refused, invalid or on a dark or 1d/1w timeframe, and today is
  inside since..until. A member is taken out of `retired` and of the unqualified refusals (journalled
  `exploration_arm_cohort` with the rule); a named arm that does not join stays retired (journalled
  `exploration_arm_cohort_refused` with why).
* The cohort's own caps replace the evidence stops the arms were retired by: for a member the engine applies no
  daily-review retirement (`refresh_retired`), cost-read completion (`refresh_cost_reads`), H-81 cost or edge-cap
  suspension (`cost_suspended`) and no learning-class start or read (`exploration_learning`). Every other cap binds as
  for any arm: the RiskGate, the per-trade cap, the exploration budget, the daily entry budget, slots, the global and
  margin caps, the account's daily and weekly limits.
* Every named arm that may record (not hash-refused, invalid, dark or 1d/1w) is in `Exploration.recording`
  (quant C1): a member that is stopped, or a named arm refused only by the date window, records replay-only as it did
  before the cohort, so the self-retrain's candidate rows never stop.
* Once a minute, again whenever a member's position leaves the book and whenever the unrecorded closes change
  (`refresh`), this account's ledger is read (`read`) over every arm the cohort names, admitted or not (`named`: a
  member moved to replay_only mid-week keeps its fills in the week): each one's net P&L over the fills sent since
  `since`, and the cohort's net P&L over the fills sent since `since` and closed since this ISO week's Monday 00:00 UTC (by exit,
  trading-safety L2). A close without a readable P&L counts as a loss at its stop plus its round trip, never as 0; a
  close whose record is not written yet (`exploration.pending_charges`, shared with `realised`) counts the same way
  until it lands (trading-safety M1), and a given-up close of unknown arm fails the read closed. A member whose loss
  reaches `arm_loss_cap_gbp` retires for good (`exploration_arm_cohort_loss_cap`); past `until` every member retires
  (`exploration_arm_cohort_expired`). A week loss at `week_loss_cap_gbp` holds every member until next Monday
  (journalled `exploration_cohort_week_cap` once a week; the next week's read starts from 0).
* On a demo account without limits (ADR 0097) the weekly cap holds nobody but is judged in shadow
  (`exploration_cohort_week_cap_shadow`, once per ISO week), and prereg-amendment-2026-11-26-cohort-unlimited.md
  binds: "The cohort ends early if that shadow cap is reached 3 consecutive weeks." The shadow weeks are read from the
  account's decisions journal (`shadow_weeks`, once per start), so a restart keeps the count; once 3 ISO weeks in a
  row reached it every member stops for good (`exploration_cohort_shadow_end`) and records replay-only, as at `until`.
  Until the journal has been read no member sends (`cohort_shadow_unread`, fail closed; journalled once as
  `exploration_cohort_shadow_unread` until a read succeeds).
* At the send (`send_refusal`, in `exploration._send`): nothing until a read has succeeded (`cohort_unread`, fail
  closed); at most `max_open_per_arm` open per member (`cohort_max_open`); at most `max_per_day` / `max_per_hour`
  cohort fills (`cohort_daily_entries`, `cohort_hourly_entries`; trading-safety M2: the account's hour stays open for
  GD1P); the member's loss + its open risk at its stops + the new trade's loss and round trip must stay below its cap
  (`cohort_loss_cap`), and the week's loss + every named arm's open risk + the new trade's below the weekly cap
  (`cohort_week_cap`); both again on the loss at the RiskGate's stop (`rooms`).
* Only the daily review's evidence stops are waived for a member (`evidence_stop`); any other aux.db retirement (the
  arm lifecycle's, a future writer's) is honoured (trading-safety L3).
* The fills carry `evidence_class` "learning_cohort" (never "qualified"): demo learning evidence, never a
  qualification and never in a family ranking.

Entries only: nothing here touches an open position, a stop, a target or an exit.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

import pandas as pd

from goldbot.instruments import GOLD

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration, PendingCharge
    from goldbot.engine.runner import Engine
    from goldbot.ops.accounts import LearningCohort

log = logging.getLogger(__name__)

COHORT_RULE = "demo learning cohort (prereg-amendment-2026-11-24-demo-learning-cohort.md, ADR 0095)"
EVIDENCE_CLASS = "learning_cohort"
ADMITTED = "exploration_arm_cohort"
REFUSED = "exploration_arm_cohort_refused"
LOSS_CAP = "exploration_arm_cohort_loss_cap"
EXPIRED = "exploration_arm_cohort_expired"
WEEK_CAP = "exploration_cohort_week_cap"
WEEK_CAP_SHADOW = "exploration_cohort_week_cap_shadow"   # ADR 0097: the weekly cap judged in shadow (quant F4)
UNREAD = "exploration_cohort_unread"
SHADOW_END = "exploration_cohort_shadow_end"        # the shadow cap reached SHADOW_END_WEEKS ISO weeks in a row
SHADOW_UNREAD = "exploration_cohort_shadow_unread"  # the journal's shadow weeks could not be read: members refused
SHADOW_END_WEEKS = 3                                # prereg-amendment-2026-11-26-cohort-unlimited.md
SHADOW_RULE = "prereg-amendment-2026-11-26-cohort-unlimited.md: the cohort ends early if the shadow weekly cap is " \
    "reached 3 consecutive weeks"
# the journal columns the shadow read needs, cast as the whole table types them (Store.read folder_only)
SHADOW_COLUMNS: dict[str, str | None] = {"ts_utc": None, "action": "VARCHAR", "detail": "VARCHAR"}


def members(ex: Any) -> frozenset[str]:
    """The arms admitted to the cohort at the start (empty for an engine without one, or a stand-in state)."""
    return getattr(ex, "cohort", frozenset())


def named(ex: Any) -> frozenset[str]:
    """Every arm the account's cohort names (accounts.yaml `exploration.cohort.arms`), admitted at this start or not,
    with the admitted members. COHORT-WEEK-READ-RETIRED-MEMBERS (trading-safety 2026-12-08): "the week read and the
    open-risk sum iterate every arm named in the cohort, not only admitted members", so the fills and open positions of
    a member moved to replay_only mid-week (it no longer joins at the next start) still count toward the ISO week and
    the shadow cap's "3 consecutive weeks" rule never fires late. Only the ledger of this account is read."""
    cfg = getattr(ex, "cfg", None)
    cohort = getattr(cfg, "cohort", None)
    return members(ex) | (frozenset(cohort.arms) if cohort is not None else frozenset())


def week_start(now: pd.Timestamp) -> pd.Timestamp:
    """Monday 00:00 UTC of `now`'s ISO week: the weekly cap's read starts here."""
    day = pd.Timestamp(now).tz_convert("UTC").normalize()
    return day - pd.Timedelta(days=day.weekday())


def evidence_stop(rule: str) -> bool:
    """Whether an aux.db `exploration_arm_status` retirement is one of the daily review's evidence stops (its H-61,
    family, futility, cost, follow and edge-cap rules: `research.daily_review`), the stops a member's cohort caps
    replace. Anything else is honoured for a member too (trading-safety L3)."""
    from goldbot.research import daily_review as dr
    return rule in {*dr.RULES.values(), dr.FOLLOW_RULE, dr.COST_RULE, dr.CONTROL_COST_RULE, dr.EDGE_CAP_RULE}


def window_refusal(cohort: LearningCohort, today: pd.Timestamp) -> str | None:
    """Why the cohort's date window refuses a start on `today`, None inside since..until."""
    if today < pd.Timestamp(cohort.since, tz="UTC"):
        return f"the cohort starts on {cohort.since}"
    if today > pd.Timestamp(cohort.until, tz="UTC"):
        return f"the cohort ended after {cohort.until}"
    return None


def refusal(eng: Engine, ex: Exploration, arm: Arm, cohort: LearningCohort, today: pd.Timestamp) -> str | None:
    """Why a named arm may not join the cohort at this start, None when it may (the module docstring's rule)."""
    from goldbot.engine.long_bars import LONG_TFS
    cfg = ex.cfg
    if eng.cfg.mode != "demo" or not eng.cfg.probe_only:
        return "not a demo probe_only account"
    if why := cfg.demoted.get(arm.arm_id):
        # EVIDENCE-AT-LOAD (Z5P, Z10D, S1B and Z1P sent as members with no pass): the cohort lifts a retirement and an
        # unqualified refusal, never a load demotion
        return f"demoted at load ({why})"
    if not arm.spec.retired:
        return "its frozen row is not retired (the cohort is for retired arms)"
    if arm.instrument != GOLD:
        return "not a gold arm"
    if arm.spec.role == "control" or arm.control_share is not None:
        return "a control (controls stay replay_only)"
    if arm.spec.control_mode != "broker":
        return f"control_mode {arm.spec.control_mode} (never sends)"
    if arm.adds or arm.unit_lots is not None:
        return "not at the minimum lot"
    if arm.arm_id in cfg.hash_refused or arm.arm_id in cfg.invalid:
        return "its row is hash-refused or invalid"
    if arm.tf not in set(eng.cfg.timeframes_live) or arm.tf in LONG_TFS:
        return f"timeframe {arm.tf} is dark or 1d/1w"
    return window_refusal(cohort, today)


def start(eng: Engine, ex: Exploration) -> None:
    """At the engine's start, after the spec retirements, the unqualified refusals and the dark timeframes: the named
    arms that may join leave `retired` and the unqualified refusals; each is journalled, joined or refused."""
    cohort = ex.cfg.cohort
    if cohort is None:
        return
    today = _today(eng)
    joined: set[str] = set()
    for arm_id in sorted(cohort.arms):
        arm = ex.arms.get(arm_id)
        why = "not configured on this account (or blocked in the spec)" if arm is None else \
            refusal(eng, ex, arm, cohort, today)
        if why is not None:
            log.warning("cohort arm %s refused: %s", arm_id, why)
            eng.decisions.append({"ts": time.time(), "agent": "explore:" + arm_id, "action": REFUSED, "arm": arm_id,
                                  "why": why, "rule": COHORT_RULE})
            continue
        joined.add(arm_id)
        log.warning("exploration arm %s sends demo orders as a member of the learning cohort (%s)", arm_id,
                    COHORT_RULE)
        eng.decisions.append({"ts": time.time(), "agent": "explore:" + arm_id, "action": ADMITTED, "arm": arm_id,
                              "rule": COHORT_RULE, "since": cohort.since, "until": cohort.until,
                              "arm_loss_cap": cohort.arm_loss_cap_gbp, "week_loss_cap": cohort.week_loss_cap_gbp,
                              "max_open": cohort.max_open_per_arm})
    ex.cohort = frozenset(joined)
    ex.retired = ex.retired - ex.cohort
    for a in joined:
        ex.unqualified.pop(a, None)


def _today(eng: Engine) -> pd.Timestamp:
    """The engine clock's UTC day at the start (`Engine.clock`, the host clock)."""
    return pd.Timestamp(eng.clock()).tz_convert("UTC").normalize()


class CohortRead(NamedTuple):
    loss: dict[str, float]      # member -> its net loss since `since` (>= 0)
    week_pnl: float             # the cohort's net P&L since this week's Monday 00:00 UTC (and since `since`)
    fills: int                  # closed fills read this week


def read(conn: Any, cohort: LearningCohort, arms: Collection[str], now: pd.Timestamp,
         caps: Mapping[str, float], accounts: Collection[str] | None = None,
         pending: Collection[PendingCharge] = ()) -> CohortRead:
    """The cohort's ledger read at `now`: every filled close of `arms` sent on or after `since`, per arm in all and,
    for the week, those closed since this week's Monday 00:00 UTC (by exit, trading-safety L2). A close without a
    readable P&L is a loss at its stop plus its round trip (`caps`: its per-trade cap when its stop loss was not
    recorded). `pending`: the unrecorded closes (`exploration.pending_charges`), each charged at its loss by its close
    time (trading-safety M1). `accounts`: only these accounts' rows (None: every account in the ledger)."""
    from goldbot.engine.exploration import LEDGER, _ns
    since = pd.Timestamp(cohort.since, tz="UTC")
    week = max(week_start(now), since)
    loss: dict[str, float] = {}
    week_pnl, fills = 0.0, 0
    for a in sorted(arms):
        cap = float(caps.get(a, max(caps.values(), default=0.0)))
        pnl = 0.0
        for t in LEDGER.select(conn, "arm_id = ? AND closed = 1 AND ts_ns >= ?", (a, _ns(since))):
            if t.fill_price is None or t.exit_utc is None or (accounts is not None and t.account_id not in accounts):
                continue
            v = t.pnl if t.pnl is not None else -((t.stop_loss if t.stop_loss is not None else cap) + (t.cost or 0.0))
            pnl += v
            if t.exit_utc >= week:
                week_pnl += v
                fills += 1
        for c in pending:
            if c.arm_id == a and c.at >= since:
                pnl -= c.loss
                if c.at >= week:
                    week_pnl -= c.loss
        loss[a] = max(0.0, -pnl)
    return CohortRead(loss, round(week_pnl, 2), fills)


def shadow_weeks(eng: Engine, cohort: LearningCohort) -> frozenset[pd.Timestamp]:
    """The ISO weeks (their Mondays 00:00 UTC) this account's journal says reached the shadow weekly cap since the
    cohort's `since` week (`exploration_cohort_week_cap_shadow` rows, as `refresh` writes them). Raises when there is
    no journal (an engine without `data_root`) or a row cannot be read: the caller fails closed."""
    import json

    from goldbot.engine.books import store_symbol
    if eng.store is None:
        raise LookupError("no decisions journal (EngineConfig.data_root unset)")
    df = eng.store.read("decisions", source=eng.cfg.account_id, symbol=store_symbol(eng),
                        start=week_start(pd.Timestamp(cohort.since, tz="UTC")), columns=SHADOW_COLUMNS,
                        folder_only=True)
    if df.empty:
        return frozenset()
    rows = df[df["action"] == WEEK_CAP_SHADOW]
    out: set[pd.Timestamp] = set()
    for ts, detail in zip(rows["ts_utc"], rows["detail"], strict=True):
        week_from = json.loads(detail or "{}").get("week_from")
        out.add(week_start(pd.Timestamp(week_from) if week_from else pd.Timestamp(ts)))
    return frozenset(out)


def longest_run(weeks: Collection[pd.Timestamp]) -> tuple[pd.Timestamp, ...]:
    """The longest run of consecutive ISO weeks in `weeks` (their Mondays), the latest on a tie; () for none."""
    best: list[pd.Timestamp] = []
    run: list[pd.Timestamp] = []
    for w in sorted(weeks):
        run = [*run, w] if run and w - run[-1] == pd.Timedelta(days=7) else [w]
        if len(run) >= len(best):
            best = run
    return tuple(best)


def shadow_refusal(ex: Exploration, arm_id: str) -> str | None:
    """`cohort_shadow_unread` for a member while the journal's shadow weeks are unread (an unlimited account only:
    the caller asks there), None otherwise."""
    if arm_id not in members(ex):
        return None
    return "cohort_shadow_unread" if ex.cohort_shadow_weeks is None else None


def _shadow(eng: Engine, ex: Exploration, cohort: LearningCohort, now: pd.Timestamp,
            live: list[str]) -> tuple[pd.Timestamp, ...]:
    """On an unlimited account: read the journal's shadow weeks once (a failure keeps them unread, members refused,
    journalled once until a read succeeds), journal this week once its loss is at the shadow cap, and return the run
    of consecutive shadow weeks when it reached SHADOW_END_WEEKS (the cohort ends), else ()."""
    if ex.cohort_shadow_weeks is None:
        try:
            ex.cohort_shadow_weeks = shadow_weeks(eng, cohort)
        except Exception as exc:
            log.warning("learning cohort's shadow weeks unreadable (%s): cohort entries refused", type(exc).__name__)
            if not ex.cohort_shadow_warned:
                ex.cohort_shadow_warned = True
                eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": SHADOW_UNREAD, "arms": live,
                                      "error": type(exc).__name__, "rule": SHADOW_RULE})
            return ()
        ex.cohort_shadow_warned = False
    week = week_start(now)
    loss = ex.cohort_week_loss or 0.0
    if loss >= cohort.week_loss_cap_gbp - 1e-9 and week not in ex.cohort_shadow_weeks:
        # ADR 0097, prereg-amendment-2026-11-26-cohort-unlimited.md (quant F4): the weekly cap is lifted but evaluated
        # in shadow, once per ISO week (a restart reads the week back from the journal and does not say it again)
        ex.cohort_week_told = week
        ex.cohort_shadow_weeks = ex.cohort_shadow_weeks | {week}
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": WEEK_CAP_SHADOW, "rule": COHORT_RULE,
                              "week_from": week.isoformat(), "week_loss": round(loss, 2),
                              "week_loss_cap": cohort.week_loss_cap_gbp})
    run = longest_run(ex.cohort_shadow_weeks)
    return run if len(run) >= SHADOW_END_WEEKS else ()


def refresh(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: read the cohort's ledger; retire a member at its loss cap, every member past `until`; hold every
    member while the week's loss is at the weekly cap; on an unlimited account judge that cap in shadow and end the
    cohort once it is reached SHADOW_END_WEEKS ISO weeks in a row (`_shadow`). A failed read keeps `cohort_ok` False
    (every member refused) and is journalled once until a read succeeds."""
    from goldbot.engine.exploration_learning import _stop
    cohort = ex.cfg.cohort if members(ex) else None      # membership first: a stand-in state has no cohort
    if cohort is None or not members(ex):
        return
    # once a minute, and again as soon as a member's position leaves the book (its close is then read before the
    # member's next entry, not up to a minute later: a 5m arm can stop out and signal again on one bar close)
    from goldbot.engine.exploration import pending_charges, unrecorded
    tags = {"explore:" + a for a in named(ex)}
    pending = unrecorded(eng)
    key = (now.floor("min"), tuple(sorted(pid for pid, t in eng.open.items() if t.agent_id in tags)),
           tuple(sorted(pending)))
    if ex.cohort_read_at == key:
        return
    ex.cohort_read_at = key
    live = sorted(members(ex) - ex.retired)
    try:
        with ex.db.connection() as conn:
            charges, bare = pending_charges(eng, conn, pending)
            if bare:
                # trading-safety M1: a given-up close whose arm is unknown could be a member's: fail closed until the
                # record is repaired (RUNBOOK, the lost-record repair)
                raise LookupError(f"{len(bare)} given-up close(s) of unknown arm")
            got = read(conn, cohort, named(ex), now, eng.gate.limits.exploration_arms, [eng.cfg.account_id],
                       [c for c in charges if c.arm_id in named(ex)])
    except Exception as exc:
        ex.cohort_ok = False
        log.warning("learning cohort's ledger unreadable (%s): cohort entries refused", type(exc).__name__)
        if not ex.cohort_warned:
            ex.cohort_warned = True
            eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": UNREAD, "arms": live,
                                  "error": type(exc).__name__})
        return
    ex.cohort_ok, ex.cohort_warned = True, False
    ex.cohort_loss, ex.cohort_week_loss = got.loss, max(0.0, -got.week_pnl)
    stops: dict[str, tuple[str, str, dict[str, Any]]] = {}
    expired = now.tz_convert("UTC").normalize() > pd.Timestamp(cohort.until, tz="UTC")
    free = eng.gate.unlimited()         # ADR 0097: no loss cap or weekly hold on an unlimited demo account
    ended = _shadow(eng, ex, cohort, now, live) if free else ()
    for a in live:
        detail: dict[str, Any] = {"loss": round(got.loss.get(a, 0.0), 2), "loss_cap": cohort.arm_loss_cap_gbp}
        if expired:
            stops[a] = (EXPIRED, f"{COHORT_RULE}: the cohort ended after {cohort.until}", detail)
        elif ended:
            stops[a] = (SHADOW_END, f"{COHORT_RULE}; {SHADOW_RULE}",
                        {**detail, "weeks": [w.isoformat() for w in ended], "week_loss_cap": cohort.week_loss_cap_gbp})
        elif not free and got.loss.get(a, 0.0) >= cohort.arm_loss_cap_gbp - 1e-9:
            stops[a] = (LOSS_CAP, f"{COHORT_RULE}: arm loss cap {cohort.arm_loss_cap_gbp:g} reached", detail)
    _stop(eng, ex, stops, now)          # a stopped member is in `recording` from the start: it records replay-only
    week = week_start(now)
    if not free and ex.cohort_week_loss >= cohort.week_loss_cap_gbp - 1e-9 and ex.cohort_week_told != week:
        ex.cohort_week_told = week
        log.warning("learning cohort held until next Monday: week loss %.2f at the cap %.2f", ex.cohort_week_loss,
                    cohort.week_loss_cap_gbp)
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": WEEK_CAP, "rule": COHORT_RULE,
                              "week_from": week.isoformat(), "week_loss": round(ex.cohort_week_loss, 2),
                              "week_loss_cap": cohort.week_loss_cap_gbp,
                              "until": (week + pd.Timedelta(days=7)).isoformat()})


def max_open_refusal(ex: Exploration, arm_id: str, open_now: int) -> str | None:
    """`cohort_max_open` when the member holds `max_open_per_arm` positions already, None otherwise."""
    cohort = ex.cfg.cohort if arm_id in members(ex) else None
    if cohort is None or arm_id not in members(ex):
        return None
    return "cohort_max_open" if open_now >= cohort.max_open_per_arm else None


def send_refusal(ex: Exploration, arm_id: str, new_loss: float, held: Mapping[str, float | None],
                 entries: Mapping[str, int] | None = None) -> str | None:
    """Why a member's entry losing `new_loss` at its stop (with its round trip) is refused, None when it may go:
    unread, the cohort's fills today and this hour (`entries`: `exploration_budget.entries_today`'s `cohort_day` and
    `cohort_hour`; None: unread), its own cap (its loss + its open risk + the new trade), the weekly cap (the week's
    loss + every member's open risk + the new trade). `held`: open risk at the stops by arm id."""
    cohort = ex.cfg.cohort if arm_id in members(ex) else None
    if cohort is None or arm_id not in members(ex):
        return None
    lost, week = ex.cohort_loss.get(arm_id), ex.cohort_week_loss
    if not ex.cohort_ok or lost is None or week is None or entries is None:
        return "cohort_unread"
    if entries.get("cohort_day", 0) >= cohort.max_per_day:
        return "cohort_daily_entries"
    if entries.get("cohort_hour", 0) >= cohort.max_per_hour:
        return "cohort_hourly_entries"
    open_arm = held.get(arm_id, 0.0)
    open_all = [held.get(a, 0.0) for a in named(ex)]
    if open_arm is None or any(v is None for v in open_all):
        return "open_risk_unknown"
    if lost + open_arm + new_loss >= cohort.arm_loss_cap_gbp - 1e-9:
        return "cohort_loss_cap"
    if week + sum(v or 0.0 for v in open_all) + new_loss >= cohort.week_loss_cap_gbp - 1e-9:
        return "cohort_week_cap"
    return None


def rooms(ex: Exploration, arm_id: str, cost: float, held: Mapping[str, float | None]) -> dict[str, float]:
    """What a member's new trade may lose at its stop under each cohort cap, after its round trip `cost`: the bounds
    `exploration._send` hands the order core, so a stop the RiskGate floors wider is judged again on the loss at the
    gate's stop (as every other room). Empty for an arm outside the cohort; call after `send_refusal` passed."""
    cohort = ex.cfg.cohort if arm_id in members(ex) else None
    if cohort is None or arm_id not in members(ex):
        return {}
    open_all = sum(held.get(a, 0.0) or 0.0 for a in named(ex))
    return {"cohort_loss_cap": cohort.arm_loss_cap_gbp - ex.cohort_loss.get(arm_id, 0.0) - (held.get(arm_id) or 0.0)
            - cost,
            "cohort_week_cap": cohort.week_loss_cap_gbp - (ex.cohort_week_loss or 0.0) - open_all - cost}
