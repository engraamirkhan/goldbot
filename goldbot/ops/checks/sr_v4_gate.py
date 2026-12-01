"""The sr-v4 Phase B gate's health check (trading-safety M1 on the Phase B branch; goldbot/engine/shadow_scoring.py
`v4_gate`, its tables goldbot/db/sr_v4_tables.py). The gate fails closed on every input it cannot vouch for, so its
failure modes are invisible in fills: this check makes each one visible.

  sr_v4_gate   FAIL when an active or shadow sr-v4 model of a bound arm (SR_V4_GATED, at its account's broker) has no
               `sr_v4_serving_params` row or no `sr_v4_ceiling_baseline` row: the gate refuses every entry
               (`stale:no_serving_params` / `stale:no_ceiling_baseline`) until register-serving is run.
               WARN while a bound pair has a `sr_v4_gate_suspended` row (its reason and trigger; clearing is the
               owner-recorded config change of the Phase B runbook).
               WARN when, on the last completed trading session day, the pair had no live decision (kept / rejected
               / explore) at all; judged once the gate has decided anything for the pair.
               WARN when a bound account is not configured or has `model_gate` off (the gate is then silently off).
               Otherwise ok, with the pair's last-day counts.

  sr_v4_gate_rates:<account>   one line per bound account, in NOTIFY_ON_WARN (BACKLOG 288 (2)). Each rate rule is
               judged only once its denominator reaches MIN_DECISIONS, so 1/1 = 100 % just after 00:00 UTC does not
               flap.
               WARN when, on the last completed trading session day, stale refusals are more than STALE_MAX of a
               bound pair's decisions.
               WARN, from the account's engine state (engine_<account>.json `shadow_scoring`, its `today` block: the
               counts of the current UTC day, so a burst clears the next day; trading-safety C2 on d6ebf2cf), when
               more than RATE_MAX of today's gate decisions had a late or refused vector build (`gate_build_late`,
               `gate_build_dropped`: such a decision refuses stale:no_vector) or failed open (`gate_fail_open`), or
               more than RATE_MAX of today's score writes failed (`write_failed`: the vector and the score rows share
               one transaction, so the harm watch's third ĝ source is lost with it, quant F4.2). WARN when it
               published `worker_alive` false (no build runs) or a block it could not build ({"error": ...}). No
               engine file, no block, no `today` (an older engine) or a `today` of another day: no engine rule.
               Otherwise ok, with the counts.

Why two lines (SRE, BACKLOG 288 (2)): the Telegram path tells the owner when a check's status changes. A suspension
or a model_gate that is off keeps sr_v4_gate at WARN for days (clearing is a recorded config change), so a scorer
failure on the same line would change nothing and never be told. Adding `sr_v4_gate` to NOTIFY_ON_WARN would have
had that blind spot, and it would also have paged on states the team sets on purpose. The rates change within a day
and each one means entries are refused or evidence is lost now, so they get their own notifying line per account.
A FAIL on either line is told as every FAIL is.

Absent without an aux.db. Reads aux.db read-only, the engine state files and config/accounts.yaml (no keyring). No
order path.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "sr_v4_gate"
STALE_MAX = 0.50
SERVED = ("active", "shadow")


def last_trading_day(now: pd.Timestamp) -> str:
    """The trading (Mon-Fri) session day before the one `now` falls in."""
    import numpy as np

    from goldbot.research import exploration_data as EX
    today = np.datetime64(str(EX.session_day(now)), "D")
    return str(np.busday_offset(today, -1, roll="forward"))


def _has(con: sqlite3.Connection, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


RATE_MAX = 0.05                  # share of today's gate decisions (or score writes) that WARNs when exceeded
MIN_DECISIONS = 20               # a rate rule is judged only from this many in its denominator (no 1/1 = 100 % flap)
RATES = "sr_v4_gate_rates"
DECISIONS = ("gate_kept", "gate_refused", "gate_sampled", "gate_stale", "gate_fail_open")   # the gate's verdicts


def scorer_block(state_dir: Path, account: str) -> dict[str, Any] | None:
    """The `shadow_scoring` block the account's engine published in its state file; None without the file, the block
    or a readable file (the engine checks report those)."""
    import json
    try:
        block = json.loads((state_dir / f"engine_{account}.json").read_text(encoding="utf-8")).get("shadow_scoring")
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return block if isinstance(block, dict) else None


def scorer_rules(account: str, block: Mapping[str, Any], now: pd.Timestamp) -> tuple[list[str], list[str]]:
    """(warns, parts) of one bound account's shadow_scoring block (module docstring)."""
    import pandas as pd
    if "error" in block and "submitted" not in block:
        return [f"{account} engine: shadow_scoring block unreadable (the engine could not build it: "
                f"{str(block['error'])[:80]}; see its log)"], []
    warns: list[str] = []
    if block.get("worker_alive") is False:
        warns.append(f"{account} engine: the shadow scoring worker is not alive (no gate vector is built: every gated "
                     "entry refuses stale:no_vector)")
    today = block.get("today")
    day = str(pd.Timestamp(now).tz_convert("UTC").date())
    if not isinstance(today, dict) or today.get("day") != day:
        return warns, [f"{account} engine: no gate or scoring counts for {day}"]

    def n(key: str) -> int:
        try:
            return int(today.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    decided = sum(n(k) for k in DECISIONS)
    builds = n("gate_build_late") + n("gate_build_dropped")
    writes = n("scored") + n("write_failed")
    rates = (("late or dropped gate builds", builds, decided), ("generic gate fail-opens", n("gate_fail_open"), decided),
             ("failed score writes", n("write_failed"), writes))
    text = ", ".join(f"{what} {k}/{of}" + (f" (under {MIN_DECISIONS}: not judged)" if of < MIN_DECISIONS else "")
                     for what, k, of in rates)
    over = [f"{what} {k}/{of} = {k / of:.0%}" for what, k, of in rates if of >= MIN_DECISIONS and k / of > RATE_MAX]
    if over:
        warns.append(f"{account} engine {day}: " + "; ".join(over) + f" > {RATE_MAX:.0%}")
        return warns, []
    return warns, [f"{account} engine {day}: {text}"]


def _day_bounds(now: pd.Timestamp) -> tuple[str, int, int]:
    """The last trading day and its session's [start, end) in epoch ns."""
    import pandas as pd

    from goldbot.research.exploration_data import session_start
    day = last_trading_day(now)
    nxt = str(pd.Timestamp(day) + pd.Timedelta(days=1))[:10]
    return day, int(session_start(day).value), int(session_start(nxt).value)


def _day_counts(con: sqlite3.Connection, account: str, arm: str, lo: int, hi: int) -> tuple[int, int, int] | None:
    """(decisions, stale, live) of the pair in [lo, hi); None before the gate ever decided for it."""
    if not _has(con, "sr_v4_gate_decisions") or con.execute(
            "SELECT 1 FROM sr_v4_gate_decisions WHERE account = ? AND arm = ? LIMIT 1",
            (account, arm)).fetchone() is None:
        return None
    n, stale, live = con.execute(
        "SELECT COUNT(*), SUM(outcome = 'stale'), SUM(outcome IN ('kept', 'rejected', 'explore')) "
        "FROM sr_v4_gate_decisions WHERE account = ? AND arm = ? AND decision_ns >= ? AND decision_ns < ?",
        (account, arm, lo, hi)).fetchone()
    return int(n or 0), int(stale or 0), int(live or 0)


def judge(con: sqlite3.Connection, now: pd.Timestamp, accounts: dict[str, Any],
          gated: frozenset[tuple[str, str]]) -> Check:
    """The sr_v4_gate rules of the module docstring over every bound (account, arm) pair."""
    fails: list[str] = []
    warns: list[str] = []
    parts: list[str] = []
    day, lo, hi = _day_bounds(now)
    for account, arm in sorted(gated):
        acc = accounts.get(account)
        if acc is None:
            warns.append(f"{account}/{arm}: the account is not configured (the sr-v4 gate and model_gate are off)")
            continue
        if not bool(getattr(acc, "model_gate", False)):
            warns.append(f"{account}/{arm}: model_gate is off on {account} (the sr-v4 gate is off)")
        broker = str(acc.broker)
        models = [str(r[0]) for r in con.execute(
            "SELECT model_version FROM self_retrain_models WHERE broker = ? AND arm_id = ? AND spec_version = 'sr-v4' "
            f"AND status IN ({', '.join('?' for _ in SERVED)}) ORDER BY model_version", (broker, arm, *SERVED))]
        for mv in models:
            for table in ("sr_v4_serving_params", "sr_v4_ceiling_baseline"):
                ok = _has(con, table) and con.execute(f"SELECT 1 FROM {table} WHERE model_version = ?",
                                                      (mv,)).fetchone() is not None
                if not ok:
                    fails.append(f"{account}/{arm}: {mv} has no {table.removeprefix('sr_v4_')} row (the gate refuses "
                                 "every entry; run register-serving)")
        if _has(con, "sr_v4_gate_suspended"):
            for mv, reason, trigger in con.execute("SELECT model_version, reason, trigger FROM sr_v4_gate_suspended "
                                                   "WHERE account = ? AND arm = ? ORDER BY written_ns", (account, arm)):
                warns.append(f"{account}/{arm} suspended ({mv}): {reason}; trigger {str(trigger)[:200]}")
        counts = _day_counts(con, account, arm, lo, hi)
        if counts is None:
            parts.append(f"{account}/{arm}: no decision yet")
            continue
        n, stale, live = counts
        parts.append(f"{account}/{arm} {day}: {n} decisions, {live} live, {stale} stale")
        if not live:
            warns.append(f"{account}/{arm}: no live decision on {day} (every candidate refused stale or none seen)")
    if fails:
        return Check(name=NAME, status="fail", reason="; ".join(fails + warns + parts))
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts) or "no sr-v4 gated pair")


def judge_rates(con: sqlite3.Connection, now: pd.Timestamp, gated: frozenset[tuple[str, str]],
                scorer: Mapping[str, Mapping[str, Any] | None]) -> list[Check]:
    """One `sr_v4_gate_rates:<account>` line per bound account (module docstring); `scorer`: each bound account's
    published shadow_scoring block (`scorer_block`)."""
    day, lo, hi = _day_bounds(now)
    out: list[Check] = []
    for account in sorted({a for a, _ in gated}):
        warns: list[str] = []
        parts: list[str] = []
        for arm in sorted(arm for a, arm in gated if a == account):
            counts = _day_counts(con, account, arm, lo, hi)
            if counts is None:
                parts.append(f"{account}/{arm}: no decision yet")
                continue
            n, stale, _ = counts
            if n >= MIN_DECISIONS and stale / n > STALE_MAX:
                warns.append(f"{account}/{arm}: stale refusals {stale}/{n} = {stale / n:.0%} of {day}'s decisions "
                             f"> {STALE_MAX:.0%}")
            else:
                parts.append(f"{account}/{arm} {day}: stale {stale}/{n}"
                             + (f" (under {MIN_DECISIONS}: not judged)" if n < MIN_DECISIONS else ""))
        block = scorer.get(account)
        if block is not None:
            w, p = scorer_rules(account, block, now)
            warns += w
            parts += p
        name = f"{RATES}:{account}"
        out.append(Check(name=name, status="warn", reason="; ".join(warns + parts)) if warns
                   else Check(name=name, status="ok", reason="; ".join(parts)))
    return out


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=173, when=_brain)
def check_sr_v4_gate(ctx: HealthContext) -> Check | None:
    """The sr-v4 gate's fail-closed causes made visible (module docstring)."""
    import pandas as pd

    from goldbot.config import SR_V4_GATED
    from goldbot.db.connection import db_path
    from goldbot.ops import accounts as ACC
    if not SR_V4_GATED:
        return None
    try:
        accounts = dict(ACC.load_accounts(logins=False))
    except Exception as exc:          # noqa: BLE001 - which accounts are bound is unknown: say so
        return Check(name=NAME, status="warn", reason=f"can't read the accounts: {type(exc).__name__}")
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if not _has(con, "self_retrain_models"):
                return None
            return judge(con, now, accounts, SR_V4_GATED)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="fail", reason=f"can't read the sr-v4 gate tables: {type(exc).__name__}")


@register_check("global", block=BLOCK_TAIL, pos=181, when=_brain)   # 176 is pit_stamp_epoch (carrier collision)
def check_sr_v4_gate_rates(ctx: HealthContext) -> list[Check] | None:
    """The sr-v4 gate's rate rules, one notifying line per bound account (module docstring)."""
    import pandas as pd

    from goldbot.config import SR_V4_GATED
    from goldbot.db.connection import db_path
    if not SR_V4_GATED:
        return None
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    accounts = sorted({a for a, _ in SR_V4_GATED})
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if not _has(con, "self_retrain_models"):
                return None
            scorer = {a: scorer_block(Path(ctx.state_dir), a) for a in accounts}
            return judge_rates(con, now, SR_V4_GATED, scorer)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return [Check(name=f"{RATES}:{a}", status="warn",
                      reason=f"can't check: the sr-v4 gate tables are unreadable ({type(exc).__name__})")
                for a in accounts]
