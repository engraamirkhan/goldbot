"""Entry supply and silence of the demo exploring accounts: entry_silence:<account> and arm_load:<account>
(goldbot/ops/entry_silence.py)."""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check, Status
from goldbot.ops.checks.registry import BLOCK_ACCOUNT, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext


@register_check("account", block=BLOCK_ACCOUNT, pos=65, when=lambda ctx: ctx.entry_supply is not None)
def check_entry_silence(ctx: HealthContext, account_id: str) -> Check | None:
    """Incident 2026-11-09 (vantage-demo: no entry for 9.5 h of open market, nothing alerted). WARN, told on Telegram
    (NOTIFY_ON_WARN), when the exploring demo account (a) has no arm that may enter while its market has been open
    today and its day budget is unspent, or (b) went SILENCE_MIN minutes of London/New York market time without a
    fill today while arms may enter. Both are day-stable, so at most one warning per account per UTC day. None for
    an account that does not explore. Reporting only.

    Code review 2026-11-09: an arm config that cannot be read is read once per run (the exception is memoized) and
    every account is OK "not judged", never a FAIL per account (the settings and accounts checks report the config);
    a torn aux.db read keeps this process's last verdict for the account (no WARN -> OK -> WARN that re-tells the
    owner), or reports nothing when there is none (exploration_learning reports an unreadable aux.db)."""
    from goldbot.ops import entry_silence as es
    assert ctx.entry_supply is not None
    if "entry_supply" not in ctx.memo:                 # the config is read once per health run, not once per account
        try:
            ctx.memo["entry_supply"] = ctx.entry_supply()
        except Exception as exc:                       # noqa: BLE001 - reporting only: the config checks own the fault
            ctx.memo["entry_supply"] = exc
    view = ctx.memo["entry_supply"]
    name = f"entry_silence:{account_id}"
    if isinstance(view, Exception):
        return Check(name=name, status="ok", reason=f"not judged: arm config unreadable ({type(view).__name__})")
    s = view.get(account_id)
    if s is None:
        return None
    if (focus := es.focus_state(s, ctx.now)) is not None:      # owner focus directive 2026-12-15 (module docstring)
        return Check(name=name, status=focus[0], reason=focus[1][:700])
    key = (str(ctx.state_dir), account_id)
    try:
        v = es.evaluate(s, ctx.state_dir / "aux.db", account_id, ctx.now, ctx.sessions)
    except sqlite3.Error as exc:
        last = es._LAST.get(key)
        if last is None:
            return None
        return Check(name=name, status=last.status,
                     reason=f"{last.reason} [aux.db unreadable now ({type(exc).__name__}): last verdict kept]"[:700])
    reason = es.describe(v)
    try:                                               # ADR 0095: the cohort's week so far, where the account has one
        line = es.cohort_line(s, ctx.state_dir / "aux.db", ctx.now)
    except Exception as exc:                       # noqa: BLE001 - reporting only: never fails the check
        line = f"cohort week unreadable ({type(exc).__name__})"
    if line:
        reason = f"{reason[:380]}; {line}"
    out = Check(name=name, status="warn" if v.no_supply or v.silent else "ok", reason=reason[:700])
    es._LAST[key] = out
    return out


def _view(ctx: HealthContext) -> dict[str, object] | Exception:
    if "entry_supply" not in ctx.memo:                 # read once per health run (shared with entry_silence)
        assert ctx.entry_supply is not None
        try:
            ctx.memo["entry_supply"] = ctx.entry_supply()
        except Exception as exc:                       # noqa: BLE001 - reporting only: the config checks own the fault
            ctx.memo["entry_supply"] = exc
    view: dict[str, object] | Exception = ctx.memo["entry_supply"]
    return view


@register_check("account", block=BLOCK_ACCOUNT, pos=66, when=lambda ctx: ctx.entry_supply is not None)
def check_arm_load(ctx: HealthContext, account_id: str) -> Check | None:
    """arm_load:<account> (REGISTRY-MISSING-HEALTH, trading-safety review 2026-12-15): WARN, told on Telegram, when a
    row that would run on this exploring demo account is demoted at load or refused for a registry or evidence reason
    (the loader keeps it configured, entries refused, exits run: nothing pages otherwise; the start journal alone
    would hide it), or when the research registry cannot be read (every learning row then fails closed). OK with the
    count otherwise; None for an account that does not explore. Reporting only: the loader's own rule, read through
    the same cached supply view as entry_silence (goldbot/ops/entry_silence.py)."""
    view = _view(ctx)
    name = f"arm_load:{account_id}"
    if isinstance(view, Exception):
        return Check(name=name, status="ok", reason=f"not judged: arm config unreadable ({type(view).__name__})")
    s = view.get(account_id)
    if s is None:
        return None
    from goldbot.ops.entry_silence import AccountSupply
    assert isinstance(s, AccountSupply)
    parts: list[str] = []
    if s.load_refused:
        parts.append(f"{len(s.load_refused)} of {s.would_run} running row(s) demoted or refused at load, entries "
                     "refused, exits run: " + "; ".join(f"{a}: {why[:160]}" for a, why in sorted(s.load_refused.items())))
    if not s.registry_readable:
        parts.append("the research registry (state/research_registry.jsonl) is missing or unreadable: every learning "
                     "row fails closed at load")
    status: Status = "warn" if parts else "ok"
    if not parts:
        parts.append(f"{s.would_run} running row(s), none demoted or refused at load")
    return Check(name=name, status=status, reason=("; ".join(parts) + ("; RUNBOOK 'Arm demoted at load'" if
                                                                       status == "warn" else ""))[:700])
