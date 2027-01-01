"""Engine and loop health checks: engine state, loop heartbeat, tick errors, failed orders."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.data.timeutil import heartbeat_problem
from goldbot.execution.classifier import class_mismatch
from goldbot.execution.not_confirmed import AMBIGUOUS_ALERT_S, health_line
from goldbot.ops.checks._base import (
    ENGINE_FAIL_S,
    ENGINE_WARN_S,
    FAILED_ORDER_WINDOW_H,
    HEALTH_CLOCK_AHEAD_S,
    LOOP_FAIL_S,
    LOOP_STARTING_FAIL_S,
    LOOP_WARN_S,
    QUOTE_INVALID_FAIL_S,
    AccountRef,
    Check,
    Status,
    WindowCache,
    _age,
    _ahead_s,
    _cached_window,
    _epoch,
    _market_open_throughout,
    _part_files,
    _read_json,
    _worst,
    log,
)
from goldbot.ops.checks.registry import BLOCK_ACCOUNT, BLOCK_TAIL, register_check
from goldbot.ops.watchdog import loop_heartbeat_path
from goldbot.risk.supervisor import REAL_MONEY_MISMATCH, engine_fault

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext


@register_check("account", block=BLOCK_ACCOUNT, pos=10)
def check_engine(ctx: HealthContext, account_id: str) -> Check:
    name = f"engine:{account_id}"
    f = ctx.state_dir / f"engine_{account_id}.json"
    market = _market_open_throughout(ctx, ENGINE_FAIL_S)
    if not f.exists():
        return Check(name=name, status="fail" if market else "warn", reason=f"no engine_{account_id}.json (engine never ran)")
    try:
        e = _read_json(f)
    except (ValueError, OSError) as exc:
        return Check(name=name, status="fail", reason=f"engine state unreadable: {exc}")
    bad = engine_fault(e) if isinstance(e, dict) else "the file"
    if bad is not None:                      # the supervisor's rule: a null, string, bool, NaN or infinite number
        return Check(name=name, status="fail", reason=f"engine state unreadable: {bad} is not a finite number")
    parts: list[str] = []
    statuses: list[Status] = []
    age = _epoch(ctx.now) - float(e.get("ts", 0))
    ahead = _ahead_s(float(e.get("ts", 0)), ctx)
    if ahead > HEALTH_CLOCK_AHEAD_S:         # whatever the market: a future stamp proves nothing (found 2026-10-16)
        statuses.append("fail")
        parts.append(f"state stamped {_age(ahead)} ahead of this server's clock (clock fault or bad write): it cannot "
                     "show the engine runs, and the supervisor halts entries on every account (engine_heartbeat_future)")
    elif not market:
        parts.append(f"market closed, state {_age(age)} old")
    elif age > ENGINE_FAIL_S:
        statuses.append("fail")
        parts.append(f"state {_age(age)} old (> {ENGINE_FAIL_S // 60} min while the market is open)")
    elif age > ENGINE_WARN_S:
        statuses.append("warn")
        parts.append(f"state {_age(age)} old")
    else:
        parts.append(f"state {_age(age)} old")
    # HOTLOAD-LEARNING-EVIDENCE (goldbot/engine/arm_registry.py): rows nothing loads an arm from, so nothing is at risk;
    # they came from outside the code, so someone must see them
    if isinstance(left := e.get("arm_registry_not_loaded"), dict):
        statuses.append("warn")
        n = left.get("rows")
        parts.append(f"aux.db arm_registry could not be read at the start ({left.get('error')}); no arm loads from it"
                     if n is None else f"aux.db arm_registry holds {n} row{'' if n == 1 else 's'} "
                     f"({', '.join(map(str, left.get('arms') or []))}): no arm loads from it")
    if e.get("startup_error"):              # the engine refused to start (review LOW-A): name the cause
        statuses.append("fail")
        parts.append(f"engine refused to start: {e['startup_error']}")
    stage = str(e.get("stage", "unknown"))
    if stage == "halted":
        statuses.append("fail")
        parts.append("stage HALTED (drawdown stage 2): no entries until re-armed")
        if e.get("rearm_refused"):
            parts.append(f"last re-arm refused: {e['rearm_refused']}")
    elif stage == "size_down":
        statuses.append("warn")
        parts.append("stage size_down")
    else:
        parts.append(f"stage {stage}")
    stale_tick = ctx.settings.risk.stale_tick_seconds if ctx.settings is not None else 20
    tick_age = float(e.get("last_tick_age_s") or 0.0)
    if market and tick_age > stale_tick:
        statuses.append("warn")
        parts.append(f"last tick {_age(tick_age)} old (> {stale_tick} s)")
    if market and e.get("stale_bars"):
        statuses.append("warn")
        parts.append("last bar older than one decision period: entries blocked")
    # broker reads failing (MT5 positions_get / history_deals_get returning None): a warning from the first failure,
    # a FAIL (alerted on Telegram) after risk.positions_unreadable_alert in a row
    unreadable = int(e.get("positions_unreadable") or 0)
    alert_after = ctx.settings.risk.positions_unreadable_alert if ctx.settings is not None else 5
    if unreadable:
        statuses.append("fail" if unreadable >= alert_after else "warn")
        parts.append(f"broker positions/deals unreadable {unreadable} time(s) in a row (terminal fault?): entries "
                     f"blocked, exits retried every tick, closes not confirmed until it reads again")
    # PR #494 safety MEDIUM-3: open trades of an agent whose model was refused or dropped at reload
    no_model = e.get("open_without_model") or []
    if no_model:
        statuses.append("warn")
        parts.append(f"open position(s) {', '.join(map(_ticket, no_model))} of an agent with no served model: no "
                     "blackout re-score; broker stop/target and exit policy still manage them")
    # trading-safety R1 (engine/terminal_account.py): the terminal is logged in to another account than this engine's
    moved = e.get("terminal_account_changed")
    if moved:
        statuses.append("fail")
        parts.append(f"MT5 terminal not on this account ({moved}): entries refused, nothing read from the other "
                     "account, open trades keep their broker stops; log the terminal back in to this account")
    other_dq = [c for c in e.get("dq_checks") or [] if c != "positions_unreadable"]
    if e.get("dq_error") and (other_dq or not unreadable):
        statuses.append("fail")
        checks = ", ".join(other_dq) or "stale feed"
        parts.append(f"data-quality error ({checks}): entries blocked")
    # backlog 155 (engine/history.py): the engine's history could not be read from the store, or came back short
    hb = e.get("history_backfill") if isinstance(e.get("history_backfill"), dict) else {}
    if hb.get("read_error"):
        statuses.append("fail")
        parts.append(f"the store read of the engine's history failed ({hb['read_error']}): every entry refused "
                     "(history_read), exits run; re-read every 30 min, read the engine log")
    short = hb.get("read_short")
    if isinstance(short, dict):
        statuses.append("fail")
        parts.append(f"the engine's history holds {short.get('bars')} 1m bars of the {short.get('min')} a warm start "
                     "needs: every entry refused (history_short) until it does; is the store synced?")
    warnings, late_note = late_minutes(e.get("dq_warnings") or [])
    for w in warnings:
        statuses.append("warn")
        parts.append(f"data-quality warning: {w}")
    if late_note:
        parts.append(late_note)
    # design (D10): bars close by clock at close + grace; a broker clock off the wall clock by more than the grace
    # closes bars before their last ticks (dropped from the live bars as late ticks). A warning only: no entry block
    skew, grace = e.get("clock_skew_s"), float(e.get("bar_close_grace_s") or 1.5)
    if market and skew is not None and abs(float(skew)) > grace:
        statuses.append("warn")
        parts.append(f"broker clock skew {float(skew):+.1f} s vs the wall clock exceeds the {grace:g} s bar-close grace: "
                     f"bars may close before their last ticks ({int(e.get('late_ticks') or 0)} late tick(s) so far)")
    since = e.get("quote_invalid_since")
    if since and _market_open_throughout(ctx, QUOTE_INVALID_FAIL_S):
        invalid_s = (ctx.now - pd.Timestamp(since)).total_seconds()
        if invalid_s >= QUOTE_INVALID_FAIL_S:
            statuses.append("fail")
            parts.append(f"quotes invalid for {_age(invalid_s)} (NaN, crossed or unreadable; > {QUOTE_INVALID_FAIL_S} s): "
                         "entries blocked; decided closes, the kill switch, time exits and the Friday flatten still run "
                         "on the host clock, stops rest with the broker")
    for status, text in _closes_stuck(e, age):
        statuses.append(status)
        parts.append(text)
    faults = _exits_failing(e, age)
    for status, text in faults:
        statuses.append(status)
        parts.append(text)
    if e.get("tick_error"):
        status, text = _tick_error_block(ctx, e)
        statuses.append(status)
        parts.append(text)
    lost = e.get("closed_records_lost") or []
    if lost:
        statuses.append("fail")
        parts.append(f"closed-trade record LOST for position(s) {', '.join(map(_ticket, lost))} after repeated write "
                     f"failures: the phase gates and stop rule undercount (details in the engine log)")
    # BACKLOG 72: an order the broker neither filled nor refused, unresolved for 10 minutes or more (the engine keeps
    # looking and refuses entries meanwhile): a warning, so the owner checks MT5 for an open trade and its stop
    uo = e.get("unconfirmed_orders")
    if isinstance(uo, dict) and int(uo.get("count") or 0) > 0 and float(uo.get("oldest_age_s") or 0.0) >= AMBIGUOUS_ALERT_S:
        statuses.append("warn")
        parts.append(health_line(int(uo["count"]), _age(float(uo["oldest_age_s"])), str(uo.get("symbol") or "XAUUSD")))
    cls = str(e.get("account_class") or "unknown")
    if e.get("mode", "paper") != "paper":
        if cls == "unknown":
            statuses.append("warn")
            parts.append("account class unknown: entries blocked until the nightly classifier reads raw or standard")
        elif cls == "standard":
            parts.append("account class standard: 15m families off except session_open, edge must exceed 1.5x cost")
        declared, measured = e.get("account_class_declared"), e.get("account_class_measured")
        if declared in ("raw", "standard") and measured == "unreadable":
            statuses.append("warn")
            parts.append(f"declared {declared}, classifier file unreadable: trading as standard until it is fixed")
        elif class_mismatch(declared, measured):
            statuses.append("warn")
            parts.append(f"declared {declared}, measured {measured}: check the account type "
                         f"(the stricter class is in force)")
    b = e.get("blackout")
    if isinstance(b, dict) and b:
        parts.append(f"news blackout: {b.get('title', '?')}")
    return Check(name=name, status=_worst(statuses), reason="; ".join(parts))


CLOSE_DUE_FAIL_S = 5 * 60   # a decided close not filled after this long with its market open FAILs


def _ticket(pid: Any) -> str:
    """A position in an alert: its ticket's last four digits, enough to find it in the terminal. The alert log drops a
    whole reason that carries a run of six digits, as it would a login (goldbot/ops/alert_log.py)."""
    text = str(pid)
    return text if len(text) <= 4 else f"...{text[-4:]}"


def _closes_stuck(e: dict[str, Any], age_s: float) -> list[tuple[Status, str]]:
    """The closes the engine decided and could not get filled for more than CLOSE_DUE_FAIL_S of open market, of every
    book (`closes_due_since`, engine/close_retry.py `published`). The age is the engine's when it wrote the state; a
    state older than CLOSE_DUE_FAIL_S says nothing about now (no engine runs: the state's age and `engine_loop` report
    that). A position already gone at the broker WARNs apart: nothing is open, only its exit deal is awaited. What cannot
    be read never reads as nothing stuck: a WARN, and a FAIL when the engine could not say while closes are due. A row
    that cannot be read never hides another."""
    if "closes_due_since" not in e or age_s > CLOSE_DUE_FAIL_S:
        return []
    rows = e["closes_due_since"]
    if not isinstance(rows, list):
        books = e.get("books")
        due = bool(e.get("closes_due")) or (isinstance(books, dict) and any(
            isinstance(b, dict) and b.get("closes_due") for b in books.values()))
        return [("fail" if due else "warn",
                 "how long the decided closes have been due cannot be read" + (
                     " while closes are due: check the open positions in the terminal (RUNBOOK, closes not filled)"
                     if due else " (nothing is due in the books): see the engine log"))]
    stuck: list[tuple[float, str]] = []
    gone: list[tuple[float, str]] = []
    unread = 0
    for r in rows:
        try:
            if r["open_since"] is None:             # its market is closed: the close goes out when it opens
                continue
            due_s = float(e["ts"]) - pd.Timestamp(r["open_since"]).timestamp()
            if due_s > CLOSE_DUE_FAIL_S:
                (gone if r.get("gone") else stuck).append(
                    (due_s, f"{_ticket(r['position'])} {r['symbol']} {r['action']}"))
        except (KeyError, TypeError, ValueError):
            unread += 1
    out: list[tuple[Status, str]] = []
    if stuck:
        out.append(("fail", f"{len(stuck)} decided close(s) not filled for up to {_age(max(stuck)[0])} of open market "
                            f"({_named(stuck)}): close them by hand in the terminal if this persists (RUNBOOK, closes "
                            "not filled); the engine keeps sending them, the broker's stops rest meanwhile"))
    if gone:
        out.append(("warn", f"{len(gone)} decided close(s) of a position already gone at the broker ({_named(gone)}): "
                            f"nothing to close, its exit deal has not shown for {_age(max(gone)[0])}, the engine keeps "
                            "looking"))
    if unread:
        out.append(("warn", f"{unread} due close(s) in the engine state cannot be read: see the engine log"))
    return out


EXIT_FAULT_FAIL_S = 5 * 60  # a position with a failing exit step for this long FAILs


def _exits_failing(e: dict[str, Any], age_s: float) -> list[tuple[Status, str]]:
    """The positions whose exit step raised EXIT_FAULT_FAIL_S ago or longer and has not succeeded since, in every book
    (`exit_faults`, engine/exit_guard.py `published`); judged at the state write, as `_closes_stuck` is. A closed market is
    no excuse: the step has not run, and entries stay blocked. What cannot be read WARNs and hides no other row."""
    if "exit_faults" not in e or age_s > CLOSE_DUE_FAIL_S:
        return []
    rows = e["exit_faults"]
    if not isinstance(rows, list):
        return [("warn", "the failing exit steps cannot be read: see the engine log")]
    old: list[tuple[float, str]] = []
    unread = 0
    for r in rows:
        try:
            for_s = float(e["ts"]) - pd.Timestamp(r["since"]).timestamp()
            steps = ", ".join(f"{step} ({error})" for step, error in sorted(r["steps"].items()))
            arm = str(r["agent"] or "no arm known").removeprefix("explore:")
            if for_s >= EXIT_FAULT_FAIL_S:
                old.append((for_s, f"{_ticket(r['position'])} {r['symbol']} {arm} {steps}"))
        except (AttributeError, KeyError, TypeError, ValueError):
            unread += 1
    out: list[tuple[Status, str]] = []
    if old:
        out.append(("fail", f"exit step failing: {_named(old)}, for up to {_age(max(old)[0])}: entries blocked until it "
                            "succeeds or the position is gone; the broker's stops rest (RUNBOOK, exit step failing)"))
    if unread:
        out.append(("warn", f"{unread} failing exit step(s) in the engine state cannot be read: see the engine log"))
    return out


def _named(rows: list[tuple[float, str]]) -> str:
    """The five longest standing, and how many more."""
    rows = sorted(rows, reverse=True)
    return ", ".join(text for _, text in rows[:5]) + (f" and {len(rows) - 5} more" if len(rows) > 5 else "")


LATE_MINUTES_WARN = 3       # SRE plan item 8: more late broker minutes than this in the engine's dq window warn


def late_minutes(dq_warnings: list[Any]) -> tuple[list[str], str | None]:
    """(warnings that still warn, an info note) from the engine's `dq_warnings` (SRE plan item 8, alert fatigue: on
    11-25 all 3 engine WARNs were one late broker minute that was then replaced). A sampled minute standing in for a
    late broker bar (`broker_bar_late`) and its replacement (`broker_bar_replaced`) are the design working
    (engine/broker_bars.py: the sampled bar is what the engine always used; a decision taken on it stands), so up to
    LATE_MINUTES_WARN late minutes in the window read as an info note; a burst above it still warns, as does every
    other warning. Steady state is 0 WARN, so a real one is not missed."""
    keep: list[str] = []
    late = replaced = 0
    for w in dq_warnings:
        text = str(w)
        check, _, detail = text.partition(": ")
        if check in ("broker_bar_late", "broker_bar_replaced"):
            try:
                n = int(detail.split(" ", 1)[0])
            except ValueError:
                keep.append(text)
                continue
            if check == "broker_bar_late":
                late += n
            else:
                replaced += n
            continue
        keep.append(text)
    if late > LATE_MINUTES_WARN:
        keep.append(f"broker_bar_late: {late} late broker minute(s) in the window (> {LATE_MINUTES_WARN}): the "
                    "broker's 1m bars are lagging, sampled bars stand in")
        return keep, None
    if late or replaced:
        pending = max(late - replaced, 0)        # SRE review L2: the unreplaced ones named on their own
        return keep, (f"{late} late broker minute(s): {replaced} replaced by the broker's bar, {pending} still "
                      "sampled (info)")
    return keep, None


@register_check("account", block=BLOCK_ACCOUNT, pos=11)
def check_real_money_mismatch(ctx: HealthContext, account_id: str) -> Check | None:
    """ADR 0106 (fail closed): an account that may move real money "must start with the owner's real-money limits on".
    An engine that found them off forced them on and runs wound down; its state file says so (`wind_down`, written by
    ops/services/engine.py). A FAIL of its own name, whatever the market, so the Telegram alert is never merged into an
    engine:<account> FAIL already told. None for every other engine; an unreadable file is engine:<account>'s."""
    try:
        e = _read_json(ctx.state_dir / f"engine_{account_id}.json")
    except (ValueError, OSError):
        return None
    why = str(e.get("wind_down") or "") if isinstance(e, dict) else ""
    if not why.startswith(REAL_MONEY_MISMATCH):
        return None
    return Check(name=f"{REAL_MONEY_MISMATCH}:{account_id}", status="fail", reason=(
        f"engine started wound down: {why.removeprefix(REAL_MONEY_MISMATCH).lstrip(': ')}. The limits were forced on, "
        "entries refused, exits run; correct the account's limits (ops/services/engine.py engine_limits) and restart "
        "the engine"))


@register_check("account", block=BLOCK_ACCOUNT, pos=12)
def check_stop_coverage(ctx: HealthContext, account_id: str) -> Check | None:
    """stop_coverage:<account>: the share of open positions that carry a broker-side stop NOW (plan S5: "SL coverage
    is the main real guarantee under no-limits"), from the engine's `open_risk_positions` (every position the broker
    reported this pass, with its `sl`). A stop that rests with the broker survives the engine, the bridge and the
    brain; nothing else does.
    * Any position without a finite positive stop FAILs, split by owner (SRE review of #456 M3): the engine's own
      (it re-sends a stop it knows at reconcile) and foreign ones (`foreign_positions`: another magic, a manual trade;
      the engine never touches them, so the stop is set in MT5). A new order carries its stop in the same request, so a
      gap is never a normal transient; the alert loop's confirm_polls is the "more than one pass" hysteresis.
    * Coverage is UNKNOWN, a WARN, never "no open position" (SRE review H2): while the broker's positions are unreadable
      (`positions_unreadable`; the engine then publishes an empty list), when the engine counted more open positions
      than it listed, or when engine_<account>.json is older than ENGINE_WARN_S with the market open.
    Nothing before the engine publishes the rows (an older engine or a torn file: check_engine reports those)."""
    f = ctx.state_dir / f"engine_{account_id}.json"
    try:
        e = _read_json(f)
        rows = e.get("open_risk_positions")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(rows, list):
        return None
    name = f"stop_coverage:{account_id}"
    try:
        age = _epoch(ctx.now) - float(e.get("ts", 0))
    except (TypeError, ValueError):
        age = float("inf")
    counted = e.get("open_positions")
    unknown: str | None = None
    if int(e.get("positions_unreadable") or 0):
        unknown = "the broker's positions are unreadable"
    elif isinstance(counted, int) and counted > len(rows):
        unknown = f"the engine counts {counted} open position(s) but listed {len(rows)}"
    elif age > ENGINE_WARN_S and _market_open_throughout(ctx, ENGINE_WARN_S):
        unknown = f"engine state {_age(age)} old"
    if unknown is not None:
        return Check(name=name, status="warn", reason=f"stop coverage unknown: {unknown}; check MT5 for open "
                                                      "positions without a stop")
    if not rows:
        return Check(name=name, status="ok", reason="no open position")

    def stopped(r: Any) -> bool:
        try:
            sl = float(r.get("sl"))
        except (TypeError, ValueError, AttributeError):
            return False
        return math.isfinite(sl) and sl > 0
    foreign = {str(x) for x in (e.get("foreign_positions") or [])}
    bare = [str(r.get("position_id")) if isinstance(r, dict) else "?" for r in rows if not stopped(r)]
    covered = len(rows) - len(bare)
    head = f"{covered} of {len(rows)} open position(s) carry a broker stop"
    if not bare:
        return Check(name=name, status="ok", reason=head)
    own, other = [p for p in bare if p not in foreign], [p for p in bare if p in foreign]
    parts = [head]
    if own:
        parts.append(f"NO STOP on own {', '.join(map(_ticket, own))}: the engine re-sends a stop it knows at reconcile; if it "
                     "persists, set it in MT5 now")
    if other:
        parts.append(f"NO STOP on foreign (other magic or manual) {', '.join(map(_ticket, other))}: the engine never touches it; "
                     "set the stop in MT5 now")
    return Check(name=name, status="fail", reason="; ".join(parts))


TICK_ERROR_CURRENT_S = 120             # a tick error this recent is current: the cause may still be there
TICK_ERROR_DECISION_S = 15 * 60         # the engine's decision period (EngineConfig.decision_tf, pinned by a test)
TICK_ERROR_STUCK_S = 2 * TICK_ERROR_DECISION_S + 5 * 60   # a block older than this has missed its clean bar


def _tick_error_block(ctx: HealthContext, e: dict[str, Any]) -> tuple[Status, str]:
    """engine:<account> on a set `tick_error` (incident 2026-11-04: one BridgeUnavailable blip kept the check at FAIL
    for 12+ minutes while the engine passed every minute). Design rule: the engine blocks entries until a whole
    decision bar closes clean, exits unaffected; that block clears by itself, so health FAILs only while the error is
    current: one in the last TICK_ERROR_CURRENT_S, or a block (`tick_error_since`, else the last error) older than
    TICK_ERROR_STUCK_S while the market was open throughout (errors repeating, so no clean bar closes). Otherwise WARN
    with the age shown; tick_errors:<account> announces each error on its own."""
    def stamp(key: str) -> pd.Timestamp | None:
        try:
            ts = pd.Timestamp(e[key]) if e.get(key) else None
        except (ValueError, TypeError):
            return None
        return None if ts is None else ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    last = stamp("last_tick_error_at")
    since = stamp("tick_error_since") or last
    what = f"tick error ({e.get('tick_error_detail') or 'unknown'})"
    tail = "entries blocked until a decision bar closes clean, exits unaffected (details in the engine log)"
    if e.get("exit_faults"):               # EXIT-FAULT-ESCALATION: no clean bar ends that block (`_exits_failing`)
        tail = "entries blocked until that exit step succeeds, the other exits go on (details in the engine log)"
    if last is None or since is None:      # an engine that does not date its errors: as before
        return "fail", f"{what}: the engine logged it and carries on; {tail}"
    last_s, since_s = (ctx.now - last).total_seconds(), (ctx.now - since).total_seconds()
    if not e.get("exit_faults") and since_s > TICK_ERROR_STUCK_S and _market_open_throughout(ctx, TICK_ERROR_STUCK_S):
        return "fail", (f"{what} repeating: entries blocked for {_age(since_s)} with no clean decision bar, last error "
                        f"{_age(last_s)} ago; exits unaffected (details in the engine log)")
    status: Status = "fail" if last_s <= TICK_ERROR_CURRENT_S else "warn"
    return status, f"{what} {_age(last_s)} ago: the engine carries on; {tail}"


# what the owner's halt alone makes of entry_status:<account>: a warning, as owner_halt (the owner chose it)
OWNER_ONLY_BLOCKS = frozenset({"owner_halt"})


@register_check("account", block=BLOCK_ACCOUNT, pos=15)
def check_entry_status(ctx: HealthContext, account_id: str) -> Check:
    """entry_status:<account>: the dashboard's own entry status, built by the same builder as /api/accounts and
    Telegram /status (goldbot/api/entry_status.py statuses_from_state, enabled accounts only), so `goldbot run health`
    shows exactly what the dashboard banner shows. Reporting only: the engine applies every rule itself.

    Severity: OPEN, PARTIAL (a strategy throttled) and WAITING (every reason clears by itself: market closed, a
    blackout, a cap that resets) are ok; BLOCKED only by the owner's halt warns, as owner_halt does; BLOCKED for any
    other reason (engine not reporting, a supervisor or drawdown halt, status unknown) fails. An enabled account with
    no engine report warns: the dashboard shows no status for it and engine:<account> already fails it while the
    market is open."""
    # lazily: goldbot/api/entry_status.py imports goldbot.ops.health
    from goldbot.api.entry_status import statuses_from_state
    name = f"entry_status:{account_id}"
    rows = statuses_from_state(ctx.state_dir, ctx.now, ctx.settings, accounts=[a.account_id for a in ctx.accounts])
    s = next((s for acct, _, s in rows if acct == account_id), None)
    if s is None:
        return Check(name=name, status="warn", reason="no engine report: the dashboard shows no entry status for it")
    reason = f"{s.state.upper()}: " + ("; ".join(b.text for b in s.blocks) if s.blocks else s.headline)
    status: Status = "ok"
    if s.state == "blocked":
        status = "warn" if {b.code for b in s.blocks if b.kind == "act"} <= OWNER_ONLY_BLOCKS else "fail"
    return Check(name=name, status=status, reason=reason[:600])


# multi-instrument demo (lane L4; UI spec 2026-11-02): amber states of one symbol, in the owner's words
SYMBOL_WARN_WORDS = {"terms_missing": "terms not loaded: entries refused, exits still close",
                     "stale": "price feed stale: entries refused, exits still close",
                     # incident 2026-11-02: the terms are there; only the swap cannot be priced
                     "swap_unknown": "swap not priced: entries refused, exits still close"}


@register_check("account", block=BLOCK_ACCOUNT, pos=17)
def check_symbols(ctx: HealthContext, account_id: str) -> Check | None:
    """symbols:<account>, only on an engine that reports its symbols (`symbols` in engine_<account>.json, a
    multi-instrument account; a single-symbol engine reports nothing new here). WARN when a symbol's terms are not
    loaded or its feed is stale (its entries are refused; exits still close, account-wide); a closed market, a
    disabled symbol and a spent group cap are the gate working and stay OK, counted in the reason. FAIL only on
    `unbooked_positions` (trading-safety review of #310, M3): a position on a symbol no book trades counts in no
    exposure, so every entry on the account is refused until it is closed or given a book. Otherwise the account-wide
    engine and entry_status checks judge the engine itself. Reporting only."""
    from goldbot.api.instruments_view import entry_symbols  # lazily: it reads the instrument registry
    f = ctx.state_dir / f"engine_{account_id}.json"
    try:
        e = _read_json(f) if f.exists() else None
    except (ValueError, OSError):
        return None                                  # engine:<account> reports an unreadable file
    if not isinstance(e, dict) or not isinstance(e.get("symbols"), dict):
        return None
    rows = entry_symbols(e)
    name = f"symbols:{account_id}"
    can = sum(1 for s in rows if s.state == "can_enter")
    bad = [s for s in rows if s.state in SYMBOL_WARN_WORDS]
    summary = f"{can} of {len(rows)} can enter"
    unbooked = e.get("unbooked_positions")
    if isinstance(unbooked, list) and unbooked:
        syms = sorted({str(p.get("symbol")) for p in unbooked if isinstance(p, dict)})
        return Check(name=name, status="fail",
                     reason=(f"{len(unbooked)} open position(s) on symbols this engine does not trade "
                             f"({', '.join(syms)}): every entry refused until closed; {summary}")[:600])
    if not bad:
        return Check(name=name, status="ok", reason=summary)
    words = "; ".join(f"{s.symbol}: {SYMBOL_WARN_WORDS[s.state]}" for s in bad)
    return Check(name=name, status="warn", reason=f"{summary}; {words}"[:600])


@register_check("account", block=BLOCK_ACCOUNT, pos=18)
def check_quote_age(ctx: HealthContext, account_id: str) -> Check | None:
    """quote_age:<account>, only on a multi-book engine (`books` in engine_<account>.json). Incident 2026-11-18/19
    (vantage-demo): a closed index held the batched quote read back and the engine re-read a gold quote up to 105 min
    old; health only warned on engine:, which is not told. Design rule: a traded symbol (gold's book and every book
    holding a position: the quotes software exits run on) whose quote is older than risk.stale_tick_seconds while its
    own session is open (the book's `market_closed` is false) WARNs, and the warning is told on Telegram
    (NOTIFY_ON_WARN). A quiet book holding nothing and a closed session stay OK. Reporting only."""
    f = ctx.state_dir / f"engine_{account_id}.json"
    try:
        e = _read_json(f) if f.exists() else None
    except (ValueError, OSError):
        return None                                  # engine:<account> reports an unreadable file
    if not isinstance(e, dict) or not isinstance(e.get("books"), dict):
        return None
    limit = ctx.settings.risk.stale_tick_seconds if ctx.settings is not None else 20
    name = f"quote_age:{account_id}"
    old: list[str] = []
    traded = 0
    for sym, b in e["books"].items():
        if not isinstance(b, dict) or not (b.get("primary") or b.get("open")):
            continue
        traded += 1
        age = b.get("last_tick_age_s")
        if b.get("market_closed") is False and isinstance(age, (int, float)) and float(age) > limit:
            held = f", {len(b['open'])} open" if b.get("open") else ""
            old.append(f"{sym} quote {_age(float(age))} old in an open session{held}")
    if not old:
        return Check(name=name, status="ok", reason=f"{traded} traded symbol(s) within {limit} s")
    return Check(name=name, status="warn",
                 reason=(f"{'; '.join(old)} (> {limit} s): entries refused (stale_data); software exits run on that "
                         "quote, broker stops rest on the orders")[:600])


DUPLICATE_ENGINE_WARN_S = 10 * 60   # a refused duplicate start this recent WARNs (restarts every 10 s refresh it)
DUPLICATE_ENGINE_TELL_AGAIN_S = 3600   # refusals running this long without a pause are told again (a stray holder)


@register_check("account", block=BLOCK_ACCOUNT, pos=19)
def check_duplicate_engine(ctx: HealthContext, account_id: str) -> Check | list[Check] | None:
    """duplicate_engine:<account> (ADR 0091, trading-safety S1): a second engine of the account
    was refused because another holds its writer lock (state/engine_duplicate_<account>.json, written by
    `ops.services.engine.refuse_duplicate`). WARN, naming the holder's pid, while the last refusal is younger than
    DUPLICATE_ENGINE_WARN_S, told once (NOTIFY_ON_WARN); the running engine is untouched. Refusals that have run
    without a pause for DUPLICATE_ENGINE_TELL_AGAIN_S (trading-safety LOW of 7b439c30: a stray holder that keeps
    trading) add `duplicate_engine_1h:<account>`, a second WARN, told too. None when no start was ever refused; OK
    once the refusals stop."""
    f = ctx.state_dir / f"engine_duplicate_{account_id}.json"
    if not f.exists():
        return None
    name = f"duplicate_engine:{account_id}"
    try:
        d = _read_json(f)
        at = float(d["at"])
    except (ValueError, OSError, KeyError, TypeError):
        return Check(name=name, status="warn", reason="duplicate engine record unreadable: check the journal")
    age = ctx.now.timestamp() - at
    if age > DUPLICATE_ENGINE_WARN_S:
        return Check(name=name, status="ok", reason=f"last duplicate start refused {_age(age)} ago")
    pid = d.get("holder_pid")
    who = f"engine pid {pid if pid else 'unknown'} holds its writer lock"
    warn = Check(name=name, status="warn",
                 reason=(f"a second engine of {account_id} is refused every restart: {who}; stop the duplicate "
                         "service or process (the running engine trades on)")[:600])
    try:
        ran = ctx.now.timestamp() - float(d.get("first", at))
    except (TypeError, ValueError):
        ran = 0.0
    if ran < DUPLICATE_ENGINE_TELL_AGAIN_S:
        return warn
    return [warn, Check(name=f"duplicate_engine_1h:{account_id}", status="warn",
                        reason=(f"a second engine of {account_id} has been refused for {_age(ran)}: {who}; is that "
                                "holder the engine you want trading? stop the other one")[:600])]


TICK_ERROR_RECENT_S = 15 * 60   # a tick error this recent is reported even after it cleared


@register_check("account", block=BLOCK_ACCOUNT, pos=30)
def check_engine_loop(ctx: HealthContext, account_id: str) -> Check:
    """The engine loop turns (state/heartbeat_engine-<account>.json, `goldbot.ops.watchdog.LoopWatch`). Judged
    whatever the market: the loop runs and beats with no ticks at all (weekend, daily break, dead feed), so a stale
    beat is a stuck loop or a dead process, and a stuck loop also stops the exits this engine manages. WARN when the
    file is missing (an engine that never ran, or a release older than the loop heartbeat)."""
    name = f"engine_loop:{account_id}"
    f = loop_heartbeat_path(ctx.state_dir, account_id)
    if not f.exists():
        return Check(name=name, status="warn",
                     reason=f"no loop heartbeat: engine {account_id} never ran (or runs a release that predates it)")
    try:
        hb = _read_json(f)
        ts, started = float(hb["ts"]), float(hb.get("started") or hb["ts"])
        phase = str(hb.get("phase", "loop"))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return Check(name=name, status="fail", reason=f"loop heartbeat unreadable: {exc}")
    now = _epoch(ctx.now)
    if heartbeat_problem(ts, now, math.inf, ahead_s=math.inf) == "invalid":   # float() read NaN or infinity
        return Check(name=name, status="fail", reason=f"loop heartbeat unreadable: ts {ts!r} is not a finite number")
    if (ahead := _ahead_s(ts, ctx)) > HEALTH_CLOCK_AHEAD_S:
        return Check(name=name, status="fail",
                     reason=f"loop heartbeat stamped {_age(ahead)} ahead of this server's clock (clock fault or bad "
                            "write): it cannot show the loop turns; check the host clock and restart the engine")
    age = now - ts
    if age > LOOP_FAIL_S:
        what = "start" if phase == "starting" else "loop"
        return Check(name=name, status="fail",
                     reason=f"engine {what} silent for {_age(age)} (> {LOOP_FAIL_S} s): stuck or not running; exits "
                            f"this engine manages are not running (stops rest with the broker), the systemd watchdog "
                            f"restarts a stuck loop after 300 s")
    if phase == "starting":
        up = now - started
        if up > LOOP_STARTING_FAIL_S:
            return Check(name=name, status="fail",
                         reason=f"engine still starting after {_age(up)} (> {LOOP_STARTING_FAIL_S // 60} min)")
        return Check(name=name, status="warn", reason=f"engine starting for {_age(up)} (reconcile, warm start)")
    if age > LOOP_WARN_S:
        return Check(name=name, status="warn", reason=f"last loop pass {_age(age)} ago (> {LOOP_WARN_S} s)")
    return Check(name=name, status="ok", reason=f"loop turning, last pass {_age(age)} ago")


@register_check("account", block=BLOCK_ACCOUNT, pos=40)
def check_tick_errors(ctx: HealthContext, account_id: str) -> Check | None:
    """Tick errors the engine logged and carried on from (`tick_errors_total`, `last_tick_error_at`): a warning,
    announced on Telegram, when one happened in the last 15 minutes or since the previous health run, so a burst that
    cleared between two runs is still seen. None when the engine state has no error on record."""
    try:
        e = _read_json(ctx.state_dir / f"engine_{account_id}.json")
        last = pd.Timestamp(e["last_tick_error_at"]) if e.get("last_tick_error_at") else None
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return None
    if last is None:
        return None
    last = last.tz_localize("UTC") if last.tzinfo is None else last.tz_convert("UTC")
    recent = (ctx.now - last).total_seconds() <= TICK_ERROR_RECENT_S
    new = ctx.last_run is not None and last > ctx.last_run
    if not (recent or new):
        return Check(name=f"tick_errors:{account_id}", status="ok",
                     reason=f"{int(e.get('tick_errors_total') or 0)} tick error(s) since start, last {_age((ctx.now - last).total_seconds())} ago")
    return Check(name=f"tick_errors:{account_id}", status="warn",
                 reason=f"tick error ({e.get('tick_error_detail') or 'cleared'}) {_age((ctx.now - last).total_seconds())} ago, "
                        f"{int(e.get('tick_errors_total') or 0)} since the engine started: the engine carried on, entries "
                        f"were blocked until a clean decision bar; read the engine log")


HISTORY_GAP_WINDOW_H = 6       # decisions journal read back this far for history_gap:<account>
HISTORY_GAP_MIN_CLOSES = 4     # refused closes, spread over at least half the window, before it warns


# (data root, account, symbol) -> (the journal's part files when read, the window start read from, its rows)
_JOURNAL: WindowCache = {}
# the journal columns the checks read, each cast to the type the whole table gives it: the read scans the account's own
# folder only (Store.read folder_only), where an all-null part would otherwise type agent_id as NULL/INTEGER
JOURNAL_COLUMNS: dict[str, str | None] = {"ts_utc": None, "agent_id": "VARCHAR", "action": "VARCHAR",
                                          "detail": "VARCHAR"}


def _journal_from(now: pd.Timestamp) -> pd.Timestamp:
    """Where the shared journal read starts: the earlier of history_gap's and order_failed's windows, so the two
    checks answer from one read and never evict each other (a 24 h window crosses a month boundary a 6 h one does not)."""
    return now - pd.Timedelta(hours=max(HISTORY_GAP_WINDOW_H, FAILED_ORDER_WINDOW_H))


def _journal_parts(data_root: str | Path, account: AccountRef, since: pd.Timestamp) -> frozenset[str] | None:
    """The part files of the account's decisions journal in the months from `since` on, None when they cannot be
    listed (`_part_files`): the set changes with every flush."""
    base = Path(data_root) / "decisions" / f"source={account.account_id}" / f"symbol={account.symbol}"
    return _part_files(base, since.year * 12 + since.month)


def _journal_window(data_root: str | Path, account: AccountRef, since: pd.Timestamp,
                    end: pd.Timestamp, read_from: pd.Timestamp | None = None) -> pd.DataFrame:
    """The account's decisions journal rows with since <= ts_utc < end, JOURNAL_COLUMNS as `Store.read` of the whole
    table returns them, from a read starting at `read_from` (default `since`; the checks pass `_journal_from`). Read
    again only when the journal changed (a new part file) or the last read does not reach back to `read_from`;
    otherwise the last read, filtered to the window: the same rows a fresh read gives (`_cached_window`). The engine
    flushes every 15 min and the Telegram service checks every 60 s; the DuckDB read cost ~10 s of one core per pass
    on the brain (health pass cost, 2026-11-10), and order_failed's own read of the whole table another ~2 s (round
    3). The read scans the account's own folder, from `read_from`'s month (`folder_only`), not every account's parts
    (tests/test_health_journal_folder_read.py: the same frame for these columns)."""
    from goldbot.data.store import Store
    start = since if read_from is None else min(read_from, since)
    key = (str(Path(data_root).resolve()), account.account_id, account.symbol)
    return _cached_window(
        _JOURNAL, key, _journal_parts(data_root, account, start), start, since, end,
        lambda frm: Store(data_root).read("decisions", source=account.account_id, symbol=account.symbol, start=frm,
                                          columns=JOURNAL_COLUMNS, folder_only=True))


@register_check("account", block=BLOCK_ACCOUNT, pos=45, pass_account=True)
def check_history_gap(ctx: HealthContext, account: AccountRef) -> Check | None:
    """history_gap:<account> (vantage-demo 2026-10-26..11-03: a release hole before the account's cut-over refused
    every specialist close for eight days and nothing said so). Design rule: no decision on a window with a hole
    (engine/history.py `refuse`); a hole the background fill cannot close starves the account, so it must be seen.

    WARN, and the owner is told (NOTIFY_ON_WARN), when the engine publishes a hole now (`history_gap` in
    engine_<account>.json) and over the last HISTORY_GAP_WINDOW_H hours at least HISTORY_GAP_MIN_CLOSES decision closes,
    spread over at least half the window, refused `history_gap:<tf>` while the refused agents journalled no other
    decision. OK while a published hole is younger than that, or once it is gone but refusals are still in the window
    (so the warning is announced as recovered). The journal is read under the account's own symbol (vantage gold is
    XAUUSD+). None without settings, an engine report, or any hole or refusal; reporting only."""
    if ctx.settings is None:
        return None
    try:
        e = _read_json(ctx.state_dir / f"engine_{account.account_id}.json")
    except (ValueError, OSError):
        return None                                  # engine:<account> reports a missing or unreadable file
    name = f"history_gap:{account.account_id}"
    raw = e.get("history_gap") if isinstance(e, dict) else None
    gaps = {tf: g for tf, g in raw.items() if isinstance(g, dict)} if isinstance(raw, dict) else {}
    since = ctx.now - pd.Timedelta(hours=HISTORY_GAP_WINDOW_H)
    d = _journal_window(ctx.settings.data_root, account, since, ctx.now + pd.Timedelta(seconds=1),   # end exclusive
                        read_from=_journal_from(ctx.now))
    act = d["action"].astype(str) if not d.empty else pd.Series(dtype=str)
    hit = act.str.startswith("history_gap:")
    refused = d[hit] if not d.empty else d
    if not gaps:
        if refused.empty:
            return None
        return Check(name=name, status="ok", reason="every evaluated decision window is unbroken again")
    agents = set(refused["agent_id"].astype(str)) if not refused.empty else set()
    closes = pd.DatetimeIndex(pd.to_datetime(refused["ts_utc"], utc=True)).unique() if not refused.empty \
        else pd.DatetimeIndex([], tz="UTC")
    decided = bool((d["agent_id"].astype(str).isin(agents) & ~hit).any()) if agents else False
    holes = "; ".join(f"{tf}: {g.get('from')} -> {g.get('to')} ({g.get('open_min')} open min)"
                      for tf, g in sorted(gaps.items()))
    starved = (len(closes) >= HISTORY_GAP_MIN_CLOSES and not decided
               and closes.max() - closes.min() >= pd.Timedelta(hours=HISTORY_GAP_WINDOW_H / 2))
    if not starved:
        return Check(name=name, status="ok",
                     reason=(f"hole published ({holes}); {len(closes)} refused close(s) in {HISTORY_GAP_WINDOW_H} h: "
                             "the background fill is still closing it")[:600])
    tfs = sorted({a.split(":", 1)[1] for a in refused["action"].astype(str)})
    return Check(name=name, status="warn",
                 reason=(f"{len(closes)} closes in {HISTORY_GAP_WINDOW_H} h refused history_gap:{','.join(tfs)} for "
                         f"{len(agents)} agent(s) that decided nothing else: no specialist entry on this account; "
                         f"{holes}; the broker fill has not closed it (history_backfill in the engine state, RUNBOOK "
                         "'Every close refused history_gap')")[:600])


def _failed_order_retcodes(ctx: HealthContext, account_id: str, since: pd.Timestamp,
                           symbol: str | None = None) -> list[tuple[pd.Timestamp, str, Any]]:
    """(ts, agent, retcode) of failed `order` rows with since <= ts < now in the engine's decisions journal under the
    account's own gold symbol (vantage: XAUUSD+); [] when it cannot be read. Read through history_gap's journal cache
    (`_journal_window` from `_journal_from`): the same rows as the bounded Store.read it replaces, one read per flush."""
    if ctx.settings is None:
        return []
    try:
        ref = AccountRef(account_id=account_id, symbol=symbol or ctx.settings.symbol)
        d = _journal_window(ctx.settings.data_root, ref, since, ctx.now, read_from=_journal_from(ctx.now))
        if d.empty:
            return []
        d = d[d["action"] == "order"]
        out = []
        for _, row in d.iterrows():
            detail = json.loads(row["detail"]) if isinstance(row["detail"], str) else {}
            if detail.get("ok") is False:
                out.append((pd.Timestamp(row["ts_utc"]), str(row["agent_id"]), detail.get("retcode")))
        return out
    except Exception:     # the journal is best effort here: the orders file alone raises the alert
        log.exception("decisions journal")
        return []


@register_check("account", block=BLOCK_ACCOUNT, pos=60, guard="order_failed", pass_account=True)
def check_failed_orders(ctx: HealthContext, account: AccountRef | str) -> list[Check]:
    """X6: an order the engine sent that failed after the adapter's retries (pending_orders row `rejected`) or that a
    restart found never filled (`unfilled`), in the last FAILED_ORDER_WINDOW_H. One check per order so each failure is
    announced once (NOTIFY_ON_WARN), with account, side, lots and the retcode from the decisions journal."""
    account_id = account if isinstance(account, str) else account.account_id
    symbol = None if isinstance(account, str) else account.symbol
    f = ctx.state_dir / f"orders_{account_id}.json"
    if not f.exists():
        return []
    try:
        sent = _read_json(f).get("sent", {})
        rows = [(cid, r) for cid, r in sent.items() if r.get("status") in ("rejected", "unfilled")]
    except (ValueError, OSError, AttributeError) as exc:
        return [Check(name=f"orders:{account_id}", status="fail", reason=f"orders_{account_id}.json unreadable (the engine refuses to start): {exc}")]
    since = ctx.now - pd.Timedelta(hours=FAILED_ORDER_WINDOW_H)
    recent = [(cid, r, pd.Timestamp(r["ts_utc"])) for cid, r in rows if r.get("ts_utc") and pd.Timestamp(r["ts_utc"]) >= since]
    if not recent:
        return []
    journal = _failed_order_retcodes(ctx, account_id, since, symbol)
    out = []
    for cid, r, ts in sorted(recent, key=lambda x: x[2]):
        rc = next((code for jts, agent, code in journal
                   if agent == r.get("agent_id") and abs((jts - ts).total_seconds()) <= 120), None)
        side = "BUY" if int(r.get("side", 0)) > 0 else "SELL"
        what = "FAILED_EXEC" if r["status"] == "rejected" else "never filled (found on restart)"
        out.append(Check(name=f"order_failed:{account_id}:{cid}", status="warn",
                         reason=f"{what} at {ts:%Y-%m-%d %H:%M} UTC: account {account_id}, {side} {float(r.get('lots', 0)):g} lots, "
                                f"agent {r.get('agent_id')}, retcode {rc if rc is not None else '?'}"))
    return out


LANE_STATE_FAIL_S = 600     # inside its window a weekend lane's engine writes at least every state_every_s (10 s)
LANE_TICK_WARN_S = 300      # a 24/7 symbol quotes all weekend: five minutes without a tick is a feed problem
LANE_FLAT_GRACE_S = 900     # the flatten is retried every refresh; still open this long after the cut is a fault


@register_check("global", block=BLOCK_TAIL, pos=98, when=lambda ctx: bool(ctx.weekend_lanes))
def check_weekend_247(ctx: HealthContext) -> Check:
    """ADR 0062 (the XAUUSD247 weekend lane). The weekday checks read gold's calendar, which calls the weekend closed,
    so they cannot see a weekend lane stall. Per weekend_only account: off (disabled) is OK; inside its window the
    engine state must be fresh (FAIL after LANE_STATE_FAIL_S) and ticking (WARN after LANE_TICK_WARN_S); outside it
    the account must be flat once LANE_FLAT_GRACE_S has passed since the cut (FAIL: "no position carries into the
    main session")."""
    parts: list[str] = []
    statuses: list[Status] = []
    for lane in ctx.weekend_lanes:
        aid = lane.account_id
        if not lane.enabled:
            parts.append(f"{aid} off (enabled: false)")
            continue
        f = ctx.state_dir / f"engine_{aid}.json"
        inside = lane.window.inside(ctx.now)
        try:
            e = _read_json(f) if f.exists() else None
        except (ValueError, OSError) as exc:
            statuses.append("fail")
            parts.append(f"{aid}: engine state unreadable ({type(exc).__name__})")
            continue
        if not isinstance(e, dict):
            statuses.append("fail" if inside else "warn")
            parts.append(f"{aid}: no engine state")
            continue
        age = _epoch(ctx.now) - float(e.get("ts", 0) or 0)
        n_open = int(e.get("open_positions", 0) or 0)
        if inside:
            tick_age = float(e.get("last_tick_age_s", 0) or 0)
            if age > LANE_STATE_FAIL_S:
                statuses.append("fail")
                parts.append(f"{aid}: in its window, engine state {_age(age)} old")
            elif tick_age > LANE_TICK_WARN_S:
                statuses.append("warn")
                parts.append(f"{aid}: in its window, no tick for {_age(tick_age)}")
            else:
                parts.append(f"{aid}: in its window, {n_open} open")
            continue
        since_cut = (ctx.now - lane.window.last_cut(ctx.now)).total_seconds()
        if n_open and since_cut > LANE_FLAT_GRACE_S:
            statuses.append("fail")
            parts.append(f"{aid}: {n_open} position(s) open {_age(since_cut)} past its flat cut (nothing may carry "
                         "into the main session; the engine retries the flatten every refresh)")
        else:
            parts.append(f"{aid}: outside its window, {n_open} open")
    return Check(name="weekend_247", status=_worst(statuses), reason="; ".join(parts) or "no weekend lane")
