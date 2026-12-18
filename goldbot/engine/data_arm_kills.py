"""The kill rules of the box-learn-v1 take-all data arms that were left to a daily read, automated (ADR 0125 section 7:
arms are "retired automatically ... after 3 disaster-stop exits in 5 session days"; trading-safety M2 and quant F5,
reviews of 2026-12-16; docs/research/ruling-2026-12-16-bxl-evidence.md section 2.7), and what a stop of these arms
ends (quant re-review 2026-12-17, BXL-ORDERS-PRECONDITIONS O1).

Read once a minute by `exploration_learning.refresh`, inside its ledger read (a failed read refuses every learning
entry), for each learning row of the `box_level_break` rule:

* TWIN_RETIRED: its `learning.control` twin is retired (the daily review, any runtime retirement; a spec retirement
  of the twin refuses the arm at the start already, `exploration_learning._control_refusal`). Quant LOW 2026-12-17:
  "retire arm AND twin together", whichever leg goes first.
* DISASTER_STOP: DISASTER_STOPS (3) exits by the arm's own stop within STOP_SESSIONS (5) consecutive session days. The
  bxl bracket has no stop but the disaster stop D_T, so every stop exit of the ledger is one. So
  is a `broker_close` whose P&L is not readable: the broker closed it and nobody can say it was not the stop.
* FILL_BELOW_REPLAY (card section A4: "a mean fill-minus-replay gap below -0.3 R over >= 50 fills (broken execution,
  not edge)"; BXL-FILL-REPLAY-KILL-READER): per arm and per broker (card A4, "Evidence is keyed (broker, arm)"; this
  host's broker, `Exploration.broker`), each closed fill's `label_fill_r` minus its r2 replay label (`sim_r`, the S5 /
  replay-parity gap, `exploration_data.fill_replay_pairs`), in exit order; the kill fires at the first n >=
  GAP_MIN_FILLS (50) whose running mean is below GAP_KILL_R (-0.3). A fill whose replay never entered (`no_entry`:
  target_passed, card erratum 40) is left out and counted; a fill not yet labelled waits for its label; a label void,
  quarantined or written under another rule than touch-anchor-1 never counts (`read_obs`'s rules). With no fill (the
  rows are replay_only today) it can never fire.
* TWIN_SILENT: over N consecutive session days, all over, the arm recorded M breaks or more and its
  `learning.control` twin none (TWIN_WINDOWS: M 5 over N 2 at 15m, 5 over 5 at 1h, 6 over 6 at 4h; a healthy random
  ladder has no break on about a quarter of 4h days, so a short window there would stop working twins; quant re-review
  2026-12-17): the arm buys data nobody can compare. Every armed break ends in one `exploration_obs` row (sent,
  refused, NO_RETEST, TARGET_PASSED, or lost on a restart: `level_touch`), so both legs
  are counted there. A window whose twin still has a level armed waits until that level ends, and after a start the
  twin is not judged until the levels lost with the last process are read and recorded (`level_touch.recover`): until
  then nobody knows what it had armed. The other kills and the loss cap never wait on that read.

All are latches: judged over every window since the block's `since`, from aux.db alone, so a restart finds the same
verdict and a quiet week never lifts it. Lifting one takes a reviewed config change (a later `since`, which also starts
the arm's other reads anew). The arm then retires like at its loss cap (`exploration_learning._stop`): no new entry, its
twin stops with it, every open position keeps every exit.

Orders only (O1: "a disaster-stop, loss-cap or 300-fill stop ends orders only, and the arm and its twin keep recording
replay-only to end_utc and across a restart"): every runtime stop of either leg (these kills, the loss cap, the 300
fills, the daily review's retirement that stops the twin with it) puts BOTH legs in `Exploration.recording`
(`recording_after_stop`, called by `exploration_learning._stop`), journalled REPLAY_ONLY once each. Retired, so
`_send` refuses them before anything; recording, so `exploration.silent` is False and each break is still armed and
recorded blocked `replay_only` at its touch (`level_touch._fire` -> `exploration._replay`, entry_ref_ns from the
touch), never queued. Recording ends with the rule itself: no candidate is decided at or after the row's `end_utc`
(`arm_rules_box_level`). After a restart the stop is judged again from aux.db at the first read, so both legs record
again from then on (until that read succeeds the learning entries are refused, `learning_unread`, and each leg's
breaks still get their row)."""
from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
import pandas as pd

from goldbot.research.exploration_data import LEVEL_LABEL_RULE, REPLAY_V2, session_day

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration
    from goldbot.engine.runner import Engine

RULE = "box_level_break"
DISASTER_STOP = "exploration_arm_disaster_stops"
TWIN_SILENT = "exploration_arm_twin_not_recording"
TWIN_RETIRED = "exploration_arm_twin_retired"
FILL_BELOW_REPLAY = "exploration_arm_fill_below_replay"
REPLAY_ONLY = "exploration_arm_stopped_replay_only"     # a stopped leg records on (O1), journalled once each
DISASTER_STOPS, STOP_SESSIONS = 3, 5
# card section A4, a change of either is a change of the kill rule (quant signs it first)
GAP_MIN_FILLS, GAP_KILL_R = 50, -0.3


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


def _twin(arm: Arm) -> str:
    return str(arm.spec.learning["control"]) if arm.spec.learning else ""


def recording_after_stop(eng: Engine, ex: Exploration, stopped: Collection[str]) -> frozenset[str]:
    """O1 (module docstring): the arms that record replay-only after a stop of `stopped`: for each data arm stopped, it
    and its twin; for each twin stopped, it and the data arm it serves. Both legs or neither (one leg is no contrast):
    each must be one the engine could record at its start (`Exploration.recording`'s other conditions: configured
    here, a live timeframe, not 1d/1w, not hash-refused, not kept from its last good row) and not deregistered.
    Nothing for any other arm."""
    from goldbot.engine.long_bars import LONG_TFS
    live = set(eng.cfg.timeframes_live)

    def recordable(a: str) -> bool:
        return a in ex.arms and ex.arms[a].tf in live and ex.arms[a].tf not in LONG_TFS \
            and a not in ex.cfg.hash_refused and a not in ex.cfg.invalid and a not in ex.deregistered

    pairs = {(a, _twin(arm)) for a, arm in ex.arms.items() if applies(arm)}
    return frozenset(leg for arm, twin in pairs if {arm, twin} & set(stopped) and recordable(arm) and recordable(twin)
                     for leg in (arm, twin))


def gap_breach(gaps: Sequence[float]) -> tuple[int, float] | None:
    """(n, running mean) at the first n >= GAP_MIN_FILLS of `gaps` (fill minus replay, R, in exit order) whose running
    mean is below GAP_KILL_R, or None. "Below": a mean of exactly -0.3 R is not (1e-9 absorbs float noise)."""
    total = 0.0
    for n, g in enumerate(gaps, start=1):
        total += g
        if n >= GAP_MIN_FILLS and total / n < GAP_KILL_R - 1e-9:
            return n, total / n
    return None


def fill_gaps(conn: Any, arm_id: str, broker: str, lo: int) -> tuple[list[float], int]:
    """(fill minus replay of each labelled closed fill of `arm_id` on `broker` decided at or after `lo` (ns), in exit
    order; the fills left out because their replay never entered). The r2 label as `read_obs` reads it: not void, not
    quarantined, and a level-touch row's only under LEVEL_LABEL_RULE."""
    gaps: list[float] = []
    no_entry = 0
    for gap, none in conn.execute(
            "SELECT o.label_fill_r - r.sim_r, r.no_entry FROM exploration_obs o JOIN exploration_replay r "
            "ON r.candidate_id = o.candidate_id AND r.replay_version = ? LEFT JOIN exploration_label_void v "
            "ON v.candidate_id = o.candidate_id AND v.replay_version = r.replay_version WHERE o.arm_id = ? "
            "AND o.broker = ? AND o.decision_ns >= ? AND o.label_fill_r IS NOT NULL AND o.quarantine IS NULL "
            "AND v.candidate_id IS NULL AND (o.entry_ref_ns IS NULL OR r.label_rule = ?) "
            "ORDER BY o.exit_ns, o.candidate_id", (REPLAY_V2, arm_id, broker, lo, LEVEL_LABEL_RULE)):
        if none is not None:
            no_entry += 1
        else:
            gaps.append(float(gap))
    return gaps, no_entry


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
    if (twin := _twin(arm)) in ex.retired:
        return TWIN_RETIRED, f"its twin {twin} is retired: arm and twin stop together", {"twin": twin}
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
    gaps, no_entry = fill_gaps(conn, arm.arm_id, ex.broker, lo)
    if (hit := gap_breach(gaps)) is not None:
        n, mean = hit
        return FILL_BELOW_REPLAY, (f"mean fill minus replay {mean:+.3f} R over its first {n} fills on {ex.broker}, "
                                   f"below {GAP_KILL_R} R (broken execution)"), \
            {"fills": n, "mean_gap_r": round(mean, 4), "broker": ex.broker, "replay_no_entry": no_entry}
    return _twin_silent(eng, ex, conn, arm, lo, now) if ex.level_reads.recovered else None


def _twin_silent(eng: Engine, ex: Exploration, conn: Any, arm: Arm, lo: int, now: pd.Timestamp) -> Verdict | None:
    """TWIN_SILENT for `arm` from `lo` (ns), or None: the one place that says what "its twin is not recording" means."""
    twin = _twin(arm)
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
