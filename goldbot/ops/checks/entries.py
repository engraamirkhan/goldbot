"""Entry supply and silence of the demo exploring accounts: entry_silence:<account>, arm_load:<account>
(goldbot/ops/entry_silence.py), level_window:<account> (the box-level arms' refused windows) and
twin_recording:<account> (a control twin that records only part of its breaks)."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import ENGINE_FAIL_S, Check, Status, _epoch, _read_json
from goldbot.ops.checks.registry import BLOCK_ACCOUNT, register_check

if TYPE_CHECKING:
    from goldbot.ops.entry_silence import AccountSupply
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


def _lot_mismatch(ctx: HealthContext, account_id: str, lot: float | None) -> str | None:
    """Why the account's lot setting sends nothing, from the minimum lot its engine last read (`lot_terms` in
    engine_<account>.json); None on a match, with no level-touch row running, or while the terms are unknown."""
    from goldbot.engine.level_lot import mismatch
    if lot is None:
        return None
    try:
        terms = _read_json(ctx.state_dir / f"engine_{account_id}.json").get("lot_terms") or {}
        volume_min = float(terms["volume_min"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None                                    # the engine check owns an unreadable state file
    return (f"the account's lot {lot:g} is not the broker's minimum lot {volume_min:g}: the RiskGate refuses every "
            "level-touch entry (config/accounts.yaml `lot`)") if mismatch(lot, volume_min) else None


def _engine_refuses(ctx: HealthContext, account_id: str, s: AccountSupply) -> dict[str, str]:
    """The arms the running engine has refused since its start (`arms_refused` in its state file,
    `exploration_learning.published`) that a start now would run, or start on their day -> its reason. The engine reads
    the registry and the rows once, at its start, so a K row booked later changes nothing until a restart. Empty while
    the file is unreadable (the engine check owns that) or from a release that does not publish them."""
    try:
        got = _read_json(ctx.state_dir / f"engine_{account_id}.json").get("arms_refused")
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(got, dict):
        return {}
    return {a: str(why) for a, why in sorted(got.items()) if (arm := s.arms.get(a)) is not None
            and arm.outside_cohort is None and (arm.blocked is None or a in s.not_started)}


WINDOW_REFUSED_WARN_S = 24 * 3600    # this much of an arm's closes refused in a row (24 h of bars, so no weekend counts)


def _refused_windows(ctx: HealthContext, account_id: str) -> list[str] | None:
    """The box-level arms the running engine has refused every close of for WINDOW_REFUSED_WARN_S of closes in a row
    (`level_window_refused` in its state file, `level_touch.published`; finding BXL-LIVE-BOX-WINDOW): each refusal is
    journalled, a run of them told nobody. An arm's row that cannot be read is left out, never the others. Empty while
    no engine writes the file: `engine:<account>` owns that. None when the running engine did not publish them."""
    from goldbot.config import tf_seconds
    try:
        e = _read_json(ctx.state_dir / f"engine_{account_id}.json")
        if abs(_epoch(ctx.now) - float(e["ts"])) > ENGINE_FAIL_S:
            return []
        rows = e["level_window_refused"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return []
    if not isinstance(rows, dict):
        return None
    out: list[str] = []
    for a, r in sorted(rows.items()):
        try:
            if int(r["closes"]) * tf_seconds(r["tf"]) >= WINDOW_REFUSED_WARN_S:
                out.append(f"{a}: {r['closes']} {r['tf']} closes since {str(r['since'])[:16]} ({r['reason']})")
        except (ValueError, TypeError, KeyError):
            continue
    return out


@register_check("account", block=BLOCK_ACCOUNT, pos=66, when=lambda ctx: ctx.entry_supply is not None)
def check_arm_load(ctx: HealthContext, account_id: str) -> Check | None:
    """arm_load:<account> (REGISTRY-MISSING-HEALTH, trading-safety review 2026-12-15): WARN, told on Telegram, when a
    row that would run on this exploring demo account is demoted at load or refused for a registry or evidence reason
    (the loader keeps it configured, entries refused, exits run: nothing pages otherwise; the start journal alone
    would hide it), or when the research registry cannot be read (every learning row then fails closed), or when the
    account's lot setting is not the broker's minimum lot while level-touch rows run at it (ADR 0125 4a: the RiskGate
    refuses each of their entries). A row that only waits for its K booking is named, not warned, through its `since` day
    (`AccountSupply.waits_for_k`), and so is one that only waits for that day (`waits_for_day`). WARN too when the
    running engine still refuses a row that a start now would run (`_engine_refuses`). OK with the count otherwise; None for an account that does not explore. Reporting
    only: the loader's own rule, read through the same cached supply view as entry_silence
    (goldbot/ops/entry_silence.py)."""
    view = _view(ctx)
    name = f"arm_load:{account_id}"
    if isinstance(view, Exception):
        return Check(name=name, status="ok", reason=f"not judged: arm config unreadable ({type(view).__name__})")
    s = view.get(account_id)
    if s is None:
        return None
    from goldbot.ops.entry_silence import AccountSupply, starts_on
    assert isinstance(s, AccountSupply)
    parts: list[str] = []
    waiting = {a: s.pending_k[a] for a in sorted(s.load_refused) if s.waits_for_k(a, ctx.now)}
    due = [a for a in sorted(s.not_started) if s.waits_for_day(a, ctx.now)]
    refused = {a: why for a, why in s.load_refused.items() if a not in waiting}
    if refused:
        parts.append(f"{len(refused)} of {s.would_run} running row(s) demoted or refused at load, entries "
                     "refused, exits run: " + "; ".join(f"{a}: {why[:160]}" for a, why in sorted(refused.items())))
    if late := _engine_refuses(ctx, account_id, s):
        parts.append(f"the running engine refuses {len(late)} row(s) that a start now would run, restart "
                     f"goldbot-engine@{account_id} in a closed market: "
                     + "; ".join(f"{a}: {why[:160]}" for a, why in late.items()))
    if not s.registry_readable:
        parts.append("the research registry (state/research_registry.jsonl) is missing or unreadable: every learning "
                     "row fails closed at load")
    if (lots := _lot_mismatch(ctx, account_id, s.level_lot)) is not None:
        parts.append(lots)
    status: Status = "warn" if parts else "ok"
    if not parts:
        parts.append(f"{s.would_run} running row(s), none demoted or refused at load"
                     + (f"; {len(due)} {starts_on(s, due)}" if due else "") if not waiting else
                     f"{s.would_run} running row(s), {len(waiting)} waiting for their learning K booking, entries refused "
                     f"until then, a fault after {max(waiting.values())}: {', '.join(waiting)}")
    return Check(name=name, status=status, reason=("; ".join(parts) + ("; RUNBOOK 'Arm demoted at load'" if
                                                                       status == "warn" else ""))[:700])


@register_check("account", block=BLOCK_ACCOUNT, pos=67, when=lambda ctx: ctx.entry_supply is not None)
def check_level_window(ctx: HealthContext, account_id: str) -> Check | None:
    """level_window:<account>: WARN, told on Telegram (NOTIFY_ON_WARN), when the running engine has refused every close
    of a box-level arm for 24 hours of closes (`_refused_windows`): it decides and records nothing for that arm. A check
    of its own (code review 2026-12-24): the owner is told when a check turns WARN, so inside `arm_load` a streak that
    began while another load fault stood was never sent. OK otherwise; None for an account that does not explore.
    Reporting only."""
    view = _view(ctx)
    if not isinstance(view, Exception) and view.get(account_id) is None:
        return None
    name = f"level_window:{account_id}"
    stuck = _refused_windows(ctx, account_id)
    if stuck is None:
        return Check(name=name, status="ok", reason="not judged: the engine could not publish its refused windows")
    if not stuck:
        return Check(name=name, status="ok", reason="no box-level arm with every close refused for 24 h")
    return Check(name=name, status="warn", reason=(
        f"{len(stuck)} level arm(s) with every close refused for 24 h, nothing decided or recorded: "
        + "; ".join(stuck))[:660] + "; RUNBOOK 'Level windows refused'")


# finding TWIN-PARTIAL-RECORDING (quant 2026-12-17): the kill `exploration_arm_twin_not_recording` fires only on a twin
# that records nothing. A healthy twin records 0.89 to 0.98 of its arm's breaks. Fewer than TWIN_MIN_BREAKS of the arm
# (idle books, a box just rebuilt, a thin 4h fortnight) say nothing: about 14 breaks, a normal 4h window, already read
# below the ratio by chance in 4 to 7 % of windows, 50 breaks in under 0.4 %
TWIN_SESSIONS, TWIN_MIN_BREAKS, TWIN_MIN_RATIO = 10, 10, 0.5


@register_check("account", block=BLOCK_ACCOUNT, pos=68, when=lambda ctx: ctx.entry_supply is not None)
def check_twin_recording(ctx: HealthContext, account_id: str) -> Check | None:
    """twin_recording:<account>: WARN when a box-level data arm's control twin recorded less than TWIN_MIN_RATIO of the
    arm's breaks over the last TWIN_SESSIONS session days, all over (`exploration_obs`, counted as the kill counts
    them): the arm-minus-twin contrast is then biased. OK while no arm has TWIN_MIN_BREAKS there; None for an account
    without such an arm, and never run for a reclaimed one. Reporting only, not told on Telegram."""
    from goldbot.engine import data_arm_kills as kills
    from goldbot.ops import entry_silence as es
    from goldbot.research.exploration_data import session_day
    view = _view(ctx)
    s = None if isinstance(view, Exception) else view.get(account_id)       # arm_load says the config is unreadable
    arms = [a for a in s.engine_arms.values() if kills.applies(a)] if isinstance(s, es.AccountSupply) else []
    aux = ctx.state_dir / "aux.db"
    if not arms or not aux.exists():
        return None
    name, today = f"twin_recording:{account_id}", str(session_day(ctx.now))
    first = kills.sessions_before(today, TWIN_SESSIONS)
    try:
        with closing(es._connect(aux)) as con:
            n = {str(a): int(k) for a, k in con.execute(
                "SELECT arm_id, COUNT(*) FROM exploration_obs WHERE account_id = ? AND session_day >= ? AND "
                "session_day < ? GROUP BY arm_id", (account_id, first, today))}
    except sqlite3.Error as exc:
        return Check(name=name, status="ok", reason=f"not judged: aux.db unreadable now ({type(exc).__name__})")
    pairs = [(a.arm_id, kills.twin_of(a)) for a in arms if n.get(a.arm_id, 0) >= TWIN_MIN_BREAKS]
    thin = [f"{t} {n.get(t, 0)} of {a}'s {n[a]}" for a, t in pairs if n.get(t, 0) < TWIN_MIN_RATIO * n[a]]
    span = f"over the {TWIN_SESSIONS} session days from {first}"
    if thin:
        return Check(name=name, status="warn", reason=(
            f"control twin(s) recording only part of their breaks {span}: {'; '.join(thin)} (expected 0.89 to 0.98): "
            "do not read the arm-minus-twin contrast before the cause is found")[:700])
    if not pairs:
        return Check(name=name, status="ok",
                     reason=f"not judged: no arm of {len(arms)} has {TWIN_MIN_BREAKS} breaks {span}")
    return Check(name=name, status="ok", reason=f"{len(pairs)} of {len(arms)} arm(s) with {TWIN_MIN_BREAKS} breaks or "
                                                f"more {span}, each twin at {TWIN_MIN_RATIO:g} of its arm or above")
