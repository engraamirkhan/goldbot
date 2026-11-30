"""The sr-v4 H-v0 harm watch's health check (prereg-2026-11-29 sr-v4 rev 9 item (9); goldbot/research/sr_v4_harm.py).

  sr_v4_harm   WARN while the newest entered day of a watched (account, arm) is outside the simulated envelope
               (trailing 20-session-day mean above 22 candidates a day, `harm_watch_out_of_envelope`): the false-alarm
               claim is void for those rows; the watch keeps scoring and does not suspend on that alone. This WARN is
               the program-director's alert path (health on the status issue). Otherwise ok, with each watch's rows,
               M, threshold and whether the gate is suspended.

Absent until the watch has entered a day. Reads aux.db read-only. No order path.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "sr_v4_harm"


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


def judge(rows: list[tuple[str, str, str, str, int, float, int, float, int]], suspended: set[tuple[str, str]],
          threshold: float, envelope: float) -> Check | None:
    """rows: per watched (account, arm, model_version) its newest day (session_day, t, log_m, out_of_envelope,
    rate20, fired)."""
    if not rows:
        return None
    parts, out = [], []
    for account, arm, version, day, t, log_m, out_env, rate, fired in rows:
        sus = (account, arm) in suspended
        parts.append(f"{account}/{arm} {version[-12:]}: {t} rows to {day}, log M {log_m:.2f} "
                     f"(fires at M >= {threshold:g}){', FIRED' if fired else ''}{', gate suspended' if sus else ''}")
        if out_env:
            out.append(f"{account}/{arm} out of the simulated envelope: trailing mean {rate:.1f} candidates/day > "
                       f"{envelope:g} (FA claim void for these rows; still scoring, no suspension on that alone)")
    if out:
        return Check(name=NAME, status="warn", reason="; ".join(out + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts))


@register_check("global", block=BLOCK_TAIL, pos=172, when=_brain)
def check_sr_v4_harm(ctx: HealthContext) -> Check | None:
    """WARN while a watch is out of its simulated envelope (module docstring)."""
    from goldbot.db.connection import db_path
    from goldbot.research import sr_v4_harm as H
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'sr_v4_harm_days'").fetchone() is None:
                return None
            rows = con.execute(
                "SELECT account, arm, model_version, session_day, t, log_m, out_of_envelope, rate20, fired FROM ("
                "SELECT *, ROW_NUMBER() OVER (PARTITION BY account, arm, model_version ORDER BY session_day DESC) AS k "
                "FROM sr_v4_harm_days) WHERE k = 1 ORDER BY account, arm, model_version").fetchall()
            has_sus = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'sr_v4_gate_suspended'").fetchone()
            sus = {(str(a), str(b)) for a, b in con.execute("SELECT account, arm FROM sr_v4_gate_suspended")} \
                if has_sus else set()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read sr_v4_harm_days: {type(exc).__name__}")
    return judge([(str(a), str(b), str(c), str(d), int(t), float(m), int(o), float(r), int(f))
                  for a, b, c, d, t, m, o, r, f in rows], sus, H.FIRE_THRESHOLD, H.ENVELOPE_RATE)
