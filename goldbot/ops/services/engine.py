"""The engine service (`python -m goldbot.ops.run engine <account_id>`): one engine loop per account, and the helpers
the loop runs on every pass (session refresh, bridge compatibility, the guarded tick pass, start refusal, risk limits).

Moved verbatim from goldbot/ops/run.py, which re-exports every name; calls between moved names go through
goldbot.ops.run (`resolve`, goldbot/ops/services/_base.py) so patching there still takes effect.
"""
from __future__ import annotations

import logging
import os
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, NoReturn

from goldbot.ops.services._base import log, resolve

if TYPE_CHECKING:   # service entry points import lazily; these are for annotations only
    import pandas as pd

    from goldbot.config import Settings
    from goldbot.data.calendar import SessionTable
    from goldbot.ops.accounts import Account
    from goldbot.ops.watchdog import LoopWatch
    from goldbot.risk import RiskLimits
    from goldbot.risk.limits_profile import LimitsPolicy


SESSIONS_TIMEOUT_S = 5.0     # a session read slower than this keeps the last table (the bridge RPC times out at 10 s)


class SessionRefresher:
    """Reads the engine's next session table (D13) on a background thread so the tick loop never waits for the broker:
    `start(now)` launches a read (never two at once; a hung read blocks only further reads), `collect(now, current)`
    returns the table to use once the read finished, else None. A read that raised keeps `current`; so does a static
    fallback while `current` is a broker table still covering `now` (a failed re-read must not throw away a holiday
    schedule already read)."""

    def __init__(self, source: Any) -> None:
        self.source = source
        self._thread: Any = None
        self._box: dict[str, Any] = {}

    def start(self, now: "pd.Timestamp") -> bool:
        import threading
        if self._thread is not None:
            return False                 # a read is running (or finished and not collected yet)
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["table"] = self.source.table(now)
            except Exception as exc:      # the type only: a bridge error can name the tunnel endpoint
                box["error"] = type(exc).__name__
        self._box = box
        self._thread = threading.Thread(target=work, name="sessions-refresh", daemon=True)
        self._thread.start()
        return True

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def collect(self, now: "pd.Timestamp", current: "SessionTable | None") -> "SessionTable | None":
        if self._thread is None or self._thread.is_alive():
            return None
        self._thread, box = None, self._box
        if "table" not in box:
            log.warning("session table refresh failed (%s); keeping the last table", box.get("error", "no result"))
            return current
        new = box["table"]
        if new.source != "broker" and current is not None and current.source == "broker" \
                and current.covers_until is not None and now < current.covers_until:
            log.warning("session table fell back to static (%s); keeping the broker table read earlier", new.note)
            return current
        return new


def refresh_sessions(source: Any, now: "pd.Timestamp", current: "SessionTable | None",
                     timeout_s: float = SESSIONS_TIMEOUT_S) -> "SessionTable | None":
    """One blocking read through `SessionRefresher`, for the engine's start only (before the tick loop runs): waits at
    most `timeout_s`, then keeps `current`."""
    r = resolve(SessionRefresher)(source)
    r.start(now)
    if r._thread is not None:
        r._thread.join(timeout_s)
    if r.running():
        log.warning("session table refresh took over %g s; keeping the last table", timeout_s)
        return current
    return r.collect(now, current)


def book_sessions(eng: Any, session_broker: Any, account_id: str, server_tz: str, now: "pd.Timestamp", *,
                  protocol: Any = lambda: None) -> Any:
    """Each non-gold book's session source, for the engine's start (incident 2026-11-02): NO broker call here. A
    table read in the last 24 h (state/instruments.db) is applied now; every other book keeps its static session
    profile (set when the book was built) until the returned `SessionStagger` reads it after the loop starts, one book
    at a time (goldbot/engine/session_cache.py). `protocol`: the bridge protocol of the reads (a table is cached only
    from v11 on, review F4); a read running past twice the client's read timeout no longer holds the others (F6)."""
    from goldbot.data.calendar import session_profile
    from goldbot.engine import books
    from goldbot.engine.instruments_db import InstrumentsDb
    from goldbot.engine.session_cache import CachedSessions, SessionStagger
    db = InstrumentsDb(eng.cfg.state_dir)
    items = []
    for b in list(eng.books.values())[1:]:
        with books.using(eng, b):
            src = CachedSessions(session_broker, eng.cfg.symbol, account_id=account_id, db=db, protocol=protocol,
                                 fallback=session_profile(
                                     b.spec.instrument.session_profile if b.spec is not None
                                     and b.spec.instrument is not None else "metals", server_tz))
            if (t := src.cached(now)) is not None:
                eng.set_sessions(t)
            items.append((b, resolve(SessionRefresher)(src)))
    timeout = getattr(session_broker, "timeout_s", None)
    return SessionStagger(items, read_timeout_s=float(timeout) if isinstance(timeout, (int, float)) else 10.0)


def _set_bridge_verdict(eng: Any, verdict: Any) -> None:
    prev = eng.bridge_compat
    if prev is None or prev.status != verdict.status:
        level = logging.ERROR if verdict.blocks else logging.WARNING if verdict.status != "ok" else logging.INFO
        log.log(level, "bridge %s: %s%s", verdict.status, verdict.reason,
                " -- entries refused (bridge_incompatible), exits unaffected" if verdict.blocks else "")
    eng.set_bridge_compat(verdict)


def apply_bridge_compat(eng: Any, new: Any, now: "pd.Timestamp | None" = None) -> None:
    """Hand the engine the bridge verdict (goldbot/ops/bridge_compat.py, BACKLOG 42): `next_verdict` (an unreachable
    /health never confirms a bridge, keeps an earlier `incompatible`), then `effective` (an ok over 5 min old is
    unchecked); a change of status is logged once. The engine's gate reads the flag for entries only
    (`bridge_incompatible`); exits never do. None (the check did not finish in time) changes nothing."""
    import pandas as pd

    from goldbot.ops.bridge_compat import effective, next_verdict
    if new is None:
        return
    verdict = effective(next_verdict(eng.bridge_compat, new), now if now is not None else pd.Timestamp.now("UTC"))
    resolve(_set_bridge_verdict)(eng, verdict)


def expire_bridge_compat(eng: Any, now: "pd.Timestamp") -> None:
    """Every loop pass: a non-blocking verdict whose last confirmation is over 5 min old becomes `unchecked` (a hung
    check thread or a long silence never leaves an old ok in force). No I/O."""
    from goldbot.ops.bridge_compat import effective
    v = eng.bridge_compat
    if v is not None and not v.blocks:
        e = effective(v, now)
        if e is not v:
            resolve(_set_bridge_verdict)(eng, e)


def begin_bridge_check(eng: Any, checker: Any, timeout_s: float | None = None) -> None:
    """Engine start: entries refused (`unchecked`) BEFORE the first check, then one blocking check of at most
    `timeout_s`; a check that does not finish leaves the engine blocked until the loop collects a verdict."""
    from goldbot.ops.bridge_compat import CHECK_TIMEOUT_S, unchecked
    resolve(_set_bridge_verdict)(eng, unchecked("engine starting"))
    resolve(apply_bridge_compat)(eng, checker.run_once(CHECK_TIMEOUT_S + 1.0 if timeout_s is None else timeout_s))


def engine_pass(eng: Any, broker: Any, symbol: str) -> bool:
    """`_one_pass`, then on an engine with one book `close_retry.ask_quotes`, after its exits and kill switch (a multi-book
    account asks once after every book, `books.account_pass`)."""
    from goldbot.engine import close_retry
    ok = _one_pass(eng, broker, symbol)
    held = getattr(eng, "books", None)
    if isinstance(held, dict) and len(held) == 1:
        close_retry.ask_quotes(eng)
    return ok


def _one_pass(eng: Any, broker: Any, symbol: str) -> bool:
    """One pass of the engine loop: read the latest tick and feed it. Any exception (an AssertionError too) is recorded
    on the engine (`tick_error`: entries blocked until a clean decision bar, rate-limited logging, alerted by health)
    and the loop carries on, so a bad tick or a terminal fault never crash-loops the engine (the next pass retries the
    exits). A `last_tick` read that raises also runs `Engine.no_quote_pass` (closes already decided, a pending
    kill-switch flatten, host-clock time barriers and the Friday flatten). False on an error."""
    try:
        tick = broker.last_tick(symbol)
    except Exception as exc:                 # no quote at all: record it, then the exits that need no price
        if not _behind_order(eng, exc):
            resolve(_record_tick_error)(eng, exc)
        try:
            eng.no_quote_pass()
        except Exception:
            log.exception("engine no-quote pass failed")
        return False
    try:
        eng.on_tick(tick)
        return True
    except Exception as exc:
        resolve(_record_tick_error)(eng, exc)
        return False


def _behind_order(eng: Any, exc: BaseException) -> bool:
    """A tick read that timed out behind our own entry order on the MT5 box (engine/order_send.py `excused`): logged,
    not a tick error; entries are refused `unconfirmed_order_pending` meanwhile and the no-quote pass still runs."""
    from goldbot.engine import order_send
    try:
        excused = order_send.excused(eng, exc)
    except Exception:
        log.exception("order-in-flight check failed")
        return False
    if excused:
        log.warning("tick read failed (%s) while an entry order is in flight on the MT5 box: not a tick error",
                    type(exc).__name__)
    return excused


def _record_tick_error(eng: Any, exc: BaseException) -> None:
    try:
        eng.note_tick_error(exc)
    except Exception:
        log.exception("engine tick failed and the error could not be recorded")


def refuse_start(account_id: str, why: str, info: Any = None, state_dir: str | Path = "state", *,
                 probe_only: bool = False) -> NoReturn:
    """End an engine start the terminal-account check refused (review LOW-A): `startup_error` goes into
    engine_<account>.json first, so health names the cause instead of showing a stale engine, then SystemExit. The
    deposit currency is kept for the supervisor's currency check; no login, server or balance is written. Merged into
    the previous engine file (review LOW-D: the last-known exposure keeps counting; `write_startup_error`).
    `probe_only` is the account's configured flag (ADR 0037 amendment 4): a probe account's refusal halts no real one."""
    from goldbot.risk.supervisor import write_startup_error
    currency = str(getattr(info, "currency", "") or "").strip().upper() or None
    try:
        write_startup_error(state_dir, account_id, why, dq_checks=["startup_refused"], currency=currency,
                            probe_only=probe_only)
    except OSError:
        log.exception("startup refusal not written to the engine state")
    raise SystemExit(why)


# SRE finding 2026-10-27: an account `enabled: false` in config/accounts.yaml never trades. Its refusal exits with
# EX_CONFIG, which goldbot-engine@.service (RestartPreventExitStatus=) and NSSM (AppExit 78 Exit) never restart: a
# config refusal does not cure itself in 10 s, unlike a bridge outage (Restart=always).
ENGINE_DISABLED_EXIT = 78


def refuse_disabled(account_id: str, why: str) -> NoReturn:
    """End the start of an account that may not trade: the reason in the journal, then ENGINE_DISABLED_EXIT. Nothing
    is written to engine_<account>.json: the supervisor halts every real account on a `startup_error` there
    (`engine_startup_refused`), and a switched-off account must not stop the enabled ones."""
    log.error("refusing to start %s: %s (exit %d, not restarted)", account_id, why, ENGINE_DISABLED_EXIT)
    raise SystemExit(ENGINE_DISABLED_EXIT)


# A second engine of an account whose writer lock another engine holds (trading-safety S1 of the gold live key plan):
# EX_TEMPFAIL, restarted by goldbot-engine@.service (Restart=always) until the holder ends. Never `start_refused`:
# that writes `startup_error` into the HOLDER's engine_<account>.json and the supervisor halts every real account
ENGINE_DUPLICATE_EXIT = 75
DUPLICATE_EPISODE_GAP_S = 600.0     # refusals further apart than this start a new episode (`first` reset)


def duplicate_path(state_dir: str | Path, account_id: str) -> Path:
    return Path(state_dir) / f"engine_duplicate_{account_id}.json"


def refuse_duplicate(account_id: str, why: str, holder_pid: int | None, state_dir: str | Path = "state") -> NoReturn:
    """End a start refused because another engine of the account holds its writer lock: the journal line names the
    holder's pid, state/engine_duplicate_<account>.json records when, and since when the refusals run without a
    pause (`first`; health `duplicate_engine:<account>` WARNs while it is fresh and the owner is told once,
    NOTIFY_ON_WARN, so the 10 s restarts never repeat it; `duplicate_engine_1h:<account>` tells again once they have
    run an hour), then ENGINE_DUPLICATE_EXIT. Nothing of the running engine's state is written."""
    import json
    log.error("refusing to start %s: %s; exit %d, restarted by the service manager until it ends", account_id, why,
              ENGINE_DUPLICATE_EXIT)
    f = duplicate_path(state_dir, account_id)
    now = time.time()
    try:
        prev = json.loads(f.read_text()) if f.exists() else {}
        first = float(prev["first"]) if now - float(prev.get("at", 0)) <= DUPLICATE_EPISODE_GAP_S else now
    except (ValueError, OSError, KeyError, TypeError):
        first = now
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": now, "first": first, "holder_pid": holder_pid, "why": why}))
        os.replace(tmp, f)
    except OSError:
        log.exception("duplicate engine start not recorded for health")
    raise SystemExit(ENGINE_DUPLICATE_EXIT)


def disabled_wind_down(acc: Account, broker: Any) -> bool:
    """A demo account `enabled: false`: True when it must start to wind down, else the start is refused
    (`refuse_disabled`). Design rule: exits are never gated, so a position this engine owns (its magic range, as
    Engine._own) is never stranded by a switch-off: the engine starts with every entry refused `account_disabled`
    and manages the exits; a positions read that fails counts as a position. With nothing of its own open the start is
    refused; the next restart after the wind-down is flat refuses the same way. Trading-safety MEDIUM on 3e6239d1: an
    account with registry blocks to wind down (`account_managed_bases`, a gold-only demo whose instruments were taken
    off) reads every symbol against its listed AND its managed blocks, so a former book's position alone is its own."""
    from goldbot.engine import magic
    try:
        bases = account_magic_bases(acc)
        managed = account_managed_bases(acc)
        if len(bases) == 1 and not managed:
            own = [p for p in broker.positions() if acc.magic_base <= p.magic < acc.magic_base + 100]
        else:                  # multi-instrument (lane L3) or former books: any block's range, on any symbol
            own = [p for p in broker.account_positions() if magic.owns(p.magic, (*bases, *managed))]
    except Exception as exc:  # noqa: BLE001 - unknown exposure: manage it rather than strand it
        log.warning("%s is disabled and its positions are unreadable (%s): winding down, entries refused",
                    acc.account_id, type(exc).__name__)
        return True
    if not own:
        refuse_disabled(acc.account_id, "enabled: false in config/accounts.yaml and no position of its own open")
    log.warning("%s is disabled with %d position(s) of its own open: winding down, entries refused, exits managed",
                acc.account_id, len(own))
    return True


def real_money_start_problem(acc: Any, info: Any, limits: RiskLimits, *, paper: bool) -> str | None:
    """ADR 0106 (fail closed): why an engine must not start, or None. An account that may move real money (accounts.yaml
    `mode: live`, or a terminal reporting anything but demo) must start with the owner's real-money limits on
    (`RiskLimits.real_money`, set by `engine_limits`); a limits path that lost the flag would trade without them. The
    paper stand-in moves no money and is not judged."""
    if paper:
        return None
    term = getattr(info, "trade_mode", None) if info is not None else None
    if (getattr(acc, "is_live", False) or term not in (None, "demo")) and not limits.real_money:
        return (f"real-money limits not in force for {acc.account_id} (mode {acc.mode}, terminal {term or 'unknown'}): "
                "the RiskGate must apply ADR 0106's limits before any entry")
    return None


def start_refused(acc: Account, why: str, info: Any = None) -> NoReturn:
    """A start check failed (approval ids, the engine lock, no broker, a wrong terminal account, symbol terms). An
    enabled account ends through `refuse_start` (startup_error written, restarted); a disabled one through
    `refuse_disabled` (trading-safety LOW on 893f0cc6): exit 78, nothing written, so a switched-off account's failed
    start never halts the enabled accounts through the supervisor nor restart-loops."""
    if not acc.enabled:
        refuse_disabled(acc.account_id, f"enabled: false in config/accounts.yaml; {why}")
    resolve(refuse_start)(acc.account_id, why, info, probe_only=acc.probe_only)


# trading-safety review of 10a18031 (M1): an account with no bridge and no local terminal refuses to start; the paper
# stand-in (fake fills under the account's broker key, its £ daily limit dropped) only on this explicit developer opt-in
PAPER_ENGINE_ENV = "GOLDBOT_PAPER_ENGINE"
# the engine prices in these terms (spread points over 0.01, stops and targets rounded to 2 decimals, RiskLimits.point)
PRICE_POINT, PRICE_DIGITS = 0.01, 2


def symbol_terms_problem(info: Any) -> str | None:
    """Why the engine would misprice this terminal symbol, or None (trading-safety review LOW of 10a18031): the spread
    in points, the stop/target rounding and the gate's point all assume a $0.01 point and 2-decimal prices (IC Markets
    XAUUSD and Vantage XAUUSD+ both quote 2 digits). Any other quote refuses the start instead of sending orders
    rounded to the wrong tick."""
    point, digits = float(info.point), int(info.digits)
    if abs(point - PRICE_POINT) > 1e-12 or digits != PRICE_DIGITS:
        return (f"symbol {info.name} quotes point {point} with {digits} digits; the engine prices in point "
                f"{PRICE_POINT} and {PRICE_DIGITS} digits")
    return None


def account_instruments(acc: Account) -> list[str]:
    """The registry keys of the non-gold instruments this account trades (accounts.yaml `instruments`, lane L1, whose
    loader refuses them on a live or observe-only account; refused here again: gold alone)."""
    keys = [str(k) for k in (getattr(acc, "instruments", None) or ()) if str(k) != "XAUUSD"]
    return keys if keys and acc.mode == "demo" and not acc.is_observe_only else []


def account_magic_bases(acc: Account) -> tuple[int, ...]:
    """Every book's first magic on the account: gold's magic_base and each instrument's
    (`accounts.instrument_magic_base`: 3_000_000 + instrument_magic_index x 10_000 + magic_block x 100)."""
    from goldbot.ops import accounts
    return (acc.magic_base, *(accounts.instrument_magic_base(acc, k) for k in account_instruments(acc)))


def account_block_symbols(acc: Account) -> dict[int, str]:
    """{book base: broker symbol} for the bridge guard (trading-safety L1): gold's magic_base the account's symbol,
    each listed instrument's base (`account_magic_bases`, same order) its registry `broker_symbols[acc.broker]`. Gold
    alone on a live or observe-only account."""
    from goldbot.instruments import registry
    from goldbot.ops import accounts
    reg = registry()
    out = {acc.magic_base: acc.symbol}
    for key in account_instruments(acc):
        sym = reg.get(key).broker_symbols.get(acc.broker)
        if sym is not None:
            out[accounts.instrument_magic_base(acc, key)] = sym
    return out


def account_managed_bases(acc: Account) -> tuple[int, ...]:
    """Every non-gold registry block of a demo account's `instrument_magic_index` on its broker: the ranges whose
    positions the bridge lets the engine manage (stop changes), listed or not, so a wind-down book's exits run (M3).
    None on a live or observe-only account, or one with no index."""
    from goldbot.instruments import GOLD, instrument_magic_base, registry
    index = getattr(acc, "instrument_magic_index", None)
    if index is None or acc.mode != "demo" or acc.is_observe_only:
        return ()
    return tuple(instrument_magic_base(int(index), spec) for key, spec in registry().instruments.items()
                 if key != GOLD and spec.broker_symbols.get(acc.broker) is not None)


def book_terms_problem(spec: Any, info: Any) -> str | None:
    """Why a non-gold instrument may take no entry on this terminal, or None. NEVER a spec with `verify: true` or not
    `enabled` (placeholder terms until lane L1's symbol check confirms them on the brain), nor one whose terminal
    point and digits differ from the registry's."""
    from goldbot.engine.books import UNVERIFIED
    if not spec.enabled or spec.verify:
        return f"{UNVERIFIED}: {spec.key} enabled={spec.enabled} verify={spec.verify}"
    point, digits = float(info.point), int(info.digits)
    if abs(point - spec.point) > 1e-12 or digits != spec.digits:
        return (f"{UNVERIFIED}: {spec.key} quotes point {point} / {digits} digits, the registry "
                f"{spec.point} / {spec.digits}")
    return None


def instrument_books(acc: Account, broker: Any, exploration_cfg: Any) -> tuple[Any, ...]:
    """The account's non-gold books (engine/books.py BookSpec), demo only. Every listed instrument the broker lists
    gets a book (its bars accumulate, its exits run); one whose terms are not confirmed (`book_terms_problem`) or that
    the terminal cannot describe refuses every entry (`BookSpec.blocked`). Prices are rounded to the terminal's own
    digits when it reports them. Its exploration arms: the account's registered S0-<key> / I0-<key>
    (`exploration.book_config`).

    M3 (trading-safety review of #310): "keep a wind-down book (entries refused, exits run) for every registry
    instrument where the account holds positions in its magic range" (`wind_down_books`), so an instrument taken off
    the account never leaves its open trades without a stop or a close."""
    if acc.mode != "demo" or acc.is_observe_only:
        return ()
    keys = account_instruments(acc)
    from goldbot.engine import exploration
    from goldbot.engine.books import UNVERIFIED, BookSpec
    from goldbot.instruments import load_instruments
    from goldbot.ops import accounts
    reg = load_instruments()
    out = []
    for key in keys:
        spec = reg.instruments.get(key)
        sym = spec.broker_symbols.get(acc.broker) if spec is not None else None
        if spec is None or sym is None:
            log.error("%s: instrument %s is not in the registry for broker %s: no book", acc.account_id, key,
                      acc.broker)
            continue
        digits, point = spec.digits, spec.point
        try:
            info = broker.symbol_info(sym)
            why = book_terms_problem(spec, info)
            digits, point = int(info.digits), float(info.point)
        except Exception as exc:  # noqa: BLE001 - a symbol the terminal cannot describe takes no entry
            why = f"{UNVERIFIED}: symbol_info({sym}) unavailable ({type(exc).__name__})"
        if why:
            log.warning("%s: %s: entries refused, exits run", acc.account_id, why)
        out.append(BookSpec(key=key, symbol=sym, store_symbol=spec.store_symbol, magic_block=spec.magic_block,
                            magic_base=accounts.instrument_magic_base(acc, key), digits=digits, point=point,
                            contract_size=spec.contract_size, blocked=why.split(":")[0] if why else None,
                            exploration_config=exploration.book_config(exploration_cfg, key), instrument=spec))
    return (*out, *wind_down_books(acc, broker, reg, {b.symbol for b in out}))


# wind_down_books: reads of account_positions() at start before the start is refused, and the pause between them.
# A DISABLED account still unreadable exits EX_TEMPFAIL (restarted, as ENGINE_DUPLICATE_EXIT) with nothing written:
# refuse_disabled's 78 would never restart and strand a former book's position; a startup_error halts real accounts
WIND_DOWN_READ_ATTEMPTS, WIND_DOWN_READ_DELAY_S = 3, 2.0
WIND_DOWN_UNREADABLE_EXIT = ENGINE_DUPLICATE_EXIT


def wind_down_books(acc: Account, broker: Any, reg: Any, have: set[str]) -> tuple[Any, ...]:
    """M3: a book for each registry instrument the account does not list (or has no book for) while it holds a
    position on its broker symbol inside the account's range of that instrument (`instrument_magic_base`, 100
    magics). Blocked `instrument_wind_down`: no entry, no exploration arm; its exits (stops, orphan stops, time and
    Friday rules, the kill switch) run. An account read still unreadable after WIND_DOWN_READ_ATTEMPTS refuses the
    start (`start_refused`; trading-safety 2026-11-30, fail closed as `disabled_wind_down`) whenever the account has
    registry blocks to wind down (`account_managed_bases`), so no former book's position runs unseen."""
    from goldbot.engine.books import WIND_DOWN, BookSpec
    from goldbot.engine.magic import BLOCK_SPAN
    from goldbot.instruments import GOLD, instrument_magic_base
    index = getattr(acc, "instrument_magic_index", None)
    if index is None:
        return ()
    held: list[Any] | None = None
    for attempt in range(WIND_DOWN_READ_ATTEMPTS):
        try:
            held = list(broker.account_positions())
            break
        except Exception as exc:  # noqa: BLE001 - retried, then the start is refused below
            log.warning("%s: account positions unreadable at start (%s), attempt %d of %d", acc.account_id,
                        type(exc).__name__, attempt + 1, WIND_DOWN_READ_ATTEMPTS)
            if attempt + 1 < WIND_DOWN_READ_ATTEMPTS:
                time.sleep(WIND_DOWN_READ_DELAY_S)
    if held is None:
        if account_managed_bases(acc):
            # trading-safety (vantage gold only, 2026-11-30): a former book's position would run unmanaged and unseen
            # on an engine without its book; fail closed as disabled_wind_down does (the supervisor restarts us)
            why = (f"account positions unreadable after {WIND_DOWN_READ_ATTEMPTS} reads, so a removed instrument's "
                   "open position could not get its wind-down book")
            if not acc.enabled:   # trading-safety MEDIUM on 3e6239d1: restartable, nothing written, never 78
                log.error("refusing to start %s (disabled, winding down): %s (exit %d, restarted)", acc.account_id,
                          why, WIND_DOWN_UNREADABLE_EXIT)
                raise SystemExit(WIND_DOWN_UNREADABLE_EXIT)
            start_refused(acc, f"refusing to start {acc.account_id}: {why}")
        return ()
    out = []
    for key, spec in reg.instruments.items():
        sym = spec.broker_symbols.get(acc.broker)
        if key == GOLD or sym is None or sym in have:
            continue
        base = instrument_magic_base(int(index), spec)
        if not any(p.symbol == sym and base <= int(p.magic) < base + BLOCK_SPAN for p in held):
            continue
        log.warning("%s: %s is not listed but holds positions in its magic range: wind-down book (exits only)",
                    acc.account_id, key)
        digits, point = spec.digits, spec.point
        try:                                   # its stops round to the terminal's own digits when it reports them
            info = broker.symbol_info(sym)
            digits, point = int(info.digits), float(info.point)
        except Exception as exc:  # noqa: BLE001 - the registry's terms stand
            log.warning("%s: symbol_info(%s) unavailable (%s): registry digits", acc.account_id, sym,
                        type(exc).__name__)
        out.append(BookSpec(key=key, symbol=sym, store_symbol=spec.store_symbol, magic_block=spec.magic_block,
                            magic_base=base, digits=digits, point=point, contract_size=spec.contract_size,
                            blocked=WIND_DOWN, exploration_config=None, instrument=spec))
        have.add(sym)
    return tuple(out)


def release_symbol(settings: Settings, acc: Account) -> str:
    """The store symbol of the research release bars for `acc` (trading-safety review M2 of 10a18031): the canonical
    name whose `brokers.<broker>.symbol_map` entry is the account's traded symbol (Vantage XAUUSD+ -> XAUUSD), else
    the traded symbol itself. Orders always use `acc.symbol`. ADR 0062: an account's own `store_symbol` comes first
    (vantage-247's XAUUSD247: its data never reads or writes the weekday XAUUSD history)."""
    if own := getattr(acc, "store_symbol", None):
        return str(own)
    b = settings.brokers.get(acc.broker)
    for canonical, traded in (b.symbol_map.items() if b is not None else ()):
        if traded == acc.symbol:
            return canonical
    return acc.symbol


def warm_start_min_bars(settings: Settings, acc: Account) -> int:
    """The 1m bars a warm start must load (engine/history.py history_short): settings engine.warm_start_min_bars on
    a weekday gold account; 0 on a weekend lane or 24/7 account (ADR 0062: its own store symbol, no release behind it,
    so the rule would refuse it for weeks)."""
    if acc.weekend_only or acc.sessions == "always_open":
        return 0
    return settings.engine.warm_start_min_bars


LONGEST_CLOSE_S = 9_999_999_999        # the widest ten-digit bar close (2286): the longest id an engine makes


def verify_account(acc: Any) -> Callable[[Any], str | None]:
    """The start check (`accounts.verify_terminal_account` for `acc`) as the engine runs it again on every account read
    after start (trading-safety review 2026-11-09 R1, engine/terminal_account.py): the same login, server, demo vs real,
    currency and margin rule, so a terminal switched to another login is refused at once, not at the next restart."""
    from goldbot.ops import accounts
    return lambda info: accounts.verify_terminal_account(acc, info)


def wire_terminal_check(eng: Any, acc: Any, verify: Callable[[Any], str | None] | None) -> None:
    """Give the engine the start check (`verify_account`; None on the paper stand-in) and, with it, the account's
    configured trade server as the one it was last verified on (safety review LOW 2), so a switch to another server in
    the first seconds after start, before the engine's own first account read, already stops closes by ticket
    (engine/terminal_account.py `by_ticket`). The server is compared only, never logged."""
    eng.verify_account = verify
    if verify is not None:
        eng.terminal.server = str(getattr(acc, "server", "") or "").strip() or None


def wire_geo(eng: Any, acc: Any, settings: Any) -> None:
    """geo-v1 (S4, ADR geo-v1 serving topology): geo_serve and its aux store on a demo icm geo_policy account with GEO
    rows (`engine.geo_wiring.wire`). Never raises: the geo imports and the registry path are inside the guard, so a
    broken geo module or setting leaves geo off (GEO rows send nothing, every other row unchanged) and never stops
    an engine, real-money ones included (trading-safety review 2026-12-11 LOW d)."""
    try:
        from goldbot.engine import geo_wiring
        from goldbot.research.windows import READS_LEDGER
        reg = Path(settings.research.registry)
        geo_wiring.wire(eng, acc, state_dir=eng.cfg.state_dir, registry=reg, ledger=reg.parent / READS_LEDGER)
    except Exception as exc:                  # noqa: BLE001 - geo off; the engine and every exit go on
        log.warning("geo-v1 serving not wired on %s (%s): GEO rows send nothing", getattr(acc, "account_id", "?"),
                    type(exc).__name__)
        ex = getattr(eng, "exploration", None)
        if ex is not None:
            ex.geo = None


def approval_ids_problem(account_id: str) -> str | None:
    """Why no approval card could carry this account's proposal ids, or None (trading-safety review LOW-2 of 2c6e805):
    the longest id, from the engine's own `Engine._proposal_id` (it reads only `cfg.account_id`, so it is called on a
    stand-in holding just that), must pass `valid_proposal_id` and fit every Telegram button. Checked at engine start,
    before any broker call, so an engine never raises proposals nobody can approve."""
    from types import SimpleNamespace

    import pandas as pd

    # the class itself (runner), not goldbot.engine.Engine, which tests replace with a stand-in
    from goldbot.engine.runner import Engine
    from goldbot.telegram.approvals import Proposal, decision_callbacks
    stand_in: Any = SimpleNamespace(cfg=SimpleNamespace(account_id=account_id))
    pid = Engine._proposal_id(stand_in, "x", pd.Timestamp(LONGEST_CLOSE_S, unit="s", tz="UTC"))
    try:
        decision_callbacks(Proposal(proposal_id=pid, account_id=account_id, agent_id="x", side=1, lots=0.0, entry=0.0,
                                    stop=0.0, target=0.0, p=0.0, ev_r=0.0, spread_points=0.0, top_features=[]))
    except ValueError as exc:
        return f"its proposal ids cannot be approved: {exc}"
    return None


def start_loop_watch(account_id: str, state_dir: str | Path = "state") -> "LoopWatch":
    """The engine's LoopWatch, started: Python tracebacks of every thread go to stderr (the journal) on the
    watchdog's SIGABRT, and phase "starting" beats feed the watchdog until `ready()` (a long reconcile or model load
    never trips it)."""
    import faulthandler

    from goldbot.ops.watchdog import LoopWatch
    if sys.stderr is not None:
        faulthandler.enable()                      # SIGABRT from WatchdogSec: where the loop was stuck, in the log
    watch = LoopWatch(state_dir, account_id)
    watch.starting()
    return watch


# How long the engine waits for models/registry.lock to add a rule challenger (PR #494 round 3 safety MEDIUM): the
# shadow set is built on the engine loop (startup and every model reload), which also runs exits.
ENGINE_REGISTRY_LOCK_S = 1.0


def rule_shadow_set(models_dir: str | Path, population_file: str | Path, *,
                    lock_timeout_s: float = ENGINE_REGISTRY_LOCK_S) -> dict:
    """The engine's shadow models. ADR 0038: a roster rule agent shadow-trades a RuleModel, so one is registered for
    each that has no entry yet. When another writer holds the registry lock past `lock_timeout_s` the challenger is
    not created this time (logged; the next reload retries) and the models already on disk are served."""
    import pandas as pd

    from goldbot.research.model_registry import ModelRegistry, RegistryLockTimeout
    from goldbot.research.population import Population
    from goldbot.specialists import SPECIALISTS
    reg = ModelRegistry(models_dir, lock_timeout_s=lock_timeout_s)
    pop = Population(Path(population_file))
    pop.ensure_founders(pd.Timestamp.now("UTC"))
    for m in pop.in_book():
        if getattr(SPECIALISTS.get(m.family), "frozen_config", False):
            try:
                reg.ensure_rule_challenger(family=m.family, agent_id=m.agent_id)
            except RegistryLockTimeout as exc:
                log.warning("rule challenger for %s not created this reload: %s", m.agent_id, exc)
                break                             # the lock is busy: do not wait once per agent
    return reg.shadow_models()


def run_engine(account_id: str) -> None:
    watch = resolve(start_loop_watch)(account_id)   # loop heartbeat + systemd watchdog (goldbot/ops/watchdog.py)
    try:
        resolve(_run_engine)(account_id, watch)
    finally:                                   # a refused or failed start: no beats from a process on its way out
        watch.stop()


def _run_engine(account_id: str, watch: "LoopWatch") -> None:
    from pathlib import Path

    import pandas as pd

    from goldbot.config import load_settings
    from goldbot.engine import (
        Engine,
        EngineConfig,
        book_backfill,
        broker_bars,
        exploration,
        order_send,
        shadow_scoring,
    )
    from goldbot.execution.costs import settings_swap
    from goldbot.instruments import GOLD
    from goldbot.ops import accounts
    from goldbot.research.model_registry import ModelRegistry
    from goldbot.research.population import Population
    from goldbot.risk.supervisor import REAL_MONEY_MISMATCH, WIND_DOWN_DISABLED
    from goldbot.telegram.approvals import ApprovalCenter
    from goldbot.telegram.bus import ApprovalBus
    configured = accounts.load_accounts()
    acc = configured[account_id]
    if acc.is_observe_only:     # ADR 0063: read by the collector, never traded; before any broker connection
        refuse_disabled(account_id, "the account is observe_only (ADR 0063): it is read, never traded")
    # before any broker connection: a live account trades only enabled AND past the phase gate, never to wind down
    if acc.is_live and acc not in accounts.enabled_accounts("live", loaded=configured):
        refuse_disabled(account_id, "live account not enabled or not unlocked by the phase gate")
    if why := approval_ids_problem(account_id):
        start_refused(acc, f"refusing to start {account_id}: {why}")
    from goldbot.ops.engine_lock import hold_engine, hold_writer
    if why := hold_engine("state", account_id):      # held for the process's life: no repair rewrites its files
        start_refused(acc, f"refusing to start {account_id}: {why}")
    # one engine per account writes its minutes (S1/S2): before any bridge connection; never through start_refused
    writer = hold_writer("state", account_id)
    if writer.refused is not None:
        refuse_duplicate(account_id, writer.refused, writer.holder_pid)
    boot_id, boot_at = uuid.uuid4().hex, pd.Timestamp.now("UTC")     # this start's id on every row it writes
    settings = load_settings()
    bridge = accounts.bridge_endpoint(account_id)
    info: Any = None                                       # the terminal's account read (None: the paper stand-in)
    verify: Callable[[Any], str | None] | None = None      # R1: the start check, run again on every account read
    if bridge is not None:
        # terminal on another machine (Oracle free tier: MT5 under Wine); a bridge failure ends this process and the
        # service manager restarts it, so restart reconciliation settles any order whose result was lost (row X7)
        from goldbot.execution.bridge import RemoteBroker
        broker: Any = RemoteBroker(bridge[0], bridge[1], name=f"mt5-remote-{account_id}",
                                   observe_only=acc.is_observe_only)      # ADR 0063 (refused above already)
        info = broker.account()
        why = accounts.verify_terminal_account(acc, info)
        if why:
            start_refused(acc, f"refusing to trade {account_id} through the bridge: {why}", info)
        verify = verify_account(acc)
    elif sys.platform == "win32":
        from goldbot.execution.market_watch import account_symbols
        from goldbot.execution.mt5_adapter import MT5Broker
        acc = accounts.ensure_login(acc)
        broker = MT5Broker(terminal_path=acc.terminal_path, login=acc.login, password=accounts.account_password(acc),
                           server=acc.server, server_tz=acc.server_tz, symbol=acc.symbol, account_label=account_id,
                           # the terminal can be switched to another login after this start check: every entry is
                           # checked again before it is sent (closes never are), as the bridge does
                           verify=lambda info: accounts.verify_terminal_account(acc, info),
                           symbols=account_symbols(acc))   # lane L4: every book's symbol selected in Market Watch
        info = broker.account()
        why = accounts.verify_terminal_account(acc, info)
        if why:
            start_refused(acc, f"refusing to trade {account_id}: {why}", info)
        verify = verify_account(acc)
    elif os.environ.get(PAPER_ENGINE_ENV) == "1":
        from goldbot.execution.paper import PaperBroker
        broker = PaperBroker(symbol=acc.symbol)
        log.warning("%s=1: running %s against the paper broker (developer stand-in)", PAPER_ENGINE_ENV, account_id)
    else:
        start_refused(acc, f"refusing to start {account_id}: no MT5 bridge (mt5-bridge-url/token in the keyring) "
                           "and no local terminal on this host")
    try:
        why = symbol_terms_problem(broker.symbol_info(acc.symbol))
    except Exception as exc:  # noqa: BLE001 - a symbol the terminal cannot describe is never traded
        why = f"symbol_info({acc.symbol}) unavailable ({type(exc).__name__})"
    if why:
        start_refused(acc, f"refusing to trade {account_id}: {why}")
    wind_down = not acc.enabled and disabled_wind_down(acc, broker)   # refuses when nothing of its own is open
    wind_down_reason = WIND_DOWN_DISABLED if wind_down else None
    # multi-instrument demo (lane L3): the account's other instruments, one SymbolBook each (engine/books.py)
    # BACKLOG 117: the last good arm rows (aux.db) keep a bad row's arm configured (entries refused, exits run)
    explore_cfg = exploration.config_for(acc, state_dir="state")
    instruments = resolve(instrument_books)(acc, broker, explore_cfg)
    paper =resolve(paper_stand_in)(broker)
    policy = resolve(engine_limits_policy)(settings, acc, paper=paper, state_dir="state",
                                           accounts=list(configured.values()))
    limits = policy.defaults
    # ADR 0106 (review H1, both ways): a live account or a terminal that is not demo never trades without the owner's
    # real-money limits. A start that finds them off forces them on and winds down: every entry refused
    # (`account_disabled`), exits keep running; the journal and the state file (`wind_down`) say why
    if why := real_money_start_problem(acc, info, limits, paper=paper):
        log.error("%s: %s; starting wound down (entries refused, exits run) with the real-money limits forced on",
                  account_id, why)
        policy.defaults = limits = limits.model_copy(update={"real_money": True, "adv_reference": {}})
        wind_down = True
        wind_down_reason = f"{REAL_MONEY_MISMATCH}: {why}"     # health FAILs on it by name
    # proposals go to the approval bus in state/; the dashboard and the Telegram service decide through it
    center = ApprovalCenter(set(settings.telegram.allowed_user_ids), bus=ApprovalBus("state"))
    registry_file = Path(settings.research.models_dir) / "registry.json"

    population_file = Path("state") / "population.json"

    def champions() -> dict:
        # no champion for an agent -> no model -> the engine never proposes for it (no placeholder probabilities)
        return ModelRegistry(settings.research.models_dir).champion_models()

    def live_versions() -> dict[str, str]:
        # agent -> its champion's version: only that version's shadow wins clear its loss-streak throttle (BACKLOG 21)
        reg = ModelRegistry(settings.research.models_dir)
        return {aid: ch.version for aid in reg.agent_ids() if (ch := reg.champion(aid)) is not None}

    def shadow_set() -> dict:
        return rule_shadow_set(settings.research.models_dir, population_file)

    def population_view() -> tuple[list, dict[str, float]]:
        """Agents in the shadow book (live, shadow, recently retired) and the live agents' capital shares."""
        pop = Population(population_file)
        pop.ensure_founders(pd.Timestamp.now("UTC"))
        members = pop.in_book()
        # ADR 0037 amendment 4: a probe_only account trades no live agent (the engine refuses one anyway)
        shares = {} if acc.probe_only else {m.agent_id: m.capital_weight for m in members if m.status == "live"}
        return [m.specialist() for m in members], shares

    shadow_host = is_shadow_host(acc, settings)

    agents, live_shares = population_view()
    eng = Engine(EngineConfig(account_id=account_id, broker_name=acc.broker, mode=acc.mode, declared_class=acc.account_class, approval_mode=acc.approval_mode, symbol=acc.symbol,
                              release_symbol=release_symbol(settings, acc),
                              cost_probe=acc.cost_probe.enabled, cost_probe_budget=acc.cost_probe.budget_share,
                              cost_probe_max_open=acc.cost_probe.max_open, cost_probe_max_loss=acc.cost_probe.max_loss,
                              cost_probe_scheduled=acc.cost_probe.scheduled,
                              cost_probe_hours_utc=acc.cost_probe.hours_utc,
                              # None unless enabled (plan 2026-10-25); gold's book runs gold's arms only
                              exploration_config=exploration.book_config(explore_cfg, GOLD),
                              lot=acc.lot,                  # ADR 0125 4a: the account's lot setting
                              shadow_max_open=settings.shadow.max_open_per_agent,
                              # WS-4: 1d/1w exploration arms ship dark; their warm-up (engine/long_bars.py)
                              timeframes_live=tuple(settings.engine.timeframes_live),
                              long_history_dir=settings.engine.history_root(settings.data_root),
                              history_min_bars=warm_start_min_bars(settings, acc),   # backlog 155: fail closed
                              magic_base=acc.magic_base, server_tz=acc.server_tz, state_dir="state", data_root=settings.data_root,
                              shadow_host=shadow_host, probe_only=acc.probe_only, wind_down=wind_down,
                              wind_down_reason=wind_down_reason, halt_checks=True,
                              # ADR 0062: a 24/7 symbol's own calendar and weekend window (off on every other account)
                              always_open=acc.sessions == "always_open", pauses=acc.pauses,
                              weekend_window=acc.weekend_window if acc.weekend_only else None,
                              # the blackout is computed on every engine; whether it refuses entries is the gate's
                              # `blackout_entries` (engine_limits)
                              news_blackout=True,
                              demo_weekend_flat=engine_weekend_flat(acc),   # demo-limits ADR 2026-11-02
                              blackout_before_min=settings.risk.blackout.before_min,
                              blackout_after_min=settings.risk.blackout.after_min,
                              shock_blackout_min=settings.news.shock_blackout_min,
                              shock_min_relevance=settings.news.shock_min_relevance,
                              shock_rule_cap_min=settings.news.rule_shock_cap_min_per_day, live_clock=True,
                              broker_bars=bridge is not None,   # through the bridge only (engine/broker_bars.py)
                              approval_window_s=settings.risk.approval_window_seconds,
                              swap_prior=settings_swap(settings), instruments=instruments, boot_id=boot_id,
                              shadow_score=settings.research.self_retrain.shadow_score,   # ADR 0101
                              model_gate=engine_model_gate(acc),            # ADR 0101: demo only
                              # the vantage cohort's count-only pairs (D3 section 5): never gated, read once here
                              count_only_arms=shadow_scoring.count_only_for(configured.values(), acc.broker),
                              deep_policy=engine_deep_policy(acc),          # dp-v1 G4: demo only
                              rl_variant=engine_rl_variant(acc),            # rl-v1 7a R1: demo probe_only only
                              cost_record=settings.costs.engine_record,     # P5: the versioned engine cost of record
                              # demo non-gold fill audit 2026-11-03: the cost and the planned risk count commission
                              commission_per_lot_side_usd=settings.costs.commission_per_lot_side_usd.get(acc.broker,
                                                                                                         0.0)),
                 broker, agents,
                 champions(), center, limits=limits, limits_policy=policy, shadow_models=shadow_set() if shadow_host else None,
                 live_shares=live_shares, live_versions=live_versions())
    wire_terminal_check(eng, acc, verify)      # R1 (engine/terminal_account.py): None on the paper stand-in
    from goldbot.engine import rl_serve
    # rl-v1 (R201 slice A): dp-v1's served PCs on the exploration block of an account that serves a variant; any
    # failure leaves them off, so every RL decision is rl_gate:stale and nothing else changes
    rl_serve.wire(eng, settings.research.models_dir, load_dp_serve)
    wire_geo(eng, acc, settings)
    from goldbot.engine import history
    history.record_boot(eng, held=writer.held, at=boot_at)   # the nightly read proves this boot's rows by it
    if shadow_host and eng.store is not None:      # replica agents (box_break_close): carried state, shadow only
        resolve(attach_replica)(eng, settings)
    from goldbot.data.calendar import BrokerSessions, SessionTable
    # the session read runs on its own thread: through the bridge it gets its own client (a requests.Session is not
    # shared across threads); MT5Broker.trading_sessions makes no terminal call (documented hours)
    session_broker: Any = broker
    if bridge is not None:
        from goldbot.execution.bridge import RemoteBroker
        session_broker = RemoteBroker(bridge[0], bridge[1], name=f"mt5-remote-{account_id}-sessions")
    sessions = BrokerSessions(session_broker, acc.symbol, fallback=SessionTable(
        server_tz=acc.server_tz, always_open=acc.sessions == "always_open", pauses=acc.pauses))   # ADR 0062
    table = resolve(refresh_sessions)(sessions, pd.Timestamp.now("UTC"), None)     # once, before the loop starts
    if table is not None:
        eng.set_sessions(table)
    refresher = resolve(SessionRefresher)(sessions)
    # each other book: its broker's hours, its asset class's profile until read (L2 `session_profile`), own thread.
    # Incident 2026-11-02: no broker read before the loop (a cached table or the profile), then one book at a time
    from goldbot.engine import books
    from goldbot.execution.bridge import API_VERSION

    def session_protocol() -> int | None:     # review F4: the bridge's protocol (this code's own without a bridge)
        if bridge is None:
            return API_VERSION
        v = eng.bridge_compat
        return v.bridge_api_version if v is not None else None
    stagger = resolve(book_sessions)(eng, session_broker, account_id, acc.server_tz, pd.Timestamp.now("UTC"),
                                     protocol=session_protocol)
    book_refreshers = stagger.items
    compat: Any = None                      # BACKLOG 42: the bridge's methods, protocol and zone against this brain's
    if bridge is not None:
        from goldbot.ops.bridge_compat import BridgeCompatChecker, check_bridge, repo_commit
        brain_commit, url, tz, live = repo_commit(), bridge[0], acc.server_tz, acc.mode != "demo"
        # BACKLOG 135: a live account also needs the close-priority bridge (v7), else its entries are refused
        compat = BridgeCompatChecker(lambda: check_bridge(url, tz, brain_commit, live=live))
        resolve(begin_bridge_check)(eng, compat)   # blocked (unchecked) first, then one check before the loop starts
    # the history fill (engine/history.py) pulls ticks on its own thread, so through the bridge it gets its own client;
    # a direct MT5 terminal (one module-wide connection) is never called from a second thread: no fill without a bridge
    history_broker: Any = None
    if bridge is not None:
        from goldbot.execution.bridge import RemoteBroker
        history_broker = RemoteBroker(bridge[0], bridge[1], name=f"mt5-remote-{account_id}-history")
        # the broker's M1 bars (engine/broker_bars.py) on their own thread and client: one attempt, a short timeout,
        # so the tick thread never waits on the bridge for them
        bars_client = RemoteBroker(bridge[0], bridge[1], name=f"mt5-remote-{account_id}-bars",
                                   timeout_s=broker_bars.FETCH_TIMEOUT_S)
        bars_client.read_attempts = 1
        eng.broker_m1.fetcher = broker_bars.Fetcher(bars_client)
        attach_levels(eng, acc, bridge, Path(eng.cfg.state_dir))
        if len(eng.books) > 1:             # the non-gold books' warm-up (engine/book_backfill.py): own client
            from goldbot.engine import key_zones
            book_backfill.attach(eng, book_backfill.client(bridge[0], bridge[1], account_id),
                                 box=key_zones.box_key(bridge[0], getattr(acc, "box", None)),
                                 lock_dir=Path(eng.cfg.state_dir) / "locks")
        # entry orders (engine/order_send.py) on their own thread and client, with this account's order timeout, so a
        # slow fill neither stalls the tick thread nor raises as a tick error
        eng.order_sender = order_send.bridge_sender(bridge[0], bridge[1], name=f"mt5-remote-{account_id}-orders",
                                                    timeout_s=acc.order_timeout_s)
    warm = eng.warm_start(pd.Timestamp.now("UTC"), history_broker)   # store read only; the fill runs in the background
    for b in list(eng.books.values())[1:]:    # other books: their own stored minutes only (no tick fill yet: box memory)
        with books.using(eng, b):
            eng.warm_start(pd.Timestamp.now("UTC"), None)
    # stale_s: the RiskGate stale-tick limit bounds how far back the batched quote read reaches (books.QuoteFeed)
    feed = books.QuoteFeed(broker, stale_s=eng.gate.limits.stale_tick_seconds) if len(eng.books) > 1 else None
    log.info("engine %s started (%s), models: %s, %d 1m bars of history, risk per trade %.4f, limits %s", account_id,
             type(broker).__name__, sorted(eng.models), warm, limits.risk_per_trade, eng.limits_current.profile)
    def mtimes() -> tuple[float, ...]:
        return tuple(f.stat().st_mtime if f.exists() else -1.0 for f in (registry_file, population_file))

    seen = mtimes()
    last_check = time.time()
    watch.ready()                                  # READY=1: from here only this loop feeds the watchdog
    while True:
        watch.tick()                               # every pass, ticks or none: a stuck loop stops beating
        order_send.pass_started(eng)               # ADR 0097: the pass gap is the exit wait; entries' pass time from 0
        if feed is None:
            resolve(engine_pass)(eng, broker, acc.symbol)
        else:                                      # every book in turn, one thread: the serial gate (engine/books.py)
            books.account_pass(eng, broker, resolve(engine_pass), feed)
            book_backfill.step(eng)            # one book's history warm-up at a time; never raises
        try:                                       # D13: a finished background read is applied; the loop never waits
            table = refresher.collect(pd.Timestamp.now("UTC"), eng.sessions)
            if table is not None:
                eng.set_sessions(table)
        except Exception:
            log.exception("session refresh failed; keeping the last table")
        for b, r in book_refreshers:
            try:
                with books.using(eng, b):
                    if (t := r.collect(pd.Timestamp.now("UTC"), eng.sessions)) is not None:
                        eng.set_sessions(t)
            except Exception:
                log.exception("session refresh failed for %s; keeping the last table", b)
        try:                                       # incident 2026-11-02: the books' reads one at a time, never a burst
            stagger.step(pd.Timestamp.now("UTC"))
        except Exception:
            log.exception("session read not started; the books keep their tables")
        if compat is not None:                     # a finished bridge check is applied; the loop never waits for it
            try:
                resolve(apply_bridge_compat)(eng, compat.collect())
                resolve(expire_bridge_compat)(eng, pd.Timestamp.now("UTC"))
            except Exception:                      # fail closed for entries; exits never read the verdict
                log.exception("bridge compatibility verdict not applied; entries refused until the next check")
                from goldbot.ops.bridge_compat import unchecked
                prev = eng.bridge_compat
                eng.set_bridge_compat(unchecked("verdict could not be applied", since=prev.unchecked_since
                                                if prev is not None and prev.status == "unchecked" else None))
        if time.time() - last_check > 60:          # promotions by the scheduler take effect without a restart
            last_check = time.time()
            refresher.start(pd.Timestamp.now("UTC"))   # once per server day the read reaches the broker
            if compat is not None:
                compat.start()                     # GET /health on its own thread (BACKLOG 42)
            now_m = mtimes()
            if now_m != seen:
                seen = now_m
                try:
                    agents, live_shares = population_view()
                    eng.agents = {a.agent_id: a for a in agents}
                    eng.live_shares = live_shares
                    eng.models, eng.live_versions = champions(), live_versions()
                    if shadow_host:
                        eng.set_shadow_models(shadow_set())
                    log.info("reloaded: %d agents, %d live, models %s, shadow %s", len(eng.agents), len(live_shares),
                             sorted(eng.models), sorted(eng.shadow_models))
                except Exception as exc:   # noqa: BLE001 - one bad model or file never stops the engine (#494 H1)
                    log.error("model reload refused, keeping current models: %s", exc)
        time.sleep(0.25)


REPLICA_HISTORY_YEARS = 2


def is_shadow_host(acc: Account, settings: Settings) -> bool:
    """ADR 0037 amendment 4: one shadow book per deployment, run by the account flagged `shadow_host` in
    config/accounts.yaml (load_accounts refuses two enabled hosts). The book is priced on the canonical-cost broker, so
    a flag on another broker's account is logged and not hosted."""
    if not acc.shadow_host:
        return False
    cfg = settings.brokers.get(acc.broker)
    if not (cfg and cfg.canonical_costs):
        log.error("shadow_host is set on an account whose broker is not the canonical-cost broker: not hosted")
        return False
    return True


def attach_levels(eng: Any, acc: Account, bridge: tuple[str, str], state_dir: Path) -> None:
    """The key zones' long M15 history (engine/key_zones.py, display only). On `key_levels_history: long` the worker
    gets its own levels client (one attempt, 20 s), the MT5 box's key and the brain's lock dir (state/locks: one pull
    per box across every engine process) and waits a random delay before its first pull. On `short` it gets no client:
    the store cache, if any, and the engine's own bars are still used."""
    if acc.key_levels_history != "long":
        return
    from goldbot.engine import key_zones
    eng.key_zone_worker.attach(key_zones.levels_client(bridge[0], bridge[1], acc.account_id),
                               box=key_zones.box_key(bridge[0], getattr(acc, "box", None)),
                               lock_dir=Path(state_dir) / "locks")


def attach_replica(eng: Any, settings: Settings) -> None:
    """Serve replica-reading agents (smc boxes, money flow, structure) from the carried state in state/aux.db
    (`engine.replica_context.ReplicaShadow`), bootstrapped from the store's bars since `tv.replica_series_start`.
    Shadow only; any failure leaves the replica unset, so those agents propose nothing (fail closed)."""
    import pandas as pd

    from goldbot.db.connection import Database
    from goldbot.engine.replica_context import ReplicaShadow, StoreHistory
    try:
        # bounded bootstrap: at most the last REPLICA_HISTORY_YEARS full years (fixed per calendar year, so a restart in
        # the same year resumes the stored state). Enough: the boxes, money flow and range are windows of <= 313 bars;
        # the swing structure and seeded averages forget their start within a few 50-bar swings (weeks on 4h)
        floor = pd.Timestamp(f"{pd.Timestamp.now('UTC').year - REPLICA_HISTORY_YEARS}-01-01", tz="UTC")
        start = max(pd.Timestamp(settings.tv.replica_series_start, tz="UTC"), floor)
        eng._cands.replica = ReplicaShadow(Database.open(Path(eng.cfg.state_dir), "aux"), symbol=eng.cfg.symbol.lower(),
                                           history=StoreHistory(eng.store, eng.cfg.symbol, start), series_start=start)
    except Exception:
        log.exception("replica state not attached: replica agents propose nothing")


def paper_stand_in(broker: Any) -> bool:
    """True when the engine runs against the paper broker standing in for the account (by type, never by its `name`
    string: re-verification LOW). Only then is the account's absolute daily limit dropped (engine_limits)."""
    from goldbot.execution.paper import PaperBroker
    return isinstance(broker, PaperBroker)


def engine_weekend_flat(acc: Account) -> bool:
    """Demo-limits ADR 2026-11-02: the engine's `demo_weekend_flat`, from the account's flag on a demo probe_only
    account only (accounts.yaml refuses it anywhere else; checked again here). False on every other account."""
    return bool(acc.demo_weekend_flat and acc.mode == "demo" and acc.probe_only)


def blackout_entries(acc: Account, *, paper: bool = False) -> bool:
    """Demo-limits ADR 2026-11-02 (`RiskLimits.blackout_entries`): False, so the gate trades through a tier-1 news
    blackout, only on a demo probe_only account whose `news_blackout_entries` is false, against its real terminal
    (never the paper stand-in); True on every other account, as before."""
    return not (acc.mode == "demo" and acc.probe_only and not acc.news_blackout_entries and not paper)


def engine_model_gate(acc: Account) -> bool:
    """ADR 0101 / 0111: the engine's model gate flag, True only on a demo account whose accounts.yaml sets
    `model_gate` (refused at load anywhere else; checked again here, the second of three layers; the gate reads demo
    again at the signal, `shadow_scoring.gate`)."""
    return bool(acc.model_gate and acc.mode == "demo")


def engine_deep_policy(acc: Account) -> bool:
    """dp-v1 G4: the engine's deep-policy flag, True only on a demo account whose accounts.yaml sets `deep_policy`
    (refused at load anywhere else; checked again here, the second of three layers; the demo predicate is read again
    at every decision, `exit_policy.permitted`, and by the RiskGate on every DP order, `RiskGate.demo_at_check`)."""
    return bool(acc.deep_policy and acc.mode == "demo")


def engine_rl_variant(acc: Account) -> Literal["A", "B", "C"] | None:
    """rl-v1 7a R1: the variant this engine's `<ARM>RL` rows serve, only on a demo probe_only account whose
    accounts.yaml names `rl_policy` (refused at load anywhere else; checked again here, the second of three layers;
    the demo predicate is read again at every decision, `rl_serve.permitted`, and by the RiskGate on every RL order)."""
    if acc.rl_policy is None or acc.mode != "demo" or not acc.probe_only:
        return None
    return acc.rl_policy.variant


def load_dp_serve(models_dir: str, *, bars: Any, native_of: Any) -> Any:
    """The one call into dp-v1's served trunk + PCA (`goldbot.engine.dp_serve.load`, the pinned and PRC-checked pair
    from config/models/dp_v1_served.yaml); kept to this adapter so a change of its signature is a one-line merge."""
    from goldbot.engine import dp_serve
    return dp_serve.load(models_dir, bars=bars, native_of=native_of)


def demo_unlimited(acc: Account, *, paper: bool = False) -> bool:
    """ADR 0097 (owner 2026-11-25: "there are no limits anymore for demo accounts"; `RiskLimits.demo_unlimited`): True
    only on a demo probe_only account whose accounts.yaml says `demo_unlimited: true` (refused at load anywhere else;
    checked again here), against its real terminal, never the paper stand-in. The gate checks the intent's own demo
    facts again (`RiskGate.unlimited`)."""
    return bool(acc.demo_unlimited and acc.mode == "demo" and acc.probe_only and not paper)


def engine_limits(settings: Settings, acc: Account, *, paper: bool = False) -> RiskLimits:
    """RiskLimits from settings.yaml `risk:`; a live account before the full-size gate (or with an unreadable phase
    file) gets the tiny-live risk per trade (and no minimum-lot exception). The account's own absolute daily loss
    limit (accounts.yaml, its deposit currency) applies only against its real terminal: `paper=True` (the paper broker
    standing in for it, a USD book) drops it, so paper and shadow evidence are not changed by a £ figure.

    ADR 0055 ("Option (a) for account `icm-live` only. Every other account and every default is unchanged"): a live
    account's enabled `pilot:` block (goldbot/risk/pilot.py) goes to the gate with its four changed rails, all read
    from that block: the per-trade maximum (`max_risk_frac`), the daily and weekly caps (`daily_cap_frac`,
    `weekly_cap_frac`, the amendment's fifth), `leverage_cap`, plus one position. Against the real terminal only.

    ADR 0106 decision 2: a live account against its real terminal is `real_money` (the owner's limits of
    goldbot/risk/real_money.py apply in the gate after everything set here) with the reference daily volumes of
    config/data/adv_reference.yaml; the pilot's fractions are bounded by those limits at load and its drawdown
    stages always run. Paper and demo: neither, so every demo decision is as before."""
    from goldbot.ops import accounts
    from goldbot.risk import RiskLimits
    from goldbot.risk.real_money import load_adv_reference
    limits = RiskLimits.from_settings(settings.risk, tiny_live=accounts.tiny_live_risk(acc))
    pilot = acc.pilot if acc.pilot.enabled and acc.is_live and not paper else None
    if pilot is not None:
        limits = limits.model_copy(update={"pilot": pilot, "max_positions": min(limits.max_positions,
                                                                                 pilot.max_positions),
                                           "max_risk_per_trade": pilot.max_risk_frac, "daily_cap": pilot.daily_cap_frac,
                                           "weekly_cap": pilot.weekly_cap_frac,
                                           "leverage_cap": pilot.leverage_cap})
    money = acc.is_live and not paper
    # plan 2026-10-25 (lane L1 contract): the exploration fence's account facts, never on the paper stand-in
    return limits.model_copy(update={"daily_loss_limit_abs": None if paper else acc.daily_loss_limit_abs,
                                     "probe_only": acc.probe_only and not paper,
                                     # PD 2026-10-26: the probe host's own open-position cap (demo probe_only only)
                                     **({"max_positions": acc.max_positions}
                                        if acc.max_positions is not None and not paper else {}),
                                     "exploration_arms": {} if paper else accounts.exploration_arm_caps(acc),
                                     # L2: a multi-instrument account's daily limit holds across its symbols
                                     "multi_symbol": bool(account_instruments(acc)) and not paper,
                                     # growth sprint 2026-11-01: the arms the gate sizes (demo probe_only only)
                                     "growth_arms": frozenset() if paper else accounts.growth_arm_ids(acc),
                                     # demo-limits ADR 2026-11-02: news blackout entries (demo probe_only only)
                                     "blackout_entries": blackout_entries(acc, paper=paper),
                                     # ADR 0097: no limits on a demo probe_only account that says so, the floor kept
                                     "demo_unlimited": demo_unlimited(acc, paper=paper),
                                     "demo_floor": settings.risk.demo_floor,
                                     # ADR 0106: the owner's real-money limits, a live account's real terminal only
                                     "real_money": money,
                                     "adv_reference": load_adv_reference() if money else {}})


def engine_limits_policy(settings: Settings, acc: Account, *, paper: bool = False, state_dir: str | Path = "state",
                         accounts: list[Account] | None = None) -> LimitsPolicy:
    """ADR 0032: the account's limits policy, which the engine resolves every account refresh: the defaults
    (`engine_limits`) and the controller, clamped to [default .. ceiling] on a demo account with `risk_overrides`,
    never above the defaults on any other account. The controller is ADR 0031's `AdaptiveLimitsController` (the
    nightly limits_job's decision, read from `state_dir`) on a demo account with ceilings while `risk.adaptive_limits`
    is on, else `StaticController` (the ceilings on such an account, the defaults elsewhere). `accounts`: every
    configured account, for the supervisor envelope (default: this one alone). The paper stand-in (`paper=True`)
    keeps the defaults: paper and shadow evidence are not changed by a demo profile."""
    from goldbot.engine.limits_apply import AdaptiveLimitsController
    from goldbot.ops.limits_job import adaptive_enabled, bounds_for
    from goldbot.risk.limits_profile import LimitsPolicy
    defaults = resolve(engine_limits)(settings, acc, paper=paper)
    if paper:
        return LimitsPolicy(acc.model_copy(update={"risk_overrides": None}), defaults)
    if not adaptive_enabled(settings, acc):
        return LimitsPolicy(acc, defaults)
    bounds = bounds_for(settings, acc, accounts if accounts is not None else [acc])
    return LimitsPolicy(acc, defaults, AdaptiveLimitsController(state_dir, acc.account_id, bounds))
