"""`deploy_slot:<host>`: a version planned for a host by a time that the host does not run (finding
DEPLOY-SLOT-MISSED; the record and the restart holds: goldbot/ops/deploy_slot.py).

Each open plan is judged once, at its deadline (its time + GRACE_MIN, restart holds not counted):
  ok      the deadline is ahead; or the host runs the version or a newer one: the plan ends as met, shown for a day more
          (a rollback after that is `deploy`'s to report)
  warn    it runs something else, or "can't check" (its commit cannot be read), until it runs, is planned again or is
          cancelled. Told on Telegram (health.NOTIFY_ON_WARN) and on the status issue (telegram/bot.py)
  absent  nothing planned; a reclaimed MT5 box (P9-RECLAIM-EXPECTED), whose plan ends with it, so a rebuilt box never
          raises an old slot

What runs: this checkout's HEAD for the brain, the HEAD in the box's drift report for an MT5 box.

An approval on Telegram that is not applied is the older `deploy_approval` check's (goldbot/ops/checks/services.py); its
alert is posted on the status issue the same way.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.config import ROOT
from goldbot.ops import deploy_slot as D
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.checkout_drift import CantCheck, _git, box_report, drift_installed
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

log = logging.getLogger("goldbot.health")
NAME = D.NAME
HOW = "RUNBOOK 'Planned deploy missed'"
MET_SHOWN = pd.Timedelta(days=1)
_WORD = re.compile(r"^[a-z_]{1,24}$")


def contains(head: str, sha: str) -> bool:
    """`head` is `sha` or a later commit of it, by this checkout's git; a commit it does not have is not contained."""
    if head == sha:
        return True
    try:
        _git(ROOT, "merge-base", "--is-ancestor", sha, head)
    except CantCheck:
        return False
    return True


def _head(ctx: HealthContext, host: str) -> str | None:
    if host == D.BRAIN:
        return ctx.commit
    raw = box_report(f"goldbot-drift-{host}") if drift_installed(ctx) else None
    try:
        head = json.loads(raw or b"")["head"]
    except (ValueError, KeyError, TypeError):
        return None
    return head if isinstance(head, str) and D.SHA.match(head) else None


def _attempt(ctx: HealthContext, p: D.Plan) -> str:
    """What the brain's goldbot-deploy last recorded for this version since it was planned."""
    if p.host != D.BRAIN:
        return "read the box's own deploy record"
    last = None
    try:
        lines = (ctx.state_dir / "deploys.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        lines = []
    for line in lines:
        try:
            r = json.loads(line)
            if r["to"] == p.sha and pd.Timestamp(r["ts"]) >= p.planned and _WORD.match(r["result"]):
                last = r["result"]
        except (ValueError, KeyError, TypeError):
            continue
    return f"last attempt: {last}" if last else "no attempt recorded"


def _judge(ctx: HealthContext, p: D.Plan, engines: bool) -> Check:
    name, what = f"{NAME}:{p.host}", f"{p.sha[:8]} planned for {p.at:%Y-%m-%d %H:%M} UTC"
    due = D.deadline(p.at, p.host, engines=engines)
    if ctx.now < due:
        return Check(name=name, status="ok", reason=f"{what}; judged at {due:%Y-%m-%d %H:%M} UTC")
    head = _head(ctx, p.host)
    if head is None:
        return Check(name=name, status="warn", reason=f"can't check whether {what} ran on {p.host}: its commit cannot be "
                                                      f"read; {HOW}")
    if contains(head, p.sha):
        _close(ctx, p, "met")
        return Check(name=name, status="ok", reason=f"{what}: {p.host} runs {head[:8]}")
    return Check(name=name, status="warn", reason=f"{what} did not run on {p.host}: it runs {head[:8]} ({_attempt(ctx, p)}"
                                                  f"); {HOW}")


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
    accounts = reclaimed_accounts(ctx)
    engines = any(a.account_id not in accounts for a in ctx.accounts)   # goldbot-deploy holds only for an enabled engine
    try:
        plans = D.open_plans(ctx.state_dir)
        met = D.met_since(ctx.state_dir, ctx.now - MET_SHOWN)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return [Check(name=NAME, status="warn", reason=f"can't check: the plan record is unreadable "
                                                       f"({type(exc).__name__}); {HOW}")]
    gone = accounts | reclaimed_boxes(ctx) if plans else accounts
    for p in plans:
        if p.host in gone:
            _close(ctx, p, "reclaimed")
        else:
            out.append(_judge(ctx, p, engines))
    shown = {c.name for c in out}
    out += [Check(name=f"{NAME}:{p.host}", status="ok", reason=f"{p.sha[:8]} planned for {p.at:%Y-%m-%d %H:%M} UTC ran")
            for p in {p.host: p for p in met}.values() if f"{NAME}:{p.host}" not in shown]
    return out or None
