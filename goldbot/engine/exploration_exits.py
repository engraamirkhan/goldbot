"""The exits of the exploration arms' positions (`exits`: holds, wall-clock time exits, orphans; each position on its own)
and the names they are judged by, moved verbatim out of `goldbot.engine.exploration` under its line cap
(`test_order_path_guard`). `exploration` re-exports them; callers keep using `exploration.exits`. A test that replaces one
of the checks replaces it here, where `_exit_due` reads it. Exits are never gated."""
from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.config import tf_seconds
from goldbot.engine import exit_guard, long_bars
from goldbot.engine.long_bars import LONG_TFS

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade

log = logging.getLogger("goldbot.engine.exploration")       # the name these lines are logged under since before the move

PREFIX = "explore:"                 # an exploration trade's tag (open trade, order row, journal): never an agent id
COMMENT = "ex"                      # its client order id, and so its MT5 comment, starts with this
HOLD_EXIT = "exploration_hold"      # a 1m/5m arm's hold, on the host clock
ORPHAN_EXIT = "exploration_orphan"  # a position whose arm is not configured: no rule to hold it to, closed at once
EXIT_FAILED = "exploration_exit_failed"     # one position's exit check or close raised (`exits`)
EXIT_FAILED_EVERY_S = 300.0     # the least time between two EXIT_FAILED rows of one position, whatever the fault does
SUB_15M = ("1m", "5m")


def is_exploration(agent_id: str | None) -> bool:
    return bool(agent_id) and str(agent_id).startswith(PREFIX)


def signal_close(client_order_id: str | None) -> pd.Timestamp | None:
    """The signal bar's close an exploration order id carries (`order_id`: ex<arm5>-<epoch10>-<h8>), None otherwise."""
    parts = str(client_order_id or "").split("-")
    if len(parts) != 3 or not parts[0].startswith(COMMENT) or not parts[1].isdigit():
        return None
    return pd.Timestamp(int(parts[1]), unit="s", tz="UTC")


def exits(eng: Engine, now: pd.Timestamp) -> None:
    """Every pass, with a quote or without (`Engine._retry_closes`), whatever the entry state (halted, propose mode,
    exploration switched off): a 1m/5m arm's position held `hold_s` on the host clock (from its fill; after a restart
    the broker's open time) is closed (`HOLD_EXIT`); a 15m+ position of a rule under the Friday cut is closed at its
    wall-clock time exit (`_week_due`, `time_exit`), so is a clock-hold position (`_clock_due`, GD-1 A1's 07:00 UTC),
    a 1d/1w position at its history time exit from its decision
    close (`long_bars.time_exit_due`, BACKLOG 254); a position whose arm is not configured is closed at once
    (`ORPHAN_EXIT`). A refused close stays due and is retried like any close. Never raises.

    Each position is judged on its own (EXITS-PER-POSITION-TRY, trading-safety review 2026-12-24): one whose check or
    close raises is journalled `EXIT_FAILED` (`_exit_failed`) and judged again next pass, and the others go on."""
    try:
        ex = eng.exploration
        at = eng.clock() if eng.cfg.live_clock else now
        held = list(eng.open.items())
        eng._exit_faults = {pid: f for pid, f in eng._exit_faults.items() if pid in eng.open}
    except Exception as exc:
        eng.note_tick_error(exc)
        log.exception("exploration exits failed; retried next pass")
        return
    for pid, tr in held:
        try:
            if not is_exploration(tr.agent_id) or pid in eng._close_due:
                continue
            if (why := _exit_due(eng, ex, tr, at)) is not None:
                eng._try_close(pid, why, now)
            if pid in eng._exit_faults:         # cleared; the time of its last row stands (EXIT_FAILED_EVERY_S)
                eng._exit_faults[pid] = (None, eng._exit_faults[pid][1])
            exit_guard.ok(eng, "exploration exit", pid)
        except Exception as exc:        # noqa: BLE001 - one position never stops the exits of the others
            _exit_failed(eng, pid, tr, now, exc)


def _exit_due(eng: Engine, ex: Exploration | None, tr: OpenTrade, at: pd.Timestamp) -> str | None:
    """The exit of `exits` the exploration position `tr` is due at `at`, None while it holds."""
    from goldbot.engine import exploration_pyramid
    arm = ex.arms.get(tr.agent_id.removeprefix(PREFIX)) if ex is not None else None
    if arm is None:
        return ORPHAN_EXIT
    since = tr.opened_utc or tr.entry_bar_ts
    if arm.adds > 0 and exploration_pyramid.due(eng, arm, tr, at):
        return "time_exit"          # quant Q3: every unit of a group at the group's end
    if arm.tf in SUB_15M:
        return HOLD_EXIT if since is not None and (at - since).total_seconds() >= arm.hold_s else None
    if arm.tf in LONG_TFS and long_bars.time_exit_due(arm.tf, tr.client_order_id, tr.max_bars,
                                                      tf_seconds(eng.cfg.decision_tf), at):
        return "time_exit"          # BACKLOG 254: the history run's exit from the decision close
    return "time_exit" if _week_due(eng, arm, tr, at) or _clock_due(eng, arm, tr, at) else None


def _exit_failed(eng: Engine, pid: int, tr: OpenTrade, now: pd.Timestamp, exc: Exception) -> None:
    """The exit check or close of position `pid` raised: logged and journalled when it starts or its error type changes
    (`Engine._exit_faults`), never on every pass and never twice within EXIT_FAILED_EVERY_S (trading-safety L-3: a fault
    that comes and goes, or changes type, on every pass); one still standing at the end of the interval is told then. The
    position stays open, so the next pass judges it again. Every failure is a tick error (trading-safety M-3, 2026-12-26):
    an arm whose exit fails sends no entry meanwhile."""
    exit_guard.failed(eng, "exploration exit", pid, exc)
    eng.note_tick_error(exc)
    error = type(exc).__name__
    told = eng._exit_faults.get(pid)
    if told is not None and (told[0] == error or 0 <= (now - told[1]).total_seconds() < EXIT_FAILED_EVERY_S):
        return
    eng._exit_faults[pid] = (error, now)
    log.error("exploration exit of position %s failed; judged again every pass", pid, exc_info=exc)
    eng.decisions.append({"ts": now.isoformat(), "agent": tr.agent_id, "action": EXIT_FAILED, "position": pid,
                          "arm": str(tr.agent_id).removeprefix(PREFIX), "error": error})


def _week_due(eng: Engine, arm: Arm, tr: OpenTrade, at: pd.Timestamp) -> bool:
    """A position of a rule under the Friday cut (`arm_rules.follows_friday_cut`; arms-2026-10-25.md 8.14 (2), 8.15)
    at its wall-clock time exit: its signal close (from its order id) plus its hold (`max_bars` decision bars), the
    history run's close of bar i + hold. The bar count alone would run past the week's close: the daily break has no
    decision bars, so a hold counted in bars from a Tuesday ends after Friday's close. Only ever closes earlier."""
    from goldbot.research import arm_rules
    from goldbot.research.arm_rules_weekcut import time_exit_at
    if not arm_rules.follows_friday_cut(arm.spec):
        return False
    signal = signal_close(tr.client_order_id)
    end = time_exit_at(signal, tr.max_bars * tf_seconds(eng.cfg.decision_tf))
    if end is not None and at >= end:
        return True
    # trading-safety LOW (2026-10-26): whatever the hold (a position adopted after a restart with no order row reverts
    # to the uncapped hold), a rule under the cut is never held into the weekend: closed by Friday 16:45 New York of
    # the week it opened in, 15 min before the 17:00 New York weekly close, while a close can still fill
    since = signal if signal is not None else (tr.opened_utc or tr.entry_bar_ts)
    return since is not None and at >= weekend_backstop(pd.Timestamp(since))


def _clock_due(eng: Engine, arm: Arm, tr: OpenTrade, at: pd.Timestamp) -> bool:
    """A position of a clock-hold rule (`arm_rules_clock_hold.WALL_CLOCK_EXIT`; GD-1 A1, prereg-amendment-2026-11-20-
    gd1-asia-learning.md section 3: "time exit at 07:00 UTC") at its wall-clock time exit: its signal close (from its
    order id; after a restart that lost it, its open time) plus its hold (`max_bars` decision bars). The bar count alone
    runs past 07:00 when a decision bar is missing. Only ever closes earlier than the bar count."""
    from goldbot.research.arm_rules_clock_hold import WALL_CLOCK_EXIT
    if arm.spec.rule not in WALL_CLOCK_EXIT:
        return False
    since = signal_close(tr.client_order_id) or tr.opened_utc or tr.entry_bar_ts
    return since is not None and at >= pd.Timestamp(since) + pd.Timedelta(
        seconds=tr.max_bars * tf_seconds(eng.cfg.decision_tf))


WEEKEND_BACKSTOP_S = 15 * 60


def weekend_backstop(since: pd.Timestamp) -> pd.Timestamp:
    """The weekly close (Friday 17:00 America/New_York, DST-aware) of the trading week `since` falls in, less
    WEEKEND_BACKSTOP_S, in UTC. A time after that close (Friday evening to the Sunday reopen) counts as the next week."""
    t = since.tz_convert("America/New_York") if since.tzinfo is not None else since.tz_localize("UTC").tz_convert(
        "America/New_York")
    fri = t.date() + dt.timedelta(days=(4 - t.dayofweek) % 7)      # calendar days: a DST switch never shifts the day
    close = pd.Timestamp(year=fri.year, month=fri.month, day=fri.day, hour=17, tz="America/New_York")
    if t >= close:
        nxt = fri + dt.timedelta(days=7)
        close = pd.Timestamp(year=nxt.year, month=nxt.month, day=nxt.day, hour=17, tz="America/New_York")
    return (close - pd.Timedelta(seconds=WEEKEND_BACKSTOP_S)).tz_convert("UTC")
