"""The sr-v4 Phase B gate's health check (trading-safety M1 on the Phase B branch; goldbot/engine/shadow_scoring.py
`v4_gate`, its tables goldbot/db/sr_v4_tables.py). The gate fails closed on every input it cannot vouch for, so its
failure modes are invisible in fills: this check makes each one visible.

  sr_v4_gate   FAIL when an active or shadow sr-v4 model of a bound arm (SR_V4_GATED, at its account's broker) has no
               `sr_v4_serving_params` row or no `sr_v4_ceiling_baseline` row: the gate refuses every entry
               (`stale:no_serving_params` / `stale:no_ceiling_baseline`) until register-serving is run.
               WARN while a bound pair has a `sr_v4_gate_suspended` row (its reason and trigger; clearing is the
               owner-recorded config change of the Phase B runbook).
               WARN when, on the last completed trading session day, stale refusals are more than STALE_MAX of the
               pair's decisions, or the pair had no live decision (kept / rejected / explore) at all; judged once the
               gate has decided anything for the pair.
               WARN when a bound account is not configured or has `model_gate` off (the gate is then silently off).
               WARN when the bound account's engine published (engine_<account>.json `shadow_scoring`, counts since
               the engine started) a failed score write (`write_failed`: the scorer's vector and score rows share one
               transaction, so the harm watch's third ĝ source is lost with it, quant F4.2), a dropped gate vector
               build (`gate_build_dropped`: that decision refuses stale:no_vector), a build that finished past its
               signal's deadline (`gate_build_late`, PR #584) or a generic-gate fail-open (`gate_fail_open`); and
               when it published `worker_alive` false (PR #584: no build runs). No engine file or no block: nothing
               to read, no rule.
               Otherwise ok, with the pair's last-day counts.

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


SCORER_COUNTS = (("write_failed", "score write(s) failed"), ("gate_build_dropped", "gate vector build(s) dropped"),
                 ("gate_build_late", "gate vector build(s) past their deadline"),
                 ("gate_fail_open", "generic gate fail-open(s)"))
WORKER_DEAD = "worker_dead"      # `scorer_counts` key: 1 when the engine published worker_alive false


def scorer_counts(state_dir: Path, account: str) -> dict[str, int] | None:
    """The SCORER_COUNTS the account's engine published in its state file; None without the file or the block."""
    import json
    try:
        block = json.loads((state_dir / f"engine_{account}.json").read_text(encoding="utf-8")).get("shadow_scoring")
        if not isinstance(block, dict) or "error" in block:
            return None
        out = {k: int(block.get(k) or 0) for k, _ in SCORER_COUNTS}
        out[WORKER_DEAD] = int(block.get("worker_alive") is False)       # main's #584 liveness; absent: not judged
        return out
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def judge(con: sqlite3.Connection, now: pd.Timestamp, accounts: dict[str, Any],
          gated: frozenset[tuple[str, str]], scorer: Mapping[str, Mapping[str, int] | None] | None = None) -> Check:
    """The rules of the module docstring over every bound (account, arm) pair; `scorer`: each bound account's
    published SCORER_COUNTS (`scorer_counts`)."""
    import pandas as pd

    from goldbot.research.exploration_data import session_start
    fails: list[str] = []
    warns: list[str] = []
    parts: list[str] = []
    day = last_trading_day(now)
    lo, hi = int(session_start(day).value), int(session_start(str(pd.Timestamp(day) + pd.Timedelta(days=1))[:10]).value)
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
        if not _has(con, "sr_v4_gate_decisions") or con.execute(
                "SELECT 1 FROM sr_v4_gate_decisions WHERE account = ? AND arm = ? LIMIT 1",
                (account, arm)).fetchone() is None:
            parts.append(f"{account}/{arm}: no decision yet")
            continue
        n, stale, live = con.execute(
            "SELECT COUNT(*), SUM(outcome = 'stale'), SUM(outcome IN ('kept', 'rejected', 'explore')) "
            "FROM sr_v4_gate_decisions WHERE account = ? AND arm = ? AND decision_ns >= ? AND decision_ns < ?",
            (account, arm, lo, hi)).fetchone()
        n, stale, live = int(n or 0), int(stale or 0), int(live or 0)
        parts.append(f"{account}/{arm} {day}: {n} decisions, {live} live, {stale} stale")
        if n and stale / n > STALE_MAX:
            warns.append(f"{account}/{arm}: stale refusals {stale}/{n} = {stale / n:.0%} of {day}'s decisions "
                         f"> {STALE_MAX:.0%}")
        if not live:
            warns.append(f"{account}/{arm}: no live decision on {day} (every candidate refused stale or none seen)")
    for account in sorted({a for a, _ in gated}):
        counts = (scorer or {}).get(account)
        if counts is None:
            continue
        text = ", ".join(f"{int(counts.get(k, 0))} {what}" for k, what in SCORER_COUNTS)
        if counts.get(WORKER_DEAD):
            warns.append(f"{account} engine: the shadow scoring worker is not alive (no gate vector is built: every "
                         "gated entry refuses stale:no_vector)")
        if any(int(counts.get(k, 0)) for k, _ in SCORER_COUNTS):
            warns.append(f"{account} engine since its start: {text}")
        else:
            parts.append(f"{account} engine: {text}")
    if fails:
        return Check(name=NAME, status="fail", reason="; ".join(fails + warns + parts))
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts) or "no sr-v4 gated pair")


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
            scorer = {a: scorer_counts(Path(ctx.state_dir), a) for a, _ in SR_V4_GATED}
            return judge(con, now, accounts, SR_V4_GATED, scorer)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="fail", reason=f"can't read the sr-v4 gate tables: {type(exc).__name__}")
