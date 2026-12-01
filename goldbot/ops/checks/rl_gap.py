"""The rl-v1 fill-gap watch (R201 Phase B gate; prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term", erratum E5;
goldbot/research/rl_gap.py). The engine's `<ARM>RL` rows of a (broker, base arm) are `rl_gate:stale` while the gap
cannot be read, so a broken fill row silently stops that arm learning; and a gap carried by one row or far from 0 is
worth a look before it steers takes. Monitoring, not a rule: there is no cap on the gap.

  rl_gap  per (broker, base arm) with a served RL take, the gap as of now (the broker's latest targets mark):
          WARN when it has been unreadable for more than STALE_WARN (unreadable now and as of STALE_WARN ago), when
          more than UNRESOLVABLE_WARN_SHARE of its RL fills are unresolvable (closed by the cutoff, no replay target
          8 days on), when |gap| > GAP_WARN_R, or when one fill carries more than WEIGHT_WARN_SHARE of the weight.
          Otherwise ok, with each (broker, arm)'s gap, fills and pending.

Absent without an aux.db or while no RL take was served. Reads aux.db read-only, with no swap spec: a fill whose swap
the deals did not book and that crossed a rollover reads unreadable here though the engine (with its spec) may read it
(the reason says unreadable; the RUNBOOK step is the same: repair the fill row). No order path.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "rl_gap"
STALE_WARN_H = 24                  # the ruling: WARN when the gap has been unreadable for more than 24 h
UNRESOLVABLE_WARN_SHARE = 0.05     # ... when more than 5 % of a (broker, arm)'s RL fills are unresolvable
GAP_WARN_R = 0.25                  # ... when |gap| > 0.25 R (E5 ruling: monitoring only, no cap)
WEIGHT_WARN_SHARE = 0.5            # ... when one fill carries more than half of the sum of weights


def judge(con: sqlite3.Connection, now: pd.Timestamp) -> Check | None:
    """The rules of the module docstring over every (broker, base arm) with a served RL take."""
    import pandas as pd

    from goldbot.research import rl_gap as G
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rl_decisions'").fetchone() is None:
        return None
    pairs = con.execute("SELECT DISTINCT broker, base_arm_id FROM rl_decisions WHERE served = 1 AND action = 'take' "
                        "ORDER BY broker, base_arm_id").fetchall()
    if not pairs:
        return None
    at = pd.Timestamp(now).tz_convert("UTC")
    warns: list[str] = []
    parts: list[str] = []
    for broker, arm in pairs:
        cell = f"{broker}/{arm}"
        try:
            est = G.estimate_conn(con, broker=str(broker), arm=str(arm), as_of=at)
        except (G.GapUnreadable, sqlite3.Error) as exc:
            try:
                G.estimate_conn(con, broker=str(broker), arm=str(arm), as_of=at - pd.Timedelta(hours=STALE_WARN_H))
            except (G.GapUnreadable, sqlite3.Error):
                warns.append(f"{cell}: gap stale for more than {STALE_WARN_H} h, <ARM>RL sends nothing there "
                             f"({exc})")
                continue
            parts.append(f"{cell}: gap unreadable since less than {STALE_WARN_H} h ({exc})")
            continue
        seen = est.n_fills + est.pending
        text = f"{cell}: gap {est.gap_r:+.3f} R over {est.n_fills} fills, {est.pending} pending"
        if seen and est.unresolvable / seen > UNRESOLVABLE_WARN_SHARE:
            warns.append(f"{cell}: {est.unresolvable}/{seen} RL fills unresolvable "
                         f"> {UNRESOLVABLE_WARN_SHARE:.0%}")
        if abs(est.gap_r) > GAP_WARN_R:
            warns.append(f"{cell}: |gap| {abs(est.gap_r):.3f} > {GAP_WARN_R} R")
        if est.n_fills and est.max_w > WEIGHT_WARN_SHARE * est.sum_w:
            warns.append(f"{cell}: one fill carries {est.max_w / est.sum_w:.0%} > half of the weight")
        parts.append(text)
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts))


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=179, when=_brain)
def check_rl_gap(ctx: HealthContext) -> Check | None:
    """The rl-v1 fill gap per (broker, base arm) (module docstring)."""
    import pandas as pd

    from goldbot.db.connection import db_path
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            return judge(con, now)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read the RL fill gap: {type(exc).__name__}")
