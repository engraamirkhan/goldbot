"""The demo learning class in the engine (ADR 0061 amendment 2026-11-02; owner 2026-11-02: "fix the limits of our system
to trade ... for the system to be not bound to test, learn and improve signals", and YES to a demo "learning" class).

A learning arm (`role: learning`, `research.arms.Learning`) enters on a demo probe_only account without a history
qualification, inside bounds of its own:

* At the engine's start (`start`) its `learning.control` must be configured on THIS account, not refused, and matched
  (`research.arms.control_match_refusal`: same timeframe, stop, target and hold), else the arm is refused from the start
  (`exploration_arm_unqualified`), like an unqualified strategy: configured, so an open position keeps every exit. An RL
  or GEO row's (`rl_policy`, `geo_policy`) replay-only control, retired for sending, runs for it while the engine
  records it (`Exploration.recording`; rl-v1 prereg amendment E4: RBRC15 "never reaches `_send`"); one it does not record
  (hash-refused, invalid, dark) does not, and neither does a retired control of any other learning arm.
* Once a minute (`refresh`, beside the cost reads) this host's ledger is read (an rl-v1 `<ARM>RL` row: its own
  account's rows only, `read_accounts`) over the fills sent on or after the block's `since` (its registration day,
  quant ruling 2026-11-02 (1)): each learning arm's admissible closed fills
  (`exploration.admissible_fills`'s rule), its censored fills apart (quant (5)) and its cumulative net P&L over every
  filled close, a fill whose P&L is not readable counted as a loss at its stop plus its round trip (never as 0). The
  realised loss is kept for `exploration._send`, which refuses an entry once that loss + the arm's open risk at its
  stops + the new trade's loss would reach the cap (`learning_loss_cap`, trading-safety L1). The arm retires on whichever comes
  first: LEARNING_READ_FILLS (300) admissible fills (`exploration_arm_learning_read_due`: its read is due), a loss of
  `loss_cap_gbp` or more (`exploration_arm_learning_loss_cap`), or a day past `until`
  (`exploration_arm_learning_expired`); a box-learn-v1 data arm also at the kill rules of `data_arm_kills` (3
  disaster-stop exits in 5 session days, its twin not recording). A control dedicated to learning arms (`research.arms.dedicated_control_of`)
  retires with them once none of the arms it serves here may enter (an arm whose cost stop suspended it may not:
  trading-safety L2). The verdict is recomputed from the ledger on every
  read, so it holds across a restart.
* Fail closed: until a read has succeeded in this process, and while reads fail, the learning arms and their dedicated
  controls send nothing (`exploration_refused:learning_unread`, `exploration.Exploration.learning_ok`); a failing
  read is journalled once (`exploration_learning_unread`) until one succeeds. Every other arm is unaffected.
* `learning_slots` (in `exploration._send`): at most `learning_max_open` learning positions open at once.

Entries only: nothing here touches an open position, a stop, a target or an exit.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, NamedTuple

import pandas as pd
from pydantic import ValidationError

from goldbot.research.arms import (
    LEARNING_READ_FILLS,
    LEARNING_RULE,
    Learning,
    control_match_refusal,
    dedicated_control_of,
)

if TYPE_CHECKING:
    from goldbot.engine.exploration import Exploration
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

READ_DUE = "exploration_arm_learning_read_due"
LOSS_CAP = "exploration_arm_learning_loss_cap"
EXPIRED = "exploration_arm_learning_expired"
UNREAD = "exploration_learning_unread"


def _block(arm: Any) -> Learning | None:
    try:
        return Learning.model_validate(arm.spec.learning)
    except ValidationError:
        return None


def group(ex: Exploration) -> frozenset[str]:
    """The arms whose entries wait on a learning read: every learning arm and every control dedicated to one. A
    learning-class arm in the account's demo learning cohort (ADR 0095, `exploration_cohort`) is the cohort's: its
    caps, not the learning block's, bind it."""
    from goldbot.engine.exploration_cohort import members
    return frozenset(a for a, arm in ex.arms.items() if a not in members(ex)
                     and (arm.spec.role == "learning" or dedicated_control_of(arm.spec)))


def _stop(eng: Engine, ex: Exploration, stops: dict[str, tuple[str, str, dict[str, Any]]], now: Any) -> None:
    """Retire `stops` (arm -> (journal action, rule, detail)): no new entry, configured (every exit kept), journalled
    once each, their waiting signals recorded blocked `arm_retired`."""
    from goldbot.engine.exploration import PREFIX
    from goldbot.engine.exploration import _block as block_signals
    if not stops:
        return
    ex.retired = ex.retired | frozenset(stops)
    ts = now.isoformat() if isinstance(now, pd.Timestamp) else time.time()
    for a, (action, rule, detail) in sorted(stops.items()):
        ex.unqualified[a] = rule
        log.warning("exploration arm %s refused: %s", a, rule)
        eng.decisions.append({"ts": ts, "agent": PREFIX + a, "action": action, "arm": a, "rule": rule, **detail})
    if isinstance(now, pd.Timestamp):
        block_signals(eng, ex, [s for s in ex.queue if s.arm_id in ex.retired], now, "arm_retired")


def _controls(ex: Exploration, stopping: set[str]) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """Each dedicated control (not retired) none of whose served arms configured here may still enter."""
    out: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for a, arm in ex.arms.items():
        serves = dedicated_control_of(arm.spec)
        if not serves or a in ex.retired or a in stopping:
            continue
        # trading-safety L2: an arm suspended by its cost stop (share 0) may not enter, so it keeps no control alive
        live = [s for s in serves if s in ex.arms and s not in ex.retired and s not in stopping
                and ex.cost_scale.get(s) != 0.0]
        if not live:
            out[a] = ("exploration_arm_unqualified",
                      f"{LEARNING_RULE}: the dedicated control of {', '.join(serves)} stops with them", {})
    return out


def start(eng: Engine, ex: Exploration) -> None:
    """At the engine's start: a learning arm whose control is not configured on this account, is refused, or is not
    matched is refused with the reason; then every dedicated control left with no learning arm that may enter."""
    stops: dict[str, tuple[str, str, dict[str, Any]]] = {}
    from goldbot.engine.exploration_cohort import members
    for a, arm in sorted(ex.arms.items()):
        if arm.spec.role != "learning" or a in ex.retired or a in members(ex):    # ADR 0095: the cohort's
            continue
        block = _block(arm)
        if block is None:                     # refused at load already (entry_refused); kept here as a backstop
            stops[a] = ("exploration_arm_unqualified", f"{LEARNING_RULE}: learning block invalid", {})
            continue
        ctl = ex.arms.get(block.control)
        if ctl is None:
            why: str | None = f"control {block.control} is not configured on {eng.cfg.account_id}"
        elif ctl.arm_id in ex.retired and not ((arm.spec.rl_policy or arm.spec.geo_policy)
                                               and ctl.spec.control_mode == "replay_only"
                                               and ctl.arm_id in ex.recording):
            # an RL or GEO row's replay-only control retired for sending still records (`Exploration.recording`):
            # it runs (geo-v1 card section 7; research-director review 2026-12-11 item 1)
            why = f"control {block.control} may not enter on {eng.cfg.account_id}"
        else:
            why = control_match_refusal(arm.spec, ctl.spec)
        if why is not None:
            stops[a] = ("exploration_arm_unqualified", f"{LEARNING_RULE}: {why}", {})
    stops |= _controls(ex, set(stops))
    _stop(eng, ex, stops, None)


class LearningRead(NamedTuple):
    fills: int              # admissible: filled, closed by its own barrier (not censored), net P&L recorded
    censored: int           # filled and closed otherwise (the Friday flat, a kill switch, a moved stop): never in fills
    pnl: float              # cumulative net P&L of every filled close


def read(conn: Any, arm_id: str, cap: float, since: pd.Timestamp | None = None,
         accounts: Collection[str] | None = None) -> LearningRead:
    """`arm_id`'s learning read in this host's ledger, every account, over the fills sent on or after `since` (its
    registration day, quant ruling 2026-11-02 (1)). The P&L sums every filled close; a close without a readable P&L
    counts as a loss at its stop plus its round trip (`cap`, the arm's per-trade cap, when its loss at the stop was
    not recorded). Censored fills are counted apart, never in the 300 (quant ruling (5)). `accounts`: only these
    accounts' rows (the nightly lifecycle reads one broker's accounts; the engine, None, reads every account). ADR
    0097 §7 (b) (quant R1): the P&L, a money bound, counts every closed fill; an unlimited-epoch market-state fill is
    left out of the 300 fills only."""
    from goldbot.engine.exploration import LEDGER, _ns
    from goldbot.research.evidence_exclusions import unlimited_market_state
    where, args = "arm_id = ? AND closed = 1", list[Any]([arm_id])
    if since is not None:
        where, args = where + " AND ts_ns >= ?", [*args, _ns(since)]
    fills, censored, pnl = 0, 0, 0.0
    for t in LEDGER.select(conn, where, tuple(args)):
        if t.fill_price is None or t.exit_utc is None or (accounts is not None and t.account_id not in accounts):
            continue
        if t.pnl is not None:
            pnl += t.pnl
        else:
            pnl -= (t.stop_loss if t.stop_loss is not None else cap) + (t.cost or 0.0)
        if t.censored:
            censored += 1
        elif t.pnl is not None and not unlimited_market_state(t):
            fills += 1
    return LearningRead(fills, censored, pnl)


def loss_cap(arm: Any) -> float | None:
    """The learning arm's loss cap (account currency), None when its block is invalid."""
    block = _block(arm)
    return block.loss_cap_gbp if block is not None else None


def since_of(arm: Any) -> pd.Timestamp | None:
    block = _block(arm)
    return pd.Timestamp(block.since, tz="UTC") if block is not None else None


def read_accounts(eng: Engine, arm: Any) -> tuple[str, ...] | None:
    """The accounts whose ledger rows `arm`'s learning read counts: every account of the host (None), except an rl-v1
    `<ARM>RL` row (`rl_policy`), which shares one id on every variant account and is read on its serving account only
    ("Ledger reads of an `rl_policy` row are per serving account", prereg-amendment-2026-12-01-rl-rows-on-variant-
    accounts.md, quant C1 (c))."""
    return (str(eng.cfg.account_id),) if getattr(arm.spec, "rl_policy", False) is True else None


def refresh(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: read every learning arm not retired and retire it at its read, its loss cap or its end; its
    dedicated control with it. A failed read keeps `learning_ok` False (their entries refused) and is journalled once
    until a read succeeds."""
    minute = now.floor("min")
    if ex.learning_read_at == minute:
        return
    ex.learning_read_at = minute
    from goldbot.engine.exploration_cohort import members
    due = sorted(a for a in ex.arms if ex.arms[a].spec.role == "learning" and a not in ex.retired
                 and a not in members(ex))                       # ADR 0095: a cohort member is read by the cohort
    if not due:
        ex.learning_ok = True
        _stop(eng, ex, _controls(ex, set()), now)
        return
    caps = eng.gate.limits.exploration_arms
    from goldbot.engine import data_arm_kills
    try:
        with ex.db.connection() as conn:
            reads = {a: read(conn, a, caps.get(a, max(caps.values(), default=0.0)), since_of(ex.arms[a]),
                             read_accounts(eng, ex.arms[a]))
                     for a in due}
            kills = {a: data_arm_kills.verdict(eng, ex, conn, ex.arms[a], since_of(ex.arms[a]), now) for a in due}
    except Exception as exc:
        ex.learning_ok = False
        log.warning("learning arms' ledger unreadable (%s): learning entries refused", type(exc).__name__)
        if not ex.learning_warned:
            ex.learning_warned = True
            eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": UNREAD, "arms": due,
                                  "error": type(exc).__name__})
        return
    ex.learning_ok, ex.learning_warned = True, False
    stops: dict[str, tuple[str, str, dict[str, Any]]] = {}
    today = now.tz_convert("UTC").normalize()
    for a in due:
        block = _block(ex.arms[a])
        if block is None:
            stops[a] = ("exploration_arm_unqualified", f"{LEARNING_RULE}: learning block invalid", {})
            continue
        fills, censored, pnl = reads[a]
        ex.learning_loss[a] = max(0.0, -pnl)          # trading-safety L1: `_send` adds open risk and the new trade
        detail: dict[str, Any] = {"fills": fills, "censored": censored, "loss": round(max(0.0, -pnl), 2),
                                  "loss_cap": block.loss_cap_gbp}
        if fills >= LEARNING_READ_FILLS:
            stops[a] = (READ_DUE, f"{LEARNING_RULE}: learning_read_due at {fills} admissible fills", detail)
        elif -pnl >= block.loss_cap_gbp - 1e-9:
            stops[a] = (LOSS_CAP, f"{LEARNING_RULE}: learning_loss_cap {block.loss_cap_gbp:g} reached", detail)
        elif today > pd.Timestamp(block.until, tz="UTC"):
            stops[a] = (EXPIRED, f"{LEARNING_RULE}: learning_expired after {block.until}", detail)
        elif (kill := kills[a]) is not None:
            stops[a] = (kill[0], f"{LEARNING_RULE}: {kill[1]}", {**detail, **kill[2]})
    stops |= _controls(ex, set(stops))
    _stop(eng, ex, stops, now)
