"""`reclaimed:<account>`: an MT5 box the provider reclaimed reads as a state, not as a FAIL that pages (P9-RECLAIM-EXPECTED).

An account is RECLAIMED when both hold: the operator recorded it (`python -m goldbot.ops.reclaim mark`, after the
read-only provider query of RUNBOOK 0.3f; goldbot/ops/reclaim.py says why the brain cannot detect it itself) and its
bridge does not answer /health (no bridge URL or no probe counts as not answering). Then:

* On a demo account run_checks skips every per-account check of that account (bridge, terminal, engine, entry_status,
  loop, caps, ...): with its box gone they could only FAIL, and the account's state is this one line instead. Its
  outage record in health_outages.db is dropped, so a rebuilt bridge starts clean instead of paging "answers again".
* A real-money account is never hidden by a marker (security S1 / trading-safety LOW-3, review 2026-12-16): its line
  is a FAIL marked CRITICAL whatever the broker-side protection ("real money with no bridge: time/weekend exits and
  the kill switch cannot act"), its per-account checks, box lines and outage record stay as they are.
* The line judges what still protects the money: the stop and target that rest with the broker, read from the
  engine's last published rows (`open_risk_positions`, which carry `sl` and `tp`). OK when there is no open position
  or every one has both; WARN (told on Telegram, NOTIFY_ON_WARN "reclaimed:") when one lacks either, the rows are
  incomplete or the engine state cannot be read. It also WARNs while the account's engine still writes its state (the per-account entry halt is that engine's unit stopped
  and disabled, RUNBOOK 0.3f step 2). Never a FAIL on a demo account: nothing on the brain can act on it.
* Entries on that account cannot be sent (no bridge) and its engine is stopped; every other account's engine, bridge,
  RiskGate and exits are untouched (the supervisor keeps the lost account's last exposure in the combined caps, the
  strict direction).
* The box's `checkout_drift:mt5:<box>` and `mt5_terminal` lines are skipped when `<box>` is the account's id or the box its record
  names (demo).

A marked account whose bridge answers again WARNs "marked reclaimed but the bridge answers" and is judged as usual:
a marker can never hide a live box. An unreadable record is no record (every account judged as usual, the FAIL
direction). Reporting only.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from typing import TYPE_CHECKING, Any

from goldbot.ops.checks._base import ENGINE_WARN_S, AccountRef, Check, Status, _age, _epoch, _read_json
from goldbot.ops.checks.registry import BLOCK_CORE, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext
    from goldbot.ops.reclaim import Reclaim

log = logging.getLogger("goldbot.health")
NAME = "reclaimed"
RUNBOOK = "RUNBOOK 0.3f"


def _unreachable(ctx: HealthContext, account_id: str) -> bool:
    try:
        url = ctx.get_secret(f"mt5-bridge-url-{account_id}")
    except Exception:                          # noqa: BLE001 - no URL readable: no bridge to answer
        url = None
    if not url or ctx.bridge_probe is None:
        return True
    try:
        return ctx.bridge_probe(url) is not None
    except Exception:                          # noqa: BLE001 - a probe that raises did not get an answer
        return True


def _forget_outage(ctx: HealthContext, account_id: str) -> None:
    from goldbot.ops.checks.bridge import BRIDGE_DOWN_FILE
    path = ctx.state_dir / BRIDGE_DOWN_FILE
    if not path.exists():
        return
    try:
        con = sqlite3.connect(path, timeout=5.0)
        try:
            with con:
                if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'bridge_outage'").fetchone() is not None:
                    con.execute("DELETE FROM bridge_outage WHERE account = ?", (account_id,))
        finally:
            con.close()
    except sqlite3.Error:
        log.warning("reclaimed %s: its bridge outage record could not be dropped", account_id)


def _read(ctx: HealthContext) -> tuple[dict[str, Reclaim], frozenset[str]]:
    """(the records of enabled accounts, the ones whose bridge does not answer), once per health run. A real-money
    account's outage record is kept: its bridge check is still judged (module docstring)."""
    hit = ctx.memo.get("reclaim")
    if hit is not None:
        got: tuple[dict[str, Reclaim], frozenset[str]] = hit
        return got
    from goldbot.ops import reclaim
    try:
        marks = reclaim.marked(ctx.state_dir)
    except (sqlite3.Error, OSError, ValueError) as exc:
        log.warning("reclaim record unreadable (%s): every account judged as usual", type(exc).__name__)
        marks = {}
    ids = {a.account_id for a in ctx.accounts}
    marks = {k: v for k, v in marks.items() if k in ids}
    down = frozenset(k for k in marks if _unreachable(ctx, k))
    for k in down - _live(ctx):
        _forget_outage(ctx, k)
    ctx.memo["reclaim"] = (marks, down)
    return marks, down


def _live(ctx: HealthContext) -> frozenset[str]:
    return frozenset(a.account_id for a in ctx.accounts if a.live)


def reclaimed_accounts(ctx: HealthContext) -> frozenset[str]:
    """The demo accounts health reads as reclaimed, whose per-account checks are skipped (module docstring); a
    real-money account is never in it. Never raises."""
    try:
        return _read(ctx)[1] - _live(ctx)
    except Exception:                          # noqa: BLE001 - never stops the report: judged as usual instead
        log.exception("reclaim state not read: every account judged as usual")
        return frozenset()


def reclaimed_boxes(ctx: HealthContext) -> frozenset[str]:
    """The names a reclaimed demo account's box may have in the drift list and in a deploy plan: the account's id, and
    the box name when its record gives one."""
    try:
        marks, down = _read(ctx)
        live = _live(ctx)
    except Exception:                          # noqa: BLE001 - as reclaimed_accounts
        return frozenset()
    return frozenset(n for k, r in marks.items() if k in down and k not in live for n in (k, r.box) if n)


def _set(v: Any) -> bool:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f) and f > 0


def _protection(ctx: HealthContext, account_id: str) -> tuple[bool, str, float | None]:
    """(proven, what the engine's last rows say, their age in seconds or None)."""
    try:
        e = _read_json(ctx.state_dir / f"engine_{account_id}.json")
        rows = e.get("open_risk_positions")
        age = _epoch(ctx.now) - float(e.get("ts", 0))
    except (OSError, ValueError, AttributeError, TypeError):
        return False, "protection unknown: no readable engine state; check the account's positions in MT5", None
    last = f"at the engine's last read {_age(age)} ago"
    counted = e.get("open_positions")
    if not isinstance(rows, list) or int(e.get("positions_unreadable") or 0) or (
            isinstance(counted, int) and counted > len(rows)):
        return False, (f"protection unknown {last}: its position rows are missing or incomplete; check the account's "
                       "positions in MT5"), age
    if not rows:
        return True, f"0 open positions {last}", age
    pid = [str(r.get("position_id")) if isinstance(r, dict) else "?" for r in rows]
    no_sl = [p for p, r in zip(pid, rows) if not (isinstance(r, dict) and _set(r.get("sl")))]
    no_tp = [p for p, r in zip(pid, rows) if not (isinstance(r, dict) and _set(r.get("tp")))]
    if not no_sl and not no_tp:
        return True, (f"{len(rows)} open position(s), each with a broker stop and target {last}: they close at the "
                      "broker"), age
    parts = ([f"{', '.join(no_sl)} without a stop"] if no_sl else []) + (
        [f"{', '.join(no_tp)} without a target"] if no_tp else [])
    return False, (f"protection unproven {last}: {len(rows)} open, {'; '.join(parts)}. Set them in MT5 (the broker's "
                   f"web or mobile terminal), or on demo accept and record it in the incident ({RUNBOOK} step 1)"), age


def _line(ctx: HealthContext, ref: AccountRef | None, r: Reclaim, down: bool) -> Check:
    name = f"{NAME}:{r.account}"
    box = f", box {r.box}" if r.box else ""
    head = f"host reclaimed ({r.cause}, marked {r.marked:%Y-%m-%d %H:%M} UTC{box})"
    if not down:
        return Check(name=name, status="warn", reason=(
            f"{head} but the bridge answers /health: the box is back or rebuilt, judged as usual. Once its engine runs "
            f"again: python -m goldbot.ops.reclaim clear {r.account}"))
    proven, what, age = _protection(ctx, r.account)
    parts = [what]
    status: Status = "ok" if proven else "warn"
    if age is not None and age < ENGINE_WARN_S:
        status = "warn"
        parts.append(f"its engine still writes its state: stop it, `sudo systemctl disable --now "
                     f"goldbot-engine@{r.account} goldbot-bridge-tunnel@{r.account}` ({RUNBOOK} step 2)")
    if ref is not None and ref.live:
        status = "fail"
        parts.insert(0, "real money with no bridge: time/weekend exits and the kill switch cannot act")
    reason = (f"{head}: no bridge, so no entries and no position management by goldbot on this account; other "
              f"accounts unaffected. {'; '.join(parts)}. Rebuild from the stored wine backup only once a strategy is "
              f"proven ({RUNBOOK})")
    return Check(name=name, status=status, reason=(f"CRITICAL: {reason}" if status == "fail" else reason)[:700])


@register_check("global", block=BLOCK_CORE, pos=70)
def check_reclaimed(ctx: HealthContext) -> list[Check] | None:
    """`reclaimed:<account>` per recorded reclaim of an enabled account (module docstring); None without one."""
    marks, down = _read(ctx)
    if not marks:
        return None
    refs = {a.account_id: a for a in ctx.accounts}
    return [_line(ctx, refs.get(k), r, k in down) for k, r in sorted(marks.items())]
