"""MT5 terminal restart and LiveUpdate loops on the MT5 boxes (incident 2026-12-06,
docs/incidents/2026-12-06-mt5-liveupdate-loop.md): a broker build push left both ICM terminals restarting 42 times on
the old build; the brain said only `bridge:<account>` "unreachable" for 404 min, which points at the bridge, not at
the terminal or the update.

  mt5_terminal:<account>  one line per terminal unit on each MT5 box, from the `terms` key of the box's drift report
                          (goldbot/ops/linux/goldbot-drift-report.sh, run as mt5 by the brain's forced-command key;
                          the same ssh as `checkout_drift:mt5:<box>`, so no second connection and no new key)
      FAIL  a LiveUpdate loop: a LiveUpdate is pending after the terminal's last start and LU_LOOP_STARTS or more
            were started since the build last changed (the update keeps being started and never lands; one retry by
            the unit's hook is not a loop)
      FAIL  a restart loop: RESTART_FAIL or more automatic restarts in the last WINDOW_S, and the unit is restarting
            now or has been up under RECENT_S. The count is windowed here, not the lifetime NRestarts (code review
            MEDIUM-2: ten healed restarts must not make the next one a FAIL): each report's NRestarts is kept in
            state/health_outages.db (table terminal_restarts) and the rises inside the window are summed (a manual
            start, which resets NRestarts, counts from 0). Nothing is judged on the first report of an account
      warn  one LiveUpdate pending (the unit's stop installs it: mt5-liveupdate.sh); RESTART_WARN or more restarts
            in the window with a recent one; the unit stopped (not restarting)
      ok    otherwise, with the uptime and the restart count
  absent  without the drift key (DRIFT_SSH_CONFIG), for a box whose report failed (its drift line says why) and for a
          box whose report has no `terms` (installed before this change: RUNBOOK 0.5 attended upgrade)

Why this route (SRE, 2026-12-06): the bridge is the brain's only other window on a box, and in this failure it is down
with its terminal, so a field on its /health would be missing exactly when needed. The box's root watchdog has no
channel to the brain. The drift report already runs on the box as mt5 (who can read the terminal's log and
`systemctl show`) and reaches the brain every REFRESH_S. The cost: the cause is named within REFRESH_S (10 min) plus
the alert confirmation, while `bridge:<account>` still pages the outage itself at 5 min (the 6-minute objective).
Read-only; no order path. Recovery: RUNBOOK 'MT5 LiveUpdate loop'.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.db.connection import create_private
from goldbot.ops.checks import checkout_drift as D
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "mt5_terminal"
LU_LOOP_STARTS = 3
# the unit's restart backoff grows to 10 min (systemd 254+), so a loop at steady state is about 6 restarts an hour
WINDOW_S = 3600
RESTART_WARN = 3
RESTART_FAIL = 5
RECENT_S = 600
WINDOW_FILE = "health_outages.db"       # beside bridge:<account>'s outage record (0600, create_private)
MAX_TERMS = 4
_ACCOUNT = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_RUNBOOK = "RUNBOOK 'MT5 LiveUpdate loop'"
_NO_ENTRIES = "No entries; stops stay at the broker."


def _terms(raw: bytes | str) -> list[tuple[str, int, int, int, int, int]] | None:
    """The validated `terms` of one report; None when the report has none or any entry is malformed."""
    try:
        line = (raw.decode("ascii") if isinstance(raw, bytes) else raw).strip()
        r = json.loads(line)
    except (UnicodeDecodeError, ValueError):
        return None
    terms = r.get("terms") if isinstance(r, dict) and r.get("v") == 1 else None
    if not isinstance(terms, list) or len(terms) > MAX_TERMS:
        return None
    out: list[tuple[str, int, int, int, int, int]] = []
    for t in terms:
        if not (isinstance(t, list) and len(t) == 6 and isinstance(t[0], str) and _ACCOUNT.match(t[0])
                and all(type(v) is int for v in t[1:]) and t[1] in (0, 1, 2) and t[5] in (0, 1)):
            return None
        out.append((t[0], t[1], t[2], t[3], t[4], t[5]))
    return out


def windowed_restarts(state_dir: Path, account: str, now_s: float, nrestarts: int) -> int | None:
    """Automatic restarts of the account's terminal in the last WINDOW_S, after recording this NRestarts at `now_s`:
    the sum of the rises over the records in the window and the last one before it (a fall is a manual start: the new
    value counts in full). None on the first record of the account, for an unknown NRestarts (-1) and when the
    record cannot be read or written (never a FAIL from a broken record; `bridge:` still pages an outage)."""
    if nrestarts < 0:
        return None
    try:
        path = Path(state_dir) / WINDOW_FILE
        create_private(path)
        con = sqlite3.connect(path, timeout=5.0)
    except (sqlite3.Error, OSError):
        return None
    try:
        with con:
            con.execute("CREATE TABLE IF NOT EXISTS terminal_restarts (account TEXT NOT NULL, ts REAL NOT NULL, "
                        "n INTEGER NOT NULL)")
            start = now_s - WINDOW_S
            base = con.execute("SELECT n FROM terminal_restarts WHERE account = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                               (account, start)).fetchall()
            rows = con.execute("SELECT n FROM terminal_restarts WHERE account = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                               (account, start, now_s)).fetchall()
            con.execute("INSERT INTO terminal_restarts (account, ts, n) VALUES (?, ?, ?)", (account, now_s, nrestarts))
            con.execute("DELETE FROM terminal_restarts WHERE ts < ?", (now_s - 3 * WINDOW_S,))
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return None
    finally:
        con.close()
    seq = [int(r[0]) for r in base + rows] + [nrestarts]
    if len(seq) == 1:
        return None
    return sum(b - a if b >= a else b for a, b in zip(seq, seq[1:]))


def judge(account: str, state: int, up_s: int, restarts: int, lu_starts: int, lu_pending: int, *,
          recent: int | None = None) -> Check:
    """One terminal unit's line (module docstring). `recent`: automatic restarts in the last WINDOW_S
    (`windowed_restarts`); None: not known yet, so no restart-loop verdict."""
    name = f"{NAME}:{account}"
    unit = f"goldbot-mt5-terminal@{account}"
    if lu_pending and lu_starts >= LU_LOOP_STARTS:
        return Check(name=name, status="fail", reason=(
            f"MT5 LiveUpdate loop: the terminal keeps starting a broker update that never lands ({lu_starts} "
            f"LiveUpdate starts on this build, {max(restarts, 0)} automatic restarts), so its bridge is down. "
            f"{_NO_ENTRIES} On the box: `sudo systemctl stop goldbot-bridge-watchdog@{account}.timer {unit}`, "
            f"`sudo -u mt5 -H env DISPLAY=:99 /usr/local/libexec/goldbot/mt5-liveupdate.sh apply <install dir>`, "
            f"then start the terminal, bridge and timer; {_RUNBOOK}"))
    now_down = state == 2 or (state == 1 and 0 <= up_s < RECENT_S)
    window = f"{WINDOW_S // 60} min"
    if recent is not None and recent >= RESTART_FAIL and now_down:
        return Check(name=name, status="fail", reason=(
            f"MT5 terminal restart loop: {recent} automatic restarts in the last {window} of {unit}, "
            f"{'restarting now' if state == 2 else f'up {up_s} s'}. {_NO_ENTRIES} On the box: `sudo journalctl -u "
            f"{unit} -n 50` and the terminal log; a line with source LiveUpdate and message 'start ...' after each "
            f"build start is a LiveUpdate loop ({_RUNBOOK}); otherwise RUNBOOK 'Terminal down'"))
    if lu_pending:
        return Check(name=name, status="warn", reason=(
            "MT5 terminal installing a broker update (one LiveUpdate pending after its last start): the unit's stop "
            f"runs the updater and the next start loads the new build; FAIL if it repeats ({_RUNBOOK})"))
    if recent is not None and recent >= RESTART_WARN and now_down:
        return Check(name=name, status="warn", reason=(
            f"MT5 terminal restarted automatically {recent} times in the last {window} ({unit}), the latest "
            f"{'now' if state == 2 else f'{up_s} s ago'}; FAIL at {RESTART_FAIL}"))
    if state == 0:
        return Check(name=name, status="warn", reason=f"{unit} is stopped and not restarting (stopped by hand?); "
                     f"see bridge:{account}")
    seen = "LiveUpdate state not read (box scripts older than this release: RUNBOOK 0.5)" if lu_starts < 0 \
        else "no LiveUpdate pending"
    up = f"up {up_s // 60} min" if up_s >= 0 else "starting"
    return Check(name=name, status="ok", reason=f"MT5 terminal {up}, {max(restarts, 0)} automatic restart(s) since "
                 f"its last manual start; {seen}")


def judge_report(raw: bytes | str, state_dir: Path | None = None, now_s: float | None = None) -> list[Check]:
    """Every terminal line of one box's report; [] when it carries no (valid) `terms`. With a state dir and a time,
    each NRestarts is recorded and judged over the window."""
    out: list[Check] = []
    for t in _terms(raw) or []:
        recent = None if state_dir is None or now_s is None else windowed_restarts(state_dir, t[0], now_s, t[3])
        out.append(judge(*t, recent=recent))
    return out


@register_check("global", block=BLOCK_TAIL, pos=54, when=D.drift_installed)
def check_mt5_terminal(ctx: HealthContext) -> list[Check] | None:
    """Each MT5 box's terminal units, from the box report the drift check already fetched (module docstring)."""
    if not D.drift_installed(ctx):
        return None
    out: list[Check] = []
    seen: set[str] = set()
    now_s = ctx.now.timestamp() if ctx.now is not None else None
    from goldbot.ops.checks.reclaim import reclaimed_boxes
    gone = reclaimed_boxes(ctx)          # P9-RECLAIM-EXPECTED: a reclaimed box has no report
    for alias in D.drift_aliases(D.DRIFT_SSH_CONFIG):
        if (m := D.DRIFT_ALIAS.match(alias)) is not None and m.group(1) in gone:
            continue
        raw = D.box_report(alias)
        if raw is None:
            continue
        for c in judge_report(raw, Path(ctx.state_dir), now_s):
            if c.name not in seen:            # one line per account, even if two boxes claim it
                seen.add(c.name)
                out.append(c)
    return out or None
