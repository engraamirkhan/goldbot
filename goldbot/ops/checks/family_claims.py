"""One candidate, one order: the lower senders' fail-closed refusals made visible (trading-safety M2 on signing the
claim code, 2026-11-30; rl-v1 card section 7; goldbot/engine/exit_policy.py `higher_refusal`). A DP (later RL) row
decides only after every higher sender of its family has decided on the candidate; a missing decision counts as
sending, so the lower sender is refused `candidate_higher_undecided:<arm>`. That is safe and silent: a family whose DP
row is refused that way learns nothing and no fill shows it.

  family_claims  per account, family (the row's `base_arm`) and UTC decision day of the last WINDOW_DAYS days: the
                 lower senders' candidates and how many were refused candidate_higher_undecided.
                 FAIL (alert) when one day has every lower-sender candidate undecided and at least ALERT_MIN of them.
                 WARN when one day's undecided share is above WARN_SHARE.
                 Otherwise ok, with the latest day's counts per family.

Absent without an aux.db, or while no arm row names a base_arm. Reads aux.db read-only and the ARM-SPEC row files
(raw YAML, no validation). No order path.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "family_claims"
WARN_SHARE = 0.05             # the ruling: WARN above 5 % undecided on a day
ALERT_MIN = 3                 # ... ALERT when one day has 100 % undecided and at least 3 candidates
WINDOW_DAYS = 7
UNDECIDED = "candidate_higher_undecided:"     # = exit_policy.UNDECIDED (the engine module is not imported here)
# = engine/exploration.py SPEC_PATH, SPEC_ARMS_PATH (tests/test_family_claims_health.py pins them equal)
SPEC_FILES = tuple(Path(__file__).parents[3] / "config" / f for f in ("exploration_arms.yaml", "spec_arms.yaml"))


def lower_senders(paths: Iterable[Path]) -> dict[str, str]:
    """{arm id: its base_arm} of every row naming a base_arm in the ARM-SPEC files (a missing or unreadable file, or a
    malformed row, is skipped: the loader refuses those rows anyway)."""
    import yaml
    out: dict[str, str] = {}
    for p in paths:
        try:
            rows = (yaml.safe_load(Path(p).read_text()) or {}).get("arms") or []
        except (OSError, yaml.YAMLError, AttributeError):
            continue
        for r in rows:
            if isinstance(r, dict) and r.get("id") and r.get("base_arm"):
                out[str(r["id"])] = str(r["base_arm"])
    return out


def judge(con: sqlite3.Connection, now: pd.Timestamp, lower: Mapping[str, str]) -> Check | None:
    """The rules of the module docstring over the lower senders' candidate rows in exploration_obs."""
    import pandas as pd
    if not lower:
        return None
    end = pd.Timestamp(now).tz_convert("UTC").floor("D") + pd.Timedelta(days=1)
    lo = end - pd.Timedelta(days=WINDOW_DAYS)
    rows = con.execute(
        "SELECT account_id, arm_id, decision_ns, blocked_reason FROM exploration_obs WHERE decision_ns >= ? AND "
        f"decision_ns < ? AND arm_id IN ({', '.join('?' for _ in lower)})",
        (int(lo.value), int(end.value), *lower)).fetchall()
    days: dict[tuple[str, str, str], list[int]] = {}
    for account, arm, ns, why in rows:
        day = str(pd.Timestamp(int(ns), tz="UTC").date())
        n_u = days.setdefault((str(account), lower[str(arm)], day), [0, 0])
        n_u[0] += 1
        n_u[1] += int(str(why or "").startswith(UNDECIDED))
    fails: list[str] = []
    warns: list[str] = []
    latest: dict[tuple[str, str], str] = {}
    for (account, base, day), (n, u) in sorted(days.items()):
        text = f"{account}/{base} {day}: {u}/{n} undecided"
        latest[(account, base)] = text
        if n >= ALERT_MIN and u == n:
            fails.append(text + " (every lower-sender candidate refused; the family's DP/RL row learns nothing)")
        elif u / n > WARN_SHARE:
            warns.append(f"{text} = {u / n:.0%} > {WARN_SHARE:.0%}")
    parts = list(latest.values()) or [f"no lower-sender candidate in {WINDOW_DAYS} days"]
    if fails:
        return Check(name=NAME, status="fail", reason="; ".join(fails + warns + parts))
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts))


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=174, when=_brain)
def check_family_claims(ctx: HealthContext) -> Check | None:
    """The lower senders' undecided refusals per account, family and day (module docstring)."""
    import pandas as pd

    from goldbot.db.connection import db_path
    lower = lower_senders(SPEC_FILES)
    if not lower:
        return None
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'exploration_obs'"
                           ).fetchone() is None:
                return None
            return judge(con, now, lower)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read the candidate rows: {type(exc).__name__}")
