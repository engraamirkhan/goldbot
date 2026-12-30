"""Entry silence on a demo exploring account (SRE, incident 2026-11-09: vantage-demo entered nothing for 9.5 h of open
market and nothing alerted; `daily_review.volume_alert_below` only opens an issue after two low days).

Two conditions, one health check per account (`entry_silence:<account>`, goldbot/ops/checks/entries.py), told on
Telegram through the health alert path (NOTIFY_ON_WARN):

(a) **no supply**: the account has no exploration arm that may enter today while its market has been open today and
    its day budget is not spent. An arm may not enter when its config refuses it (not `run`, no rule, a spec_rule arm
    off demo, spec-retired, unqualified or hash-refused, a timeframe outside `engine.timeframes_live`, a learning arm
    with `learning_max_open` 0), when its row is `control_mode: replay_only` (it records, never sends), when it is a
    cohort member outside its cohort's since..until (ADR 0095: the engine admits a member only inside that window and
    never a replay_only row), when the daily review retired it at its stop (aux.db `exploration_arm_status`), when
    it is a paired control none of whose arms may enter (p = 0), or when it is an unpaired per-instrument control its
    budget stops (`thin_cell_complete`, `thin_controls`). A 1m/5m arm stopped by `scalp_day_cap` is a spent budget,
    not missing supply: when only those remain, the day counts as spent. So is a once-a-day arm (a clock_hold rule, a
    1d/1w timeframe) that has decided today (a candidate or a fill of this account today): it decides again tomorrow.
    SRE 2026-12-10: the check warned falsely two days running on two demo accounts that counted replay_only rows,
    ended cohort members and a once-a-day arm that had already filled as "may enter".
(b) **silence**: today, the account went SILENCE_MIN minutes of London and New York market time without an exploration
    fill while (a) did not hold. A minute counts only when the engine's own budget (`exploration_budget.daily_refusal`
    with the segment's rolled budget, `day_segment`, `rolled_budget`, and the split `session_budgets` reads over the
    admissible candidates of the active arms) would still admit one of the enterable arms: a spent day, segment,
    1m/5m cap or thin share is silence by design. Asia and the late Asia never count.

The budget is the engine's code, run on this account's ledger: `session_budgets` with a read-only view of aux.db and
the account's broker (the static entry refusals read only those), `daily_refusal` for every minute. So the walk and
the engine agree on "spent" (tests/test_health_entry_silence.py runs both on one fixture).

Both conditions are day-stable by construction, so the check warns at most once per account per UTC day: retirements
and the cost cells only grow within a day, the thin share resets at 00:00 UTC, and (b) is the longest silent run so
far today, which a later fill does not shorten. A condition that persists into the next day stays one warning (no
daily repeat); it clears at the latest when the day starts with supply again or the market is closed all day.

**Focus (owner directive 2026-12-15, box-learn-v1 only).** Inside FOCUS (since..review_by) an account whose every
configured arm is off by a recorded decision (spec retired, not run, or a replay_only row that sends nothing) reads ok,
"no armed strategy (focus ...)": entries are silent by decision, not by fault. Scoped so it cannot hide a real
silence: one arm that may enter, or one refused for any other reason (unqualified or demoted at load, timeframe dark, no
learning slot), and the account is judged as above; before `since` nothing changes; after `review_by` the same state
WARNs until box-learn-v1 is armed or a new date is recorded here (never silent for good).

**Load faults (REGISTRY-MISSING-HEALTH, trading-safety 2026-12-15).** `arm_load:<account>` WARNs, told on Telegram,
when a row that would run (status run, not retired, or a cohort member) is demoted at load (`cfg.demoted`: no evidence
reference, an unlinked twin) or refused for a registry or evidence reason (`load_fault`: a k_id that does not resolve,
a prereg doc gone), or when the research registry cannot be read (every learning row then fails closed), or when the
account's lot setting is not the broker's minimum lot while level-touch rows run (`level_lot`: the RiskGate then refuses
each of their entries).

**K booking pending** (`AccountSupply.pending_k`; DR carrier 2026-12-17). A learning row whose only refusal is that its
K row is not booked yet, and a twin dedicated to such rows, are off by decision through the row's `since` day: the focus
state holds and arm_load reads ok, each naming them. From the next day, or while the registry itself cannot be read, the
same refusal is a fault again. No other refusal is read this way.

**Waiting for the first day** (`AccountSupply.not_started`, the loader's own `cfg.not_started`). A learning row refused
only because its `since` day has not come, and its twin, are off by decision too: the engine starts them on that day.

Where the supply is coarser than the engine (window_0207 at the current minute, the paired controls' propensity table,
learning loss caps, owner-experiment expiry, the hour budget) it counts an arm as enterable, so (a) errs towards
silence and (b) is the backstop. Reporting only: nothing here changes an order, a cap or an arm. aux.db is opened
read-only, never migrated.
"""
from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.engine import exploration_budget as budget
from goldbot.engine.exploration import Arm
from goldbot.instruments import GOLD
from goldbot.ops.accounts import DailyEntries, LearningCohort

if TYPE_CHECKING:
    from goldbot.data.calendar import SessionTable
    from goldbot.ops.accounts import Account

SILENCE_MIN = 240                       # (b): four hours of London/New York market time without a fill
SILENT_SEGMENTS = frozenset({budget.SEGMENTS.index("london"), budget.SEGMENTS.index("newyork")})
SPENT = frozenset({"daily_entries", "session_entries", "scalp_day_cap", "thin_controls", "thin_cell_complete"})
NOT_SLOT = "no learning slot"           # refused by `learning_slots`, yet in the engine's active set (the split)
REPLAY_ONLY = "replay only"             # `control_mode: replay_only`: records, never sends; in the engine's active set
COHORT_ENDED = "cohort ended"           # ADR 0095: a member past `until` (or the cohort not started yet) may not enter
COHORT_NOT_STARTED = "cohort not started"
DECIDED = "decided today"               # a once-a-day arm that decided today: no second decision before tomorrow
ONCE_A_DAY_TFS = frozenset({"1d", "1w"})
RUNBOOK = "RUNBOOK 'Entry silence on a demo account'"
OFF_BY_DECISION = frozenset({"spec retired", "not run"})   # a recorded decision, not a fault (the focus state)
UNBOOKED_K = re.compile(r"\bk_id [0-9a-f]{12} does not resolve in the registry\b")     # `research.arms.learning_refusal`'s


class Focus(FrozenRecord):
    """A window in which an account with no armed strategy is closed for a reason, not silent (module docstring)."""
    since: date
    review_by: date
    what: str


# owner focus directive 2026-12-15 (box-learn-v1 only; CTO removal plan W1): review_by is the latest day box-learn-v1
# should serve on demo; move it only with a recorded reason
FOCUS = Focus(since=date(2026, 12, 15), review_by=date(2027, 1, 15),
              what="box-learn-v1 only, not serving yet")


class ArmSupply(FrozenRecord):
    """One configured arm as the supply needs it: its budget kind, instrument, timeframe and the config's refusal
    (None: it may enter as far as the config goes; for a cohort member, while its cohort runs)."""
    kind: budget.EntryKind
    instrument: str = GOLD
    tf: str = "15m"
    blocked: str | None = None
    # `control_mode: replay_only` on an otherwise unblocked row: it records every candidate and never sends
    replay_only: bool = False
    # a cohort member the config would refuse but for its cohort (ADR 0095): the refusal outside since..until
    outside_cohort: str | None = None
    # it decides at most once a UTC day (a clock_hold rule, a 1d/1w timeframe)
    once_a_day: bool = False

    @property
    def fast(self) -> bool:
        return self.tf in budget.FAST_TFS


class AccountSupply(FrozenRecord):
    """An exploring account's configured arms (`supply_for`): what the check reads beside aux.db. `engine_arms`: the
    arms the engine runs (its `Exploration.arms`), whose admissible candidates make the session split."""
    broker: str
    daily: DailyEntries | None = None
    arms: dict[str, ArmSupply] = Field(default_factory=dict)
    pairs: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    engine_arms: dict[str, Arm] = Field(default_factory=dict)
    # ADR 0095: the account's demo learning cohort; its arms count as supply though retired (`supply_for`)
    cohort: LearningCohort | None = None
    # REGISTRY-MISSING-HEALTH: rows that would run, demoted or refused at load for a registry or evidence reason -> why
    load_refused: dict[str, str] = Field(default_factory=dict)
    would_run: int = 0                   # rows that would run (status run, not retired, or a cohort member)
    registry_readable: bool = True       # the research registry the learning and evidence checks resolve against
    pending_k: dict[str, str] = Field(default_factory=dict)   # rows waiting for their K booking (and twins) -> `since`
    not_started: dict[str, str] = Field(default_factory=dict)   # rows waiting only for their `since` day -> it
    level_lot: float | None = None       # the account's lot setting when level-touch rows run at it (ADR 0125 4a)

    def waits_for_k(self, arm_id: str, now: pd.Timestamp) -> bool:
        """The row is refused only because its K row is not booked yet, and its first day is not over."""
        return _through(self.pending_k.get(arm_id), now)

    def waits_for_day(self, arm_id: str, now: pd.Timestamp) -> bool:
        """The row is refused only because its first day has not come (the view is cached: VIEW_TTL_S into that day)."""
        return _through(self.not_started.get(arm_id), now)


def _through(since: str | None, now: pd.Timestamp) -> bool:
    return since is not None and f"{pd.Timestamp(now).tz_convert('UTC'):%Y-%m-%d}" <= since


class Silence(FrozenRecord):
    """The verdict for one account at `now`."""
    market_today: bool
    enterable: tuple[str, ...]
    blocked: dict[str, int]              # reason -> arms
    configured: int
    fills_today: int
    max_per_day: int | None
    day_spent: bool
    fast_spent: bool = False             # only 1m/5m arms remain and scalp_day_cap is reached
    spent_now: str | None = None         # the engine's budget refusal at `now` for every enterable arm (SPENT), if any
    budgets: dict[str, int] = Field(default_factory=dict)
    last_fill: UtcTimestamp | None = None
    run_min: int = 0                     # the longest London/NY silent run today, market minutes
    run_from: UtcTimestamp | None = None
    run_to: UtcTimestamp | None = None
    split: budget.SplitCounts | None = None   # what the session split was read from (reporting: edge vs control)
    decided: tuple[str, ...] = ()        # once-a-day arms that decided today (not enterable before tomorrow)

    @property
    def no_supply(self) -> bool:
        return self.market_today and not self.enterable and not self.day_spent

    @property
    def silent(self) -> bool:
        return not self.no_supply and self.run_min >= SILENCE_MIN


# ------------------------------------------------------------------------------------------------ the config side
def supply_for(acc: Account, timeframes_live: Sequence[str]) -> AccountSupply | None:
    """The account's arms as the engine selects them at its start; None when it does not explore."""
    from goldbot.engine.exploration import SPEC_RULES, config_for, entry_refused, spec_retired
    from goldbot.research import arm_rules
    cfg = config_for(acc, demote_faults=True)       # as the engine loads it: a fault is a demoted row, named below
    if cfg is None or not cfg.enabled:
        return None
    from goldbot.research.arm_rules_clock_hold import CLOCK_HOLD_RULES
    all_refused, all_retired, live = entry_refused(cfg), spec_retired(cfg), set(timeframes_live)
    # ADR 0095: a cohort arm may enter though retired and unqualified (the engine's `exploration_cohort.start`; its
    # caps are coarser here, so a capped cohort reads as supply and (b) is the backstop: a WARN then is the cap).
    # Only while the cohort runs (`evaluate` reads `outside_cohort` outside since..until), and never a replay_only row
    # ("a replay_only row is structurally unable to send and stays so")
    cohort = frozenset(a.arm_id for a in cfg.arms if cfg.cohort is not None and a.arm_id in cfg.cohort.arms
                       and a.spec.control_mode != "replay_only")
    retired = all_retired - cohort
    refused = {k: v for k, v in all_refused.items() if k not in cohort}
    ok = {a.arm_id: a for a in cfg.arms if a.spec.status == "run" and a.spec.rule in arm_rules.RULE_FUNCS
          and (a.spec.rule not in SPEC_RULES or acc.mode == "demo")}

    def why(a: Arm, retired: frozenset[str], refused: dict[str, str]) -> str | None:
        return ("not run" if a.arm_id not in ok else "spec retired" if a.arm_id in retired
                else "unqualified" if a.arm_id in refused else "timeframe dark" if a.tf not in live
                else NOT_SLOT if a.spec.role == "learning" and cfg.learning_max_open == 0 else None)

    running = [a.arm_id for a in cfg.arms if a.arm_id in ok and (a.arm_id not in all_retired or a.arm_id in cohort)]
    load_refused = {k: cfg.demoted.get(k, all_refused[k]) for k in running
                    if k in all_refused and k not in cfg.not_started and (k in cfg.demoted or load_fault(all_refused[k]))}
    # a registered arm with a bad row: this load remembers no last good row, so it is not in `cfg.arms`; the engine keeps
    # it from one, entries refused, or refuses to start without one
    bad_rows = {k: f"bad row: {why}" for k, why in cfg.invalid.items() if k in acc.exploration.arms}
    load_refused |= bad_rows
    arms: dict[str, ArmSupply] = {}
    for a in cfg.arms:
        blocked = why(a, retired, refused)
        outside = why(a, all_retired, all_refused) if a.arm_id in cohort and blocked is None else None
        arms[a.arm_id] = ArmSupply(kind=budget.entry_kind(a), instrument=a.instrument, tf=a.tf, blocked=blocked,
                                   replay_only=a.spec.control_mode == "replay_only", outside_cohort=outside,
                                   once_a_day=a.spec.rule in CLOCK_HOLD_RULES or a.tf in ONCE_A_DAY_TFS)
    return AccountSupply(broker=acc.broker, daily=cfg.daily, arms=arms, pairs=budget.pairs(ok), engine_arms=ok,
                         cohort=cfg.cohort, load_refused=load_refused, would_run=len({*running, *bad_rows}),
                         registry_readable=(readable := registry_readable()),
                         pending_k=_pending_k([a for a in cfg.arms if a.arm_id in running], all_refused) if readable
                         else {}, not_started=cfg.not_started, level_lot=acc.lot if _level_senders(cfg.arms, running) else None)


def _level_senders(arms: Sequence[Arm], running: Sequence[str]) -> bool:
    """A running level-touch row sends at the account's lot (not replay-only; a learning row is never growth-sized:
    `exploration.config_for` refuses that at load)."""
    from goldbot.engine.level_touch import is_level_rule
    return any(is_level_rule(a) and a.arm_id in running and a.spec.control_mode == "broker"
               for a in arms)


def _pending_k(running: Sequence[Arm], refused: dict[str, str]) -> dict[str, str]:
    """Each learning row refused because its own K row is not booked (UNBOOKED_K), and each control dedicated to such
    rows only -> the row's `since` (a control: its rows' earliest)."""
    from goldbot.research.arms import dedicated_control_of
    out = {a.arm_id: str((a.spec.learning or {}).get("since")) for a in running
           if a.spec.role == "learning" and UNBOOKED_K.search(refused.get(a.arm_id, ""))}
    twins = {a.arm_id: min(out[s] for s in serves) for a in running
             if a.arm_id in refused and (serves := dedicated_control_of(a.spec)) and all(s in out for s in serves)}
    return out | twins


def load_fault(why: str) -> bool:
    """A load refusal that is a registry or evidence fault (REGISTRY-MISSING-HEALTH), not a run that ended or has not
    started, nor a hash or qualification refusal (those have their own lines)."""
    from goldbot.engine.exit_policy import TWIN_RULE
    from goldbot.engine.exploration_load import EVIDENCE_RULE
    from goldbot.research.arms import LEARNING_RULE
    if why.startswith((EVIDENCE_RULE, TWIN_RULE)):
        return True
    if not why.startswith(LEARNING_RULE):
        return False
    return not any(k in why for k in (" ended after ", " starts on ", "takes no "))


def registry_readable() -> bool:
    """The research registry can be read (`research.arms`' own reader); every learning row fails closed without it."""
    from goldbot.research.arms import REGISTRY_PATH, _registry_hashes
    return _registry_hashes(REGISTRY_PATH) is not None


def focus_state(s: AccountSupply, now: pd.Timestamp) -> tuple[Literal["ok", "warn"], str] | None:
    """(status, reason) when every configured arm of the account is off by a recorded decision (OFF_BY_DECISION, an
    unblocked replay_only row, or a row waiting for its K booking or its first day: `AccountSupply.waits_for_k`,
    `waits_for_day`) on a day from FOCUS.since: ok up to FOCUS.review_by, WARN after it. None otherwise (judged by
    `evaluate`, as before)."""
    day = pd.Timestamp(now).tz_convert("UTC").date()
    waiting = sorted(k for k, a in s.arms.items() if a.blocked == "unqualified" and s.waits_for_k(k, now))
    due = sorted(k for k, a in s.arms.items() if a.blocked == "unqualified" and s.waits_for_day(k, now))
    if day < FOCUS.since or not all(a.blocked in OFF_BY_DECISION or (a.blocked is None and a.replay_only)
                                    or k in waiting or k in due for k, a in s.arms.items()):
        return None
    off = sum(a.blocked is not None for a in s.arms.values()) - len(waiting) - len(due)
    head = (f"no armed strategy (focus {FOCUS.since:%Y-%m-%d}: {FOCUS.what}): {len(s.arms)} arm(s) configured, {off} "
            f"retired or not run, {len(s.arms) - off - len(waiting) - len(due)} replay only"
            + (f", {len(waiting)} waiting for their learning K booking ({', '.join(waiting)})" if waiting else "")
            + (f", {len(due)} {starts_on(s, due)}" if due else ""))
    if day > FOCUS.review_by:
        return "warn", (f"{head}; the focus review date {FOCUS.review_by:%Y-%m-%d} passed: arm box-learn-v1 on demo or "
                        f"record a new date (FOCUS, goldbot/ops/entry_silence.py) ({RUNBOOK})")
    return "ok", f"{head}; entries are silent by decision until box-learn-v1 serves (review by {FOCUS.review_by:%Y-%m-%d})"


def starts_on(s: AccountSupply, due: Sequence[str]) -> str:
    days = sorted({s.not_started[a] for a in due})
    return f"starting on their first day, {', '.join(days)} ({', '.join(due)})"


def supply_by_account(accounts: list[Account], timeframes_live: Sequence[str]) -> dict[str, AccountSupply]:
    """The exploring demo accounts' supply. A weekend_only lane (ADR 0062) is left out: its market is the weekend's
    24/7 symbol, not the gold week these sessions judge (weekend_247 watches it)."""
    out = {}
    for acc in accounts:
        if acc.mode == "demo" and not acc.weekend_only and (s := supply_for(acc, timeframes_live)) is not None:
            out[acc.account_id] = s
    return out


VIEW_TTL_S = 600.0                      # the config is read again after this, or at once when a config file changed
_VIEW: dict[tuple[object, ...], tuple[float, dict[str, AccountSupply]]] = {}
# (state dir, account) -> the last verdict this process reported: kept over a torn aux.db read (checks/entries.py)
_LAST: dict[tuple[str, str], Any] = {}


def cached_supply(accounts: list[Account], timeframes_live: Sequence[str],
                  clock: Callable[[], float] = time.monotonic) -> dict[str, AccountSupply]:
    """`supply_by_account`, kept for VIEW_TTL_S in this process: reading the arm spec costs about 2 s (measured on the
    Mac, 2026-11-09, four accounts) and the Telegram service runs health every 60 s on a 2-vCPU brain. Keyed by the
    accounts, the live timeframes and the config files' mtimes, so an edited config is read on the next pass."""
    from goldbot.engine.exploration import SPEC_ARMS_PATH, SPEC_PATH
    from goldbot.ops.accounts import ACCOUNTS_FILE
    stamps = tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in (ACCOUNTS_FILE, SPEC_PATH, SPEC_ARMS_PATH))
    key = (tuple(sorted(a.account_id for a in accounts)), tuple(timeframes_live), stamps)
    now = clock()
    hit = _VIEW.get(key)
    if hit is not None and now - hit[0] < VIEW_TTL_S:
        return hit[1]
    view = supply_by_account(accounts, timeframes_live)
    _VIEW.clear()
    _VIEW[key] = (now, view)
    return view


# ------------------------------------------------------------------------------------------------ the ledger side
def _connect(aux: Path) -> sqlite3.Connection:
    # security review: the URI from the resolved path (as_uri escapes "?" and "#"), so nothing in it changes the mode
    return sqlite3.connect(aux.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


class _ReadOnlyLedger:
    """What `exploration_budget.session_budgets` reads of `Exploration.db`: `path` and `connection()`, read-only."""

    def __init__(self, aux: Path):
        self.path = aux

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        con = _connect(self.path)
        try:
            yield con
        finally:
            con.close()


class _Ledger(FrozenRecord):
    retired: frozenset[str] = frozenset()
    fills: list[tuple[str, int, int]] = Field(default_factory=list)    # (arm, sent ns, signal ns) today, by sent time
    cells: dict[str, int] = Field(default_factory=dict)                # instrument -> fills ever
    decided: frozenset[str] = frozenset()                              # arms with a candidate decided today


def _read(aux: Path, account_id: str, broker: str, day: pd.Timestamp, now: pd.Timestamp) -> tuple[_Ledger, set[str]]:
    if not aux.exists():
        return _Ledger(), set()
    d0, n1 = int(day.value), int(now.value)
    con = _connect(aux)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        retired: frozenset[str] = frozenset()
        if "exploration_arm_status" in tables:
            retired = frozenset(str(a) for (a,) in con.execute(
                "SELECT arm_id FROM exploration_arm_status WHERE broker = ? AND status = 'retired'", (broker,)))
        fills: list[tuple[str, int, int]] = []
        cells: dict[str, int] = {}
        decided: frozenset[str] = frozenset()
        if "exploration_obs" in tables:
            decided = frozenset(str(a) for (a,) in con.execute(
                "SELECT DISTINCT arm_id FROM exploration_obs WHERE account_id = ? AND decision_ns >= ? "
                "AND decision_ns <= ?", (account_id, d0, n1)))
        if "exploration_trades" in tables:
            fills = [(str(a), int(t), int(s)) for a, t, s in con.execute(
                f"SELECT arm_id, ts_ns, {budget.SIGNAL} FROM exploration_trades WHERE account_id = ? "
                f"AND position_id IS NOT NULL AND ts_ns <= ? AND (ts_ns >= ? OR {budget.SIGNAL} >= ?) ORDER BY ts_ns",
                (account_id, n1, d0, d0))]
            cells = {str(sym or GOLD): int(n) for sym, n in con.execute(
                "SELECT json_extract(body, '$.symbol'), COUNT(*) FROM exploration_trades WHERE account_id = ? "
                "AND position_id IS NOT NULL AND ts_ns <= ? GROUP BY 1", (account_id, n1))}
    finally:
        con.close()
    decided |= {a for a, _t, sig in fills if sig >= d0}
    return _Ledger(retired=retired, fills=fills, cells=cells, decided=decided), tables


def _budgets(s: AccountSupply, aux: Path, account_id: str, day: pd.Timestamp, active: set[str],
             has_obs: bool) -> tuple[dict[str, int], budget.SplitCounts | None]:
    """Each segment's fills a day, by the engine's own `session_budgets` over the active arms' admissible candidates
    (the static entry refusals read only the engine's broker and weekend window: a weekend lane is never judged here),
    and the counts it was read from (`split_counts`; None without a ledger)."""
    assert s.daily is not None
    if not has_obs:
        return budget.apportion(s.daily.max_per_day, {}), None
    eng = SimpleNamespace(cfg=SimpleNamespace(account_id=account_id, broker_name=s.broker, weekend_window=None),
                          exploration=None)
    ex = SimpleNamespace(db=_ReadOnlyLedger(aux))
    arms = {a: s.engine_arms[a] for a in sorted(active) if a in s.engine_arms}
    out = budget.session_budgets(eng, ex, s.daily, day, arms)  # type: ignore[arg-type]
    return out, budget.split_counts(eng, ex, day, arms)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------------ the verdict
def _thin_refusal(daily: DailyEntries, thin_today: int, cell_fills: int) -> str | None:
    """`daily_refusal` for a thin control on its own terms (cell and share), every other budget left open."""
    return budget.daily_refusal(daily, "thin", {"thin": thin_today}, segment=0,
                                budgets={x: 1 << 30 for x in budget.SEGMENTS}, cell_fills=cell_fills)


def _cohort_out(s: AccountSupply, day: pd.Timestamp) -> str | None:
    """ADR 0095: None while the account's cohort runs on `day` (since <= day <= until, UTC days), else why not."""
    if s.cohort is None:
        return COHORT_ENDED
    d = day.strftime("%Y-%m-%d")
    return COHORT_NOT_STARTED if d < s.cohort.since else COHORT_ENDED if d > s.cohort.until else None


def _enterable(s: AccountSupply, led: _Ledger, thin_today: int,
               day: pd.Timestamp) -> tuple[list[str], dict[str, int], set[str], list[str]]:
    """The arms that may enter, the blocked counts by reason, the engine's active set (for the split) and the
    once-a-day arms that decided today."""
    blocked: dict[str, int] = {}

    def no(why: str) -> None:
        blocked[why] = blocked.get(why, 0) + 1

    active: set[str] = set()
    engine_active: set[str] = set()
    out_why = _cohort_out(s, day)
    cohort = frozenset(s.cohort.arms) if s.cohort is not None and out_why is None else frozenset()
    for arm_id, a in s.arms.items():
        if arm_id in led.retired and arm_id not in cohort:     # ADR 0095: the cohort's caps replace the stops
            no("retired at its stop")
        elif a.blocked is not None:
            no(a.blocked)
            if a.blocked == NOT_SLOT:
                engine_active.add(arm_id)
        elif a.outside_cohort is not None and out_why is not None:
            no(out_why)                                        # the engine admits no member outside since..until
        elif a.replay_only:
            no(REPLAY_ONLY)                                    # recorded and replayed, never sent
            engine_active.add(arm_id)
        else:
            active.add(arm_id)
    engine_active |= active
    out, decided = [], []
    for arm_id in sorted(active):
        a = s.arms[arm_id]
        if a.kind == "control" and arm_id in s.pairs and not set(s.pairs[arm_id]) & active:
            no("control without an active arm")
        elif a.kind == "thin" and s.daily is not None and (why := _thin_refusal(
                s.daily, thin_today, led.cells.get(a.instrument, 0))) is not None:
            no(why)
        elif a.once_a_day and arm_id in led.decided:
            decided.append(arm_id)                             # a spent day for it, not missing supply
        else:
            out.append(arm_id)
    return out, blocked, engine_active, decided


def _refusal(s: AccountSupply, combos: set[tuple[budget.EntryKind, bool, str]], n: dict[str, int], segment: int,
             budgets: dict[str, int], cells: dict[str, int]) -> str | None:
    """None when the engine's budget would admit one more fill of at least one enterable arm in `segment`; else the
    first arm's refusal (SPENT). Hourly bound left out: an hour never makes four."""
    assert s.daily is not None
    first: str | None = None
    for kind, fast, instrument in sorted(combos):
        why = budget.daily_refusal(s.daily, kind, n, segment=segment, budgets=budgets,
                                   cell_fills=cells.get(instrument, 0), fast=fast)
        if why is None or why not in SPENT:
            return None
        first = first or why
    return first


def evaluate(s: AccountSupply, aux: Path, account_id: str, now: pd.Timestamp, sessions: SessionTable) -> Silence:
    """The account's supply and today's longest London/NY silence at `now` (UTC). Raises sqlite3.Error on a torn read."""
    now = pd.Timestamp(now).tz_convert("UTC")
    day = now.floor("D")
    led, tables = _read(aux, account_id, s.broker, day, now)
    d0 = int(day.value)
    today = [(a, t, sig) for a, t, sig in led.fills if sig >= d0]          # the budget's day: by signal close
    thin_today = sum(1 for a, _t, _s in today if (x := s.arms.get(a)) is not None and x.kind == "thin")
    raw, blocked, engine_active, decided = _enterable(s, led, thin_today, day)
    combos = {(s.arms[a].kind, s.arms[a].fast, s.arms[a].instrument if s.arms[a].kind == "thin" else "") for a in raw}
    cap = s.daily.max_per_day if s.daily is not None else None
    budgets, split = (_budgets(s, aux, account_id, day, engine_active, "exploration_obs" in tables) if s.daily
                      else ({}, None))
    grid = pd.date_range(day, now, freq="1min", inclusive="left")
    open_ = sessions.is_open(grid) if len(grid) else sessions.is_open(pd.DatetimeIndex([now]))
    segs = budget._segments([int(m.value) for m in grid])                  # the engine's day_segment, all at once
    # walk the day's minutes: a fill resets the run; a London/NY open minute in which the engine's budget would still
    # admit an enterable arm adds one; anything else pauses it
    n = {"day": 0, "fast": 0, "thin": 0}
    i, run = 0, 0
    best: tuple[int, pd.Timestamp | None, pd.Timestamp | None] = (0, None, None)
    run_from: pd.Timestamp | None = None
    for k, m in enumerate(grid):
        end = int(m.value) + 60_000_000_000
        while i < len(led.fills) and led.fills[i][1] < end:
            arm_id, t, sig = led.fills[i]
            if sig >= d0:
                n["day"] += 1
                if (x := s.arms.get(arm_id)) is not None:
                    n["fast"] += x.fast
                    n["thin"] += x.kind == "thin"
            run, run_from, i = 0, pd.Timestamp(t, tz="UTC"), i + 1
        if not open_[k] or segs[k] not in SILENT_SEGMENTS or not combos:
            continue
        if s.daily is not None and _refusal(s, combos, n, segs[k], budgets, led.cells) is not None:
            continue
        if run == 0 and run_from is None:
            run_from = m
        run += 1
        if run > best[0]:
            best = (run, run_from, m + pd.Timedelta(minutes=1))
    spent_now = (_refusal(s, combos, n, budget.day_segment(now), budgets, led.cells)
                 if s.daily is not None and combos else None)
    fast_spent = bool(raw) and all(s.arms[a].fast for a in raw) and spent_now == "scalp_day_cap"
    enterable = [] if fast_spent else raw
    decided_spent = not raw and bool(decided)          # only once-a-day arms that decided today remain
    last = pd.Timestamp(led.fills[-1][1], tz="UTC") if led.fills else None
    return Silence(market_today=bool(open_.any()), enterable=tuple(enterable), blocked=blocked, configured=len(s.arms),
                   fills_today=len(today), max_per_day=cap,
                   day_spent=fast_spent or decided_spent or (cap is not None and len(today) >= cap),
                   fast_spent=fast_spent, spent_now=spent_now, budgets=budgets, last_fill=last, run_min=best[0],
                   run_from=best[1], run_to=best[2], split=split, decided=tuple(decided))


def _hm(ts: pd.Timestamp | None) -> str:
    return "none today" if ts is None else f"{ts:%H:%M} UTC"


def describe(v: Silence) -> str:
    """The check's reason: what holds, the counts behind it and where the recovery is."""
    why = ", ".join(f"{n} {r}" for r, n in sorted(v.blocked.items(), key=lambda x: (-x[1], x[0])))
    fills = f"{v.fills_today} of {v.max_per_day}" if v.max_per_day is not None else f"{v.fills_today}"
    tail = f"; fills today {fills}, last fill {_hm(v.last_fill)}"
    if v.split is not None:                  # '0 edge of 0' beside the replayed controls: not a dead account
        tail += f"; session split from {v.split.line()}"
    if v.no_supply:
        return (f"no exploration arm may enter while the market is open: {v.configured} configured ({why or 'none'})"
                f"{tail}. Volume returns only with new enterable arms ({RUNBOOK})")[:600]
    if v.silent:
        frm = f"{v.run_from:%H:%M}" if v.run_from is not None else "?"
        to = f"{v.run_to:%H:%M}" if v.run_to is not None else "?"
        return (f"no exploration fill for {v.run_min // 60} h {v.run_min % 60:02d} min of London/New York market time "
                f"({frm}-{to} UTC) while {len(v.enterable)} arm(s) may enter{tail}; read today's "
                f"exploration_refused:* by arm ({RUNBOOK})")[:600]
    decided = f"{len(v.decided)} once-a-day arm(s) decided today ({', '.join(v.decided)})"
    state = ("1m/5m day cap spent" if v.fast_spent else decided if v.day_spent and v.decided and not v.enterable
             else "day budget spent" if v.day_spent else "market closed today" if not v.market_today
             else f"{len(v.enterable)} arm(s) may enter")
    if why and not v.no_supply:              # what cannot enter, beside the state (SRE 2026-12-10)
        state += f" ({why})"
    return (f"{state}; longest London/NY silence today {v.run_min // 60} h {v.run_min % 60:02d} min{tail}")[:600]


def cohort_line(s: AccountSupply, aux: Path, now: pd.Timestamp) -> str | None:
    """ADR 0095: the cohort's week so far for the health detail ("cohort week-to-date P&L"), from the ledger with the
    engine's read (`exploration_cohort.read`); None without a cohort. Raises sqlite3.Error on a torn read. A WARN of
    entry silence while the cohort is held is the cap, by design."""
    from goldbot.engine.exploration_cohort import read, week_start
    co = s.cohort
    if co is None:
        return None
    now = pd.Timestamp(now).tz_convert("UTC")
    loss: dict[str, float] = {}
    week_pnl, fills = 0.0, 0
    if aux.exists():
        con = _connect(aux)
        try:
            got = read(con, co, co.arms, now, {})
        finally:
            con.close()
        loss, week_pnl, fills = got.loss, got.week_pnl, got.fills
    capped = sorted(a for a, v in loss.items() if v >= co.arm_loss_cap_gbp - 1e-9)
    nxt = week_start(now) + pd.Timedelta(days=7)
    state = ("ended" if now.normalize() > pd.Timestamp(co.until, tz="UTC")
             else f"held to {nxt:%a %Y-%m-%d} 00:00 UTC by the weekly cap" if -week_pnl >= co.week_loss_cap_gbp - 1e-9
             else "open")
    return (f"cohort ({len(co.arms)} arms, to {co.until}): week to date {week_pnl:+.2f} of the -{co.week_loss_cap_gbp:g} "
            f"cap over {fills} closes, {state}; arms at their {co.arm_loss_cap_gbp:g} cap: {', '.join(capped) or 'none'}")


__all__ = ["FOCUS", "NOT_SLOT", "OFF_BY_DECISION", "RUNBOOK", "SILENCE_MIN", "SILENT_SEGMENTS", "SPENT", "VIEW_TTL_S",
           "AccountSupply", "ArmSupply", "Focus", "Silence", "cached_supply", "cohort_line", "describe", "evaluate",
           "focus_state", "load_fault", "registry_readable", "supply_by_account", "supply_for"]
