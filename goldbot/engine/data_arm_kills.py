"""The kill rules of the box-learn-v1 take-all data arms that were left to a daily read, automated (ADR 0125 section 7:
arms are "retired automatically ... after 3 disaster-stop exits in 5 session days"; trading-safety M2 and quant F5,
reviews of 2026-12-16; docs/research/ruling-2026-12-16-bxl-evidence.md section 2.7).

Read once a minute by `exploration_learning.refresh`, inside its ledger read (a failed read refuses every learning
entry), for each learning row of the `box_level_break` rule:

* DISASTER_STOP: DISASTER_STOPS (3) exits by the arm's own stop within STOP_SESSIONS (5) consecutive session days. The
  bxl bracket has no stop but the disaster stop D_T, so every stop exit of the ledger is one. So
  is a `broker_close` whose P&L is not readable: the broker closed it and nobody can say it was not the stop.
* TWIN_SILENT: over N consecutive session days, all over, the arm recorded M breaks or more and its
  `learning.control` twin none (TWIN_WINDOWS: M 5 over N 2 at 15m, 5 over 5 at 1h, 6 over 6 at 4h; a healthy random
  ladder has no break on about a quarter of 4h days, so a short window there would stop working twins; quant re-review
  2026-12-17): the arm buys data nobody can compare. Every armed break ends in one `exploration_obs` row (sent,
  refused, NO_RETEST, TARGET_PASSED, or lost on a restart: `level_touch`), so both legs
  are counted there. A window whose twin still has a level armed waits until that level ends, and after a start the
  twin is not judged until the levels lost with the last process are read and recorded (`level_touch.recover`): until
  then nobody knows what it had armed. The other kill and the loss cap never wait on that read.

Both are latches: judged over every window since the block's `since`, from aux.db alone, so a restart finds the same
verdict and a quiet week never lifts it. Lifting one takes a reviewed config change (a later `since`, which also starts
the arm's other reads anew). The arm then retires like at its loss cap (`exploration_learning._stop`): no new entry, its
twin stops with it, every open position keeps every exit."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
import pandas as pd

from goldbot.research.exploration_data import session_day

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration
    from goldbot.engine.runner import Engine

RULE = "box_level_break"
DISASTER_STOP = "exploration_arm_disaster_stops"
TWIN_SILENT = "exploration_arm_twin_not_recording"
DISASTER_STOPS, STOP_SESSIONS = 3, 5


class TwinWindow(NamedTuple):
    """The twin rule of one timeframe: `breaks` (M) of the arm or more in `sessions` (N) session days, none of its twin."""
    breaks: int
    sessions: int


# a change of these is a change of the kill rule: quant signs it before the next read (a timeframe not here raises, so
# the learning entries are refused, never judged on another timeframe's window)
TWIN_WINDOWS = {"15m": TwinWindow(5, 2), "1h": TwinWindow(5, 5), "4h": TwinWindow(6, 6)}
CLOSED_DAYS = ("12-25", "01-01")        # spot gold does not trade: no session day (a half day is one)

Verdict = tuple[str, str, dict[str, Any]]       # (journal action, why, detail)


def applies(arm: Arm) -> bool:
    return arm.spec.role == "learning" and arm.spec.rule == RULE


def _closed(days: list[str]) -> list[str]:
    years = range(int(min(days)[:4]) - 1, int(max(days)[:4]) + 2)
    return [f"{y}-{md}" for y in years for md in CLOSED_DAYS]


def _apart(a: str, b: str) -> int:
    """Session days (Monday to Friday but CLOSED_DAYS) from `a` to `b`: 0 for the same day, 1 for the next one."""
    return int(np.busday_count(a, b, holidays=_closed([a, b])))


def stop_cluster(days: list[str]) -> tuple[str, ...] | None:
    """The first DISASTER_STOPS of the ordered exit `days` (`session_day`) inside STOP_SESSIONS session days."""
    for i in range(len(days) - DISASTER_STOPS + 1):
        if _apart(days[i], days[i + DISASTER_STOPS - 1]) < STOP_SESSIONS:
            return tuple(days[i:i + DISASTER_STOPS])
    return None


def silent_window(breaks: dict[str, tuple[int, int]], today: str, rule: TwinWindow,
                  waiting: frozenset[str] = frozenset()) -> tuple[str, str, int] | None:
    """(first day, last day, the arm's breaks) of the first `rule.sessions` session days, all before `today`, with
    `rule.breaks` breaks of the arm or more and none of its twin; `breaks`: session day -> (the arm's, the twin's).
    `waiting`: the days the twin has a level still armed from."""
    for first in sorted(breaks):
        last = str(np.busday_offset(first, rule.sessions - 1, roll="forward", holidays=_closed([first])))
        window = {d: n for d, n in breaks.items() if first <= d <= last}
        arm = sum(n for n, _ in window.values())
        if last < today and arm >= rule.breaks and not any(n for _, n in window.values()) \
                and not any(first <= d <= last for d in waiting):
            return first, last, arm
    return None


def verdict(eng: Engine, ex: Exploration, conn: Any, arm: Arm, since: pd.Timestamp | None,
            now: pd.Timestamp) -> Verdict | None:
    """The kill rule `arm` has hit since `since`, or None (always None for any other arm). Raises when aux.db cannot
    be read (the caller refuses the learning entries)."""
    if not applies(arm):
        return None
    from goldbot.engine.exploration import STOP_EXIT_REASONS, _ns
    lo = 0 if since is None else _ns(since)
    marks = ",".join("?" * len(STOP_EXIT_REASONS))
    exits = [str(session_day(pd.Timestamp(int(ns), unit="ns", tz="UTC"))) for (ns,) in conn.execute(
        "SELECT exit_ns FROM exploration_trades WHERE arm_id = ? AND closed = 1 AND ts_ns >= ? AND exit_ns IS NOT NULL "
        f"AND json_valid(body) AND (json_extract(body, '$.exit_reason') IN ({marks}) OR (json_extract(body, "
        "'$.exit_reason') = 'broker_close' AND json_extract(body, '$.pnl') IS NULL)) ORDER BY exit_ns",
        (arm.arm_id, lo, *sorted(STOP_EXIT_REASONS)))]
    if (days := stop_cluster(exits)) is not None:
        return DISASTER_STOP, (f"{DISASTER_STOPS} disaster-stop exits within {STOP_SESSIONS} session days "
                               f"({', '.join(days)})"), {"days": list(days), "stops": len(exits)}
    return _twin_silent(eng, ex, conn, arm, lo, now) if ex.level_reads.recovered else None


def _twin_silent(eng: Engine, ex: Exploration, conn: Any, arm: Arm, lo: int, now: pd.Timestamp) -> Verdict | None:
    """TWIN_SILENT for `arm` from `lo` (ns), or None: the one place that says what "its twin is not recording" means."""
    twin = str(arm.spec.learning["control"]) if arm.spec.learning else ""
    breaks = {str(d): (int(a), int(t)) for d, a, t in conn.execute(
        "SELECT session_day, SUM(arm_id = ?), SUM(arm_id = ?) FROM exploration_obs WHERE account_id = ? "
        "AND arm_id IN (?, ?) AND decision_ns >= ? GROUP BY session_day",
        (arm.arm_id, twin, eng.cfg.account_id, arm.arm_id, twin, lo))}
    waiting = frozenset(str(session_day(w.decision_utc)) for w in ex.level_watch if w.arm_id == twin)
    if (hit := silent_window(breaks, str(session_day(now)), TWIN_WINDOWS[arm.tf], waiting)) is not None:
        first, last, n = hit
        return TWIN_SILENT, (f"its twin {twin} recorded no candidate from {first} to {last} while the arm recorded {n} "
                             "breaks"), {"twin": twin, "from": first, "to": last, "breaks": n}
    return None
