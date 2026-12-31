"""`deploy_slot:<host>` (`:approved:<host>`, `:drill:<host>`): a version planned for a host by a time that the host does not run (finding
DEPLOY-SLOT-MISSED; the record and the restart holds: goldbot/ops/deploy_slot.py).

Each open plan is judged once, at its deadline (its time + GRACE_MIN, restart holds not counted):
  ok      the deadline is ahead; or the host's checkout and its last finished deploy both have the version or a newer
          one: the plan ends as met, shown for a day more (a rollback after that is `deploy`'s to report)
  warn    it runs something else, or "can't check" (its commit cannot be read), until it runs, is planned again or is
          cancelled. Told on Telegram (health.NOTIFY_ON_WARN) and on the status issue (telegram/bot.py)
  as before   a deploy is in progress, or so fresh that it may still roll itself back
  absent  nothing planned; a reclaimed MT5 box (P9-RECLAIM-EXPECTED), whose plan ends with it, so a rebuilt box never
          raises an old slot

What runs: this checkout and state/deploys.jsonl for the brain, the box's drift report for an MT5 box.

An approval on Telegram records its own plan. While its file waits, the older `deploy_approval` check
(goldbot/ops/checks/services.py) follows it and the plan stays quiet: that check WARNs while the deploy script keeps it on
purpose (a restart hold, CI unreadable, an entry to decide) and FAILs, posted on the status issue the same way, when nothing
applies it or it was kept for 4 h. The plan tells what that check cannot see once the file is gone: refused, rolled back, lost. A rollback by hand after
the approval ends it. A drill says so in its reason and ends by itself.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.base import FrozenRecord, load_record_json
from goldbot.config import ROOT
from goldbot.ops import deploy_slot as D
from goldbot.ops import deploy_window
from goldbot.ops.bridge_compat import repo_commit
from goldbot.ops.checks._base import WATCH_FILE, Check, Status, WatchState
from goldbot.ops.checks.checkout_drift import IN_PROGRESS_S, CantCheck, _git, box_report, running_sha
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check
from goldbot.ops.checks.services import check_deploy_approval

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

log = logging.getLogger("goldbot.health")
NAME = D.NAME
HOW = "RUNBOOK 'Planned deploy missed'"
MET_SHOWN = pd.Timedelta(days=1)
SETTLE_S = 180.0                 # goldbot-deploy's restart watcher (WATCH_S 90) rolls back until then
_WORD = re.compile(r"^[a-z_]{1,24}$")


def contains(head: str, sha: str) -> bool | None:
    """`head` is `sha` or a later commit of it, by this checkout's git; None when git cannot say (a commit this checkout
    never fetched, a timeout)."""
    if head == sha:
        return True
    try:
        return _git(ROOT, "merge-base", sha, head).strip() == sha
    except CantCheck:
        return None


class Host(FrozenRecord):
    """What a host runs: `head` its checkout, `recorded` what its goldbot-deploy last recorded as running (None: no
    finished deploy says), `busy` a deploy is in progress or may still roll itself back."""

    head: str
    recorded: str | None = None
    busy: bool = False


def _brain(ctx: HealthContext) -> Host | None:
    """goldbot-deploy opens its window before the switch and moves HEAD well before it records the outcome, so inside
    the window a deploy is in progress until the record is newer than the window's start; after a good record its
    watcher may still roll back for SETTLE_S."""
    if ctx.commit is None:
        return None
    recorded, why = running_sha(ctx.state_dir)
    w = deploy_window._read(ctx.state_dir / deploy_window.FILES[0])
    t = ctx.now.timestamp()
    busy = False
    if w is not None and w.start <= t <= w.until:
        try:
            at = (ctx.state_dir / "deploys.jsonl").stat().st_mtime
        except OSError:
            at = 0.0
        busy = at < w.start or (why.startswith("deployed") and t - at < SETTLE_S)
    return Host(head=ctx.commit, recorded=recorded, busy=busy)


def box(name: str) -> Host | None:
    """An MT5 box from its drift report; None when there is none to read."""
    raw = box_report(f"goldbot-drift-{name}")
    try:
        r = json.loads(raw or b"")
        head, expected, age = r["head"], r.get("expected"), r.get("head_age_s")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(head, str) or not D.SHA.match(head):
        return None
    return Host(head=head, recorded=expected if isinstance(expected, str) and D.SHA.match(expected) else None,
                busy=isinstance(age, int) and 0 <= age < IN_PROGRESS_S)


def _before(ctx: HealthContext, name: str) -> Status:
    """The line's status in the last stored report; ok when it had none."""
    try:
        text = (ctx.state_dir / WATCH_FILE).read_text(encoding="utf-8")
        return load_record_json(WatchState, text, source=WATCH_FILE).statuses.get(name, "ok")
    except (OSError, ValueError):
        return "ok"


def running(host: str) -> str | None:
    """The commit `host` is on now, for the plan command; None when it cannot be read."""
    if host == D.BRAIN:
        return repo_commit()
    h = box(host)
    return h.head if h is not None else None


def _records(ctx: HealthContext) -> list[str]:
    try:
        return (ctx.state_dir / "deploys.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []


def _attempt(ctx: HealthContext, p: D.Plan) -> str:
    """What the brain's goldbot-deploy last recorded for this version since it was planned."""
    if p.host != D.BRAIN:
        return "read the box's own deploy record"
    last = None
    for line in _records(ctx):
        try:
            r = json.loads(line)
            if r["to"] == p.sha and pd.Timestamp(r["ts"]) >= p.planned and _WORD.match(r["result"]):
                last = r["result"]
        except (ValueError, KeyError, TypeError):
            continue
    return f"last attempt: {last}" if last else "no attempt recorded"


def _rolled_back_by_hand(ctx: HealthContext, p: D.Plan) -> bool:
    """The operator went back to an older version after the approval: its answer, not a deploy that did not run."""
    for line in _records(ctx):
        try:
            r = json.loads(line)
            if r["result"] == "rolled_back_manual" and pd.Timestamp(r["ts"]) >= p.planned:
                return True
        except (ValueError, KeyError, TypeError):
            continue
    return False


def _what(p: D.Plan) -> str:
    drill = "DRILL, a test of this alert and not a fault: " if p.kind == "drill" else ""
    return f"{drill}{p.sha[:8]} {'approved' if p.kind == 'approved' else 'planned for'} {p.at:%Y-%m-%d %H:%M} UTC"


def _judge(ctx: HealthContext, p: D.Plan, engines: bool) -> Check:
    name, what = f"{NAME}:{p.line}", _what(p)
    due = D.deadline(p.at, p.host, engines=engines)
    if ctx.now < due:
        return Check(name=name, status="ok", reason=f"{what}; judged at {due:%Y-%m-%d %H:%M} UTC")
    if p.kind == "approved" and check_deploy_approval(ctx) is not None:
        return Check(name=name, status="ok", reason=f"{what}: not applied yet, followed by deploy_approval")
    h = _brain(ctx) if p.host == D.BRAIN else box(p.host)
    if h is None:
        return Check(name=name, status="warn", reason=f"can't check whether {what} ran on {p.host}: its commit cannot be "
                                                      f"read; {HOW}")
    if h.busy:
        return Check(name=name, status=_before(ctx, name), reason=f"{what}: a deploy on {p.host} is in progress or just "
                                                                  "ended, judged once it is settled")
    there = contains(h.head, p.sha)
    if there is None:
        return Check(name=name, status="warn", reason=f"can't check whether {what} ran on {p.host}: git here does not know "
                                                      f"a commit, or failed; it runs {h.head[:8]} ({_attempt(ctx, p)}); {HOW}")
    if there and h.recorded is not None and contains(h.recorded, p.sha):
        _close(ctx, p, "met")
        return Check(name=name, status="ok", reason=f"{what}: {p.host} runs {h.head[:8]}")
    how = f"its checkout is on {h.head[:8]} but no finished deploy of it is recorded" if there else f"it runs {h.head[:8]}"
    return Check(name=name, status="warn", reason=f"{what} did not run on {p.host}: {how} ({_attempt(ctx, p)}); {HOW}")


def _close(ctx: HealthContext, p: D.Plan, how: D.Closed) -> None:
    try:
        D.close(ctx.state_dir, p.id, how, now=ctx.now)
    except (sqlite3.Error, OSError) as exc:             # judged again on the next pass
        log.warning("deploy slot %s: %s not recorded (%s)", p.host, how, type(exc).__name__)


@register_check("global", block=BLOCK_TAIL, pos=190)
def check_deploy_slot(ctx: HealthContext) -> list[Check] | None:
    """See the module docstring."""
    from goldbot.ops.checks.reclaim import reclaimed_accounts, reclaimed_boxes
    out: list[Check] = []
    lost = reclaimed_accounts(ctx)
    engines = any(a.account_id not in lost for a in ctx.accounts)      # goldbot-deploy holds only for an enabled engine
    try:
        plans = D.open_plans(ctx.state_dir)
        met = D.met_since(ctx.state_dir, ctx.now - MET_SHOWN)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return [Check(name=NAME, status="warn", reason=f"can't check: the plan record is unreadable "
                                                       f"({type(exc).__name__}); {HOW}")]
    gone = reclaimed_boxes(ctx)
    for p in plans:
        if p.host in gone:
            _close(ctx, p, "reclaimed")
        elif p.kind == "approved" and _rolled_back_by_hand(ctx, p):
            _close(ctx, p, "cancelled")
        elif p.kind == "drill" and ctx.now >= D.deadline(p.at, p.host, engines=engines) + D.DRILL_FOR:
            _close(ctx, p, "drilled")
        else:
            out.append(_judge(ctx, p, engines))
    shown = {c.name for c in out}
    out += [Check(name=f"{NAME}:{p.line}", status="ok", reason=f"{_what(p)} ran")
            for p in {p.line: p for p in met}.values() if f"{NAME}:{p.line}" not in shown]
    return out or None
