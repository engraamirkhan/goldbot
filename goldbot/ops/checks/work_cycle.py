"""Dead-man check of the unattended work cycle (finding CYCLE-SIGNIN-EXPIRY, 2026-12-26). The cycle runs on another
machine, so when it stops (its sign-in ended, the machine slept, a usage limit) nothing on the brain said so.

After every run that ended with exit code 0, `scripts/cycle_heartbeat.sh` writes state/cycle_last.json on the brain:
  ended_at      when the run ended (UTC)
  signin_ends   the earliest day the sign-in stops working, as the run's own log warned, or null without a warning

  work_cycle  absent off the brain, and until a first record arrives: the launcher that calls the script is not in this
              repo, so before it does there is nothing to judge. A record lost later reads as absent too
              warn  an unreadable record ("can't check" is never a pass); no good run for WARN_H; the sign-in ends
                    within SIGNIN_WARN_DAYS
              fail  no good run for FAIL_H
              ok    otherwise

Owner is told on warn (health.NOTIFY_ON_WARN): only the owner can sign in again. No order path: engines and exits run
on without any cycle.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from goldbot.ops.checks._base import Check, _age, _read_json
from goldbot.ops.checks.learning import on_brain
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "work_cycle"
FILE = "cycle_last.json"
WARN_H = 24.0                 # planned every 4 h; the longest gap with a working sign-in was 14 h (2026-12-25)
FAIL_H = 48.0
SIGNIN_WARN_DAYS = 7
FUTURE_SLACK_S = 300.0        # clock skew between the two machines
HOW = "run `claude auth login` on the machine that runs the cycle (RUNBOOK 'The unattended work cycle')"


def reported(ctx: HealthContext) -> bool:
    """On the brain, once a cycle has reported (module docstring)."""
    return on_brain(ctx) and (ctx.state_dir / FILE).exists()


@register_check("global", block=BLOCK_TAIL, pos=188, when=reported)
def check_work_cycle(ctx: HealthContext) -> Check:
    """See the module docstring."""
    f = ctx.state_dir / FILE
    try:
        rec = _read_json(f)
        ended = pd.Timestamp(rec["ended_at"]).tz_convert("UTC")
        ends = pd.Timestamp(rec["signin_ends"]).tz_localize("UTC") if rec.get("signin_ends") else None
        age_s = float((ctx.now - ended).total_seconds())
        if pd.isna(ended) or age_s < -FUTURE_SLACK_S:
            raise ValueError("ended_at is missing or in the future")
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        return Check(name=NAME, status="warn", reason=f"{FILE} unreadable: {type(exc).__name__}: {exc}"[:300])
    msg = f"last good work cycle ended {_age(max(age_s, 0.0))} ago"
    if ends is not None and ctx.now >= ends:
        msg += f"; its sign-in was due to end from {ends:%Y-%m-%d}: {HOW}"
    if age_s > FAIL_H * 3600:
        return Check(name=NAME, status="fail", reason=f"{msg} (> {FAIL_H:.0f} h)")
    if age_s > WARN_H * 3600:
        return Check(name=NAME, status="warn", reason=f"{msg} (> {WARN_H:.0f} h)")
    if ends is not None and ctx.now >= ends - pd.Timedelta(days=SIGNIN_WARN_DAYS):
        if ctx.now < ends:
            msg += f"; its sign-in ends from {ends:%Y-%m-%d}, no cycle runs after that: {HOW}"
        return Check(name=NAME, status="warn", reason=msg)
    return Check(name=NAME, status="ok", reason=msg)
