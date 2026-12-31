"""`tunnel:<account>`: the brain's SSH tunnel to an account's MT5 box is down or restart-looping (the one to a box
reclaimed on 2026-12-21 restarted about 106,000 times in ten days without a health line).

A tunnel counts as up once its ssh has run for UP_S: ssh to a dead host reads active, running and Result=success for a few
seconds of every try.
  ok      up, or at its first try; down or stopped while the account is recorded as reclaimed (goldbot/ops/reclaim.py), as
          expected
  warn    the same, but the installed unit is the one that retries every 5 s for ever (RUNBOOK 0.3g); can't check
  fail    down, looping or stopped though enabled, without such a record; or for a real-money account, enabled in
          accounts.yaml or not, whatever the record says
  absent  a unit neither enabled nor running, without such a record
Reads `systemctl show`; restarts nothing."""
from __future__ import annotations

import sqlite3
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.base import FrozenRecord
from goldbot.ops.checks._base import Check, _age
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "tunnel"
UNIT = "goldbot-bridge-tunnel"
UNTEMPLATED = "icm-demo"         # goldbot-bridge-tunnel.service without an instance is this account's (RUNBOOK 0.3b)
UNIT_FILE = Path("/etc/systemd/system") / f"{UNIT}.service"
UP_S = 60.0                      # as the unit's own back-off: a connection that lived this long was a good one
HOW = "RUNBOOK 0.3g"
_PROPS = "Id,ActiveState,UnitFileState,NRestarts,RuntimeDirectory,ActiveEnterTimestampMonotonic"


class TunnelUnit(FrozenRecord):
    account: str
    state: str                   # systemd's ActiveState
    enabled: bool
    restarts: int
    up_s: float                  # seconds since it became active; 0 while it is not
    backs_off: bool              # the unit that slows its retries (it alone has a RuntimeDirectory)


def has_tunnels() -> bool:
    return UNIT_FILE.exists()


def parse(text: str, mono_s: float) -> list[TunnelUnit]:
    """The units of a `systemctl show` answer (blocks of KEY=value, a blank line between them)."""
    out = []
    for block in filter(None, text.strip().split("\n\n")):
        p = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = p["Id"].removesuffix(".service")
        active = p["ActiveState"] == "active"
        since = int(p["ActiveEnterTimestampMonotonic"]) / 1e6
        out.append(TunnelUnit(account=name.partition("@")[2] or UNTEMPLATED, state=p["ActiveState"],
                              enabled=p["UnitFileState"].startswith("enabled"), restarts=int(p["NRestarts"]),
                              up_s=max(mono_s - since, 0.0) if active else 0.0, backs_off=bool(p.get("RuntimeDirectory"))))
    return out


def read_tunnels() -> list[TunnelUnit]:
    """Every tunnel unit of this host systemd has loaded; `--all`, or a pattern leaves the stopped ones out. Raises OSError, SubprocessError, KeyError or ValueError."""
    p = subprocess.run(["systemctl", "show", f"{UNIT}*.service", "--all", "-p", _PROPS], capture_output=True, text=True,
                       timeout=10, check=True)
    return parse(p.stdout, time.monotonic())


def _line(u: TunnelUnit, reclaimed: bool, live: bool) -> Check | None:
    name, stopped = f"{NAME}:{u.account}", u.state not in ("active", "activating")
    expected = reclaimed and not live
    if stopped and expected:
        return Check(name=name, status="ok", reason=f"{u.state}: expected, {u.account} is recorded as reclaimed")
    if stopped and not u.enabled:
        return None
    if u.state == "active" and u.up_s >= UP_S:
        return Check(name=name, status="ok", reason=f"up for {_age(u.up_s)}")
    if not stopped and not u.restarts:
        return Check(name=name, status="ok", reason=f"first try, not proven until it holds for {UP_S:.0f} s")
    what = (f"no connection holds to the MT5 box ({u.state}, {u.restarts} restarts)" if not stopped
            else f"the unit is {u.state} though enabled")
    if expected:
        if u.backs_off:
            return Check(name=name, status="ok", reason=f"{what}: expected, {u.account} is recorded as reclaimed; it "
                                                        "tries again every 2 min")
        return Check(name=name, status="warn", reason=f"{what}: expected, {u.account} is recorded as reclaimed, but the "
                                                      f"installed unit tries every 5 s for ever: install the current one ({HOW})")
    return Check(name=name, status="fail", reason=f"{what}: the brain cannot reach {u.account}'s bridge; {HOW}")


@register_check("global", block=BLOCK_TAIL, pos=191, when=lambda ctx: ctx.tunnel_reader is not None)
def check_tunnel(ctx: HealthContext) -> list[Check] | None:
    """See the module docstring."""
    from goldbot.ops import reclaim
    if ctx.tunnel_reader is None:
        return None
    try:
        units = ctx.tunnel_reader()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return [Check(name=NAME, status="warn", reason=f"can't check: systemctl show failed ({type(exc).__name__}); {HOW}")]
    try:
        gone = set(reclaim.marked(ctx.state_dir))
    except (sqlite3.Error, OSError, ValueError):       # an unreadable record is no record, as checks/reclaim.py
        gone = set()
    live = ctx.live_accounts | {a.account_id for a in ctx.accounts if a.live}
    blind = ctx.accounts_error is not None             # which accounts are real money is unknown: no excuse for any
    return [c for u in units if (c := _line(u, u.account in gone, blind or u.account in live)) is not None] or None
