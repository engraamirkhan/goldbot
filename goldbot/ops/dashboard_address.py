"""The dashboard's public address (goldbot-dashboard-tunnel.service): read from cloudflared, told to the owner once.

Every start of a quick tunnel gets a new random address. cloudflared answers on a local port with the address it holds
now; the Telegram service asks every minute (goldbot/telegram/bot.py `_address_pass`) and sends the owner an address he
has not been told. The address is never logged, and only its SHA-256 is stored (table `dashboard_told` in
state/health_outages.db)."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import requests

from goldbot.ops import health_store

METRICS = "http://127.0.0.1:20251"            # the unit's --metrics; its own port, so another tunnel can run beside it
TIMEOUT_S = 2.0
NAME = re.compile(r"[a-z0-9-]{1,63}\.trycloudflare\.com")
TABLE = "dashboard_told"
_DDL = f"CREATE TABLE IF NOT EXISTS {TABLE} (id INTEGER PRIMARY KEY, sha TEXT NOT NULL, told_utc TEXT NOT NULL)"


def read_address(metrics: str = METRICS) -> str | None:
    """The address of a tunnel that is connected now, else None (not running, no connection, no readable answer)."""
    try:
        with requests.Session() as s:
            s.trust_env = False                                        # a local port, never through a proxy
            if s.get(f"{metrics}/ready", timeout=TIMEOUT_S).status_code != 200:
                return None
            body = s.get(f"{metrics}/quicktunnel", timeout=TIMEOUT_S).json()
    except (requests.RequestException, ValueError):
        return None
    name = body.get("hostname") if isinstance(body, dict) else None
    return f"https://{name}" if isinstance(name, str) and NAME.fullmatch(name) else None


def _sha(address: str) -> str:
    return hashlib.sha256(address.encode()).hexdigest()


def told(state_dir: str | Path, address: str) -> bool:
    """Is this the address the owner was told last? Raises sqlite3.Error."""
    got = health_store.rows(state_dir, TABLE, f"SELECT sha FROM {TABLE} ORDER BY id DESC LIMIT 1")
    return bool(got) and got[0][0] == _sha(address)


def record_told(state_dir: str | Path, address: str) -> None:
    """Call after the message went out. Raises sqlite3.Error, OSError."""
    with health_store.writing(state_dir, _DDL) as con:
        con.execute(f"INSERT INTO {TABLE} (sha, told_utc) VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))", (_sha(address),))


def message(address: str) -> str:
    return (f"The dashboard has a new address:\n{address}\n\nOpen it and sign in as before. The old address stops working. "
            "Keep this one to yourself.")
