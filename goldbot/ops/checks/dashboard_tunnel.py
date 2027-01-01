"""`dashboard_tunnel`: can the owner open the dashboard from outside?

  ok      the tunnel is connected and its address was sent to the owner
  warn    connected, but the owner was not sent this address (normal for a minute after a start); can't check
  fail    enabled, but not running or not connected: no address works. Trading, exits and Telegram do not use it
  absent  goldbot-dashboard-tunnel.service is not enabled on this host
The address itself is never in the reason. It judges the tunnel, not the API behind it (`heartbeat:api`), nor the
provider's side of the address."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check
from goldbot.ops.dashboard_address import told

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "dashboard_tunnel"
UNIT = "goldbot-dashboard-tunnel.service"
HOW = "RUNBOOK 2.7"


def enabled_here(systemd: Path = Path("/etc/systemd/system")) -> bool:
    return (systemd / "multi-user.target.wants" / UNIT).is_symlink()


@register_check("global", block=BLOCK_TAIL, pos=193, when=lambda ctx: ctx.address_reader is not None)
def check_dashboard_tunnel(ctx: HealthContext) -> Check | None:
    """See the module docstring."""
    if ctx.address_reader is None:
        return None
    address = ctx.address_reader()
    if address is None:
        return Check(name=NAME, status="fail", reason=f"the tunnel is not connected: the dashboard cannot be opened from "
                                                      f"outside. Trading, exits and Telegram go on; {HOW}")
    try:
        known = told(ctx.state_dir, address)
    except (sqlite3.Error, OSError) as exc:
        return Check(name=NAME, status="warn", reason=f"connected, but can't check whether the owner has the address "
                                                      f"({type(exc).__name__}); {HOW}")
    if not known:
        return Check(name=NAME, status="warn", reason=f"connected at an address the owner has not been sent yet (the Telegram "
                                                      f"service sends it within about a minute); {HOW}")
    return Check(name=NAME, status="ok", reason="connected; the owner has the address")
