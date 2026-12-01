"""The rl-v1 fill-gap watch (R201 Phase B gate; prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term", erratum E5;
goldbot/research/rl_gap.py). The engine's `<ARM>RL` rows of a (broker, base arm) are `rl_gate:stale` while the gap
cannot be read, so a broken fill row silently stops that arm learning; and a gap carried by one row or far from 0 is
worth a look before it steers takes. Monitoring, not a rule: there is no cap on the gap.

  rl_gap  per (broker, base arm) with a served RL take, the gap as of now (the broker's latest targets mark):
          WARN when it has been unreadable for more than STALE_WARN (unreadable now and as of STALE_WARN ago), when
          more than UNRESOLVABLE_WARN_SHARE of its RL fills are unresolvable (closed by the cutoff, no replay target
          8 days on), when |gap| > GAP_WARN_R, or, from DOMINANCE_MIN_EVENTS distinct events, when one fill carries more than
          WEIGHT_WARN_SHARE of the weight (below that, the shrink factor sum w/(sum w + 30) and max_w are shown).
          Otherwise ok, with each (broker, arm)'s gap, fills and pending.

Absent without an aux.db or while no RL take was served. Reads aux.db read-only, with the swap spec the engine of the
(broker, arm)'s serving account reads (`rl_gap.engine_swap_spec`: its cost table and server clock from the health
context, quant P2), so an overnight fill whose swap the deals did not book reads as the engine reads it; without the
account's clock or the settings it reads with none (such a fill is then unreadable here). No order path.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "rl_gap"
STALE_WARN_H = 24                  # the ruling: WARN when the gap has been unreadable for more than 24 h
UNRESOLVABLE_WARN_SHARE = 0.05     # ... when more than 5 % of a (broker, arm)'s RL fills are unresolvable
GAP_WARN_R = 0.25                  # ... when |gap| > 0.25 R (E5 ruling: monitoring only, no cap)
WEIGHT_WARN_SHARE = 0.5            # ... when one fill carries more than half of the sum of weights,
DOMINANCE_MIN_EVENTS = 5           # ... from 5 distinct events (quant (b), counted in events on #588); below, shrink and max_w are shown


def judge(con: sqlite3.Connection, now: pd.Timestamp, *, state_dir: Any = None,
          server_tz: Mapping[str, str | None] | None = None, prior: Any = None) -> Check | None:
    """The rules of the module docstring over every (broker, base arm) with a served RL take. `state_dir`,
    `server_tz` (account -> server clock) and `prior` (the settings' swap prior) give the engine's swap spec."""
    import pandas as pd

    from goldbot.research import rl_gap as G
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rl_decisions'").fetchone() is None:
        return None
    pairs = con.execute("SELECT broker, base_arm_id, MIN(account_id) FROM rl_decisions WHERE served = 1 AND "
                        "action = 'take' GROUP BY broker, base_arm_id ORDER BY broker, base_arm_id").fetchall()
    if not pairs:
        return None
    at = pd.Timestamp(now).tz_convert("UTC")
    clocks = server_tz or {}
    warns: list[str] = []
    parts: list[str] = []
    for broker, arm, account in pairs:
        cell = f"{broker}/{arm}"
        tz = clocks.get(str(account))
        swap = None
        if tz is not None and prior is not None and state_dir is not None:
            swap = G.engine_swap_spec(state_dir, str(account), tz, prior)
        kw: dict[str, Any] = dict(broker=str(broker), arm=str(arm), swap_spec=swap, server_tz=tz)
        try:
            est = G.estimate_conn(con, as_of=at, **kw)
        except (G.GapUnreadable, sqlite3.Error) as exc:
            try:
                G.estimate_conn(con, as_of=at - pd.Timedelta(hours=STALE_WARN_H), **kw)
            except (G.GapUnreadable, sqlite3.Error):
                warns.append(f"{cell}: gap stale for more than {STALE_WARN_H} h, <ARM>RL sends nothing there "
                             f"({exc})")
                continue
            parts.append(f"{cell}: gap unreadable since less than {STALE_WARN_H} h ({exc})")
            continue
        seen = est.n_fills + est.pending
        text = f"{cell}: gap {est.gap_r:+.3f} R over {est.n_fills} fills ({est.n_events} events), {est.pending} pending"
        if seen and est.unresolvable / seen > UNRESOLVABLE_WARN_SHARE:
            warns.append(f"{cell}: {est.unresolvable}/{seen} RL fills unresolvable "
                         f"> {UNRESOLVABLE_WARN_SHARE:.0%}")
        if abs(est.gap_r) > GAP_WARN_R:
            warns.append(f"{cell}: |gap| {abs(est.gap_r):.3f} > {GAP_WARN_R} R")
        if est.n_events >= DOMINANCE_MIN_EVENTS and est.max_w > WEIGHT_WARN_SHARE * est.sum_w:
            warns.append(f"{cell}: one fill carries {est.max_w / est.sum_w:.0%} > half of the weight")
        elif est.n_fills:
            text += (f" (shrink {est.sum_w / (est.sum_w + G.PSEUDO_ROWS):.2f}, max_w {est.max_w:.1f} of "
                     f"{est.sum_w:.1f})")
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
    clocks = {a.account_id: a.server_tz for a in getattr(ctx, "accounts", None) or []}
    settings = getattr(ctx, "settings", None)
    prior = None
    if settings is not None:
        from goldbot.execution.costs import settings_swap
        prior = settings_swap(settings)
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            return judge(con, now, state_dir=ctx.state_dir, server_tz=clocks, prior=prior)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read the RL fill gap: {type(exc).__name__}")
