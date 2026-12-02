"""The vantage learning cohort's end rule, counted daily (docs/research/prereg-amendment-2026-12-01-vantage-learning-
cohort.md rule 7, "Stop paying once measured (tighten only, 0 K)"). Counts only: no label, reward or edge is read.

  vantage_cohort_end_due  per non-ICM account whose learning cohort is configured (vantage-demo), as of now:
          the cohort's entries since `since` ("cohort entries on vantage-demo since `since` (`evidence_class:
          learning_cohort`) in the r2 entry cells `london:entry` and `newyork:entry` of `leg_slippage_table`. Older
          vantage legs do not count, and no exit leg counts"), the share of them filled within $0.005 of the quote,
          and the ISO weeks whose cohort closes lost the weekly cap.
          WARN (end due) when any of the rule's three conditions holds: "both counts reach 50; or 50 cohort entries
          show 95 % or more filled within $0.005 of the quote ...; or the weekly cap binds in two consecutive ISO
          weeks". The research director then sets `until` to that day within one business day and tells the
          program-director. A cohort already past its `until` is reported ok (ended).
          Otherwise ok, with the counts.

The legs are the r2 table's own (`execution.costs.leg_slippage_table` and `entry_at_quote_share` on the ledger's entry
legs: the send quote vs the fill, `research.exploration_data.ledger_legs`' rule), so the counts are the r2 cells'. A fill
void for the cost cells (`evidence_exclusions`) leaves the entry legs, as there, never the week's money; an order the
broker never held is left out of both. The at-quote share is over the cohort's entries from all sessions, as
`research.exploration_data.replay_costs_v2` charges its entry cells (one share per broker, every session). The weekly
cap is read on realised closes and no-P&L closes at their stop, as `exploration_cohort.read`, by the ISO week the close
fell in; unrecorded pending charges are not seen, so this line can report a bound week later than the engine's hold,
never earlier.

Absent without an aux.db or a configured non-ICM cohort on an enabled account. Reads aux.db read-only and
config/accounts.yaml (no keyring). No order path, no write.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from goldbot.base import FrozenRecord
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "vantage_cohort_end_due"
CELLS = ("london:entry", "newyork:entry")    # rule 7: the r2 entry cells counted
CELL_ENTRIES = 50                            # "both counts reach 50"
AT_QUOTE_ENTRIES = 50                        # "or 50 cohort entries show 95 % or more filled within $0.005 of the quote"
BOUND_WEEKS = 2                              # "or the weekly cap binds in two consecutive ISO weeks"
EVIDENCE = "learning_cohort"


class EndDue(FrozenRecord):
    """One cohort's rule-7 counts as of a moment, and the conditions that hold (`due`, empty while it runs on)."""
    account: str
    since: str
    cells: dict[str, int]                    # CELLS -> cohort entries since `since`
    entries: int                             # every cohort entry since `since`, all sessions
    at_quote_share: float | None             # share within ENTRY_AT_QUOTE_TOL_USD of the quote; None without entries
    bound_weeks: tuple[str, ...]             # "YYYY-Www" whose cohort closes lost the weekly cap
    due: tuple[str, ...]


def _consecutive(weeks: Sequence[str], run: int) -> bool:
    """Whether `run` ISO weeks in a row are all in `weeks` ("YYYY-Www")."""
    import datetime as dt
    mondays = sorted(dt.date.fromisocalendar(int(w[:4]), int(w[6:]), 1) for w in weeks)
    streak = 1
    for a, b in zip(mondays, mondays[1:]):
        streak = streak + 1 if (b - a).days == 7 else 1
        if streak >= run:
            return True
    return run <= 1 and bool(mondays)


def end_due(rows: Iterable[tuple[str, str, str]], *, account: str, since: str, week_cap: float, now: pd.Timestamp,
            void: Iterable[str] = (), caps: Mapping[str, float] | None = None) -> EndDue:
    """Rule 7's counts over exploration_trades rows (client_order_id, account_id, body JSON): only `account`'s cohort
    fills (`evidence_class` learning_cohort) sent on or after `since` 00:00 UTC and by `now`. Entry legs only (the
    send quote vs the fill), `void` order ids left out of them; orders the broker never held left out of everything.
    A filled close without a P&L is charged -(its stop loss, else its member's per-trade cap in `caps`, else the
    largest) - its cost, as `exploration_cohort.read`."""
    import pandas as pd

    from goldbot.execution.costs import ENTRY_AT_QUOTE_SHARE, entry_at_quote_share, leg_slippage_table
    start, at = pd.Timestamp(since, tz="UTC"), pd.Timestamp(now).tz_convert("UTC")
    skip = set(void)
    cap_of = dict(caps or {})
    widest = max(cap_of.values(), default=0.0)
    legs: list[tuple[pd.Timestamp, str, int, float, float]] = []
    week_pnl: dict[str, float] = {}
    for cid, acct, body in rows:
        if str(acct) != account:
            continue
        r: dict[str, Any] = json.loads(body)
        if r.get("evidence_class") != EVIDENCE or r.get("void") is not None:
            continue
        sent = pd.Timestamp(r["sent_utc"]).tz_convert("UTC")
        if not start <= sent <= at:
            continue
        q, fill = r.get("requested_price"), r.get("fill_price")
        if q is not None and fill is not None and cid not in skip:
            legs.append((sent, "entry", int(r["side"]), float(q), float(fill)))
        if fill is not None and r.get("exit_utc") is not None:
            closed = pd.Timestamp(r["exit_utc"]).tz_convert("UTC")
            if closed <= at:
                if r.get("pnl") is not None:
                    v = float(r["pnl"])
                else:
                    stop = r.get("stop_loss")
                    v = -((float(stop) if stop is not None else cap_of.get(str(r.get("arm_id")), widest))
                          + float(r.get("cost") or 0.0))
                iso = closed.isocalendar()
                key = f"{iso[0]:04d}-W{iso[1]:02d}"
                week_pnl[key] = week_pnl.get(key, 0.0) + v
    frame = pd.DataFrame(legs, columns=["ts_utc", "leg", "side", "requested", "filled"])
    table = leg_slippage_table(frame, prior_usd=0.0, min_fills=CELL_ENTRIES)
    cells = {c: table[c].n for c in CELLS}
    share = entry_at_quote_share(frame)
    bound = tuple(sorted(w for w, pnl in week_pnl.items() if pnl <= -week_cap))
    due: list[str] = []
    if all(n >= CELL_ENTRIES for n in cells.values()):
        due.append(f"both entry cells reached {CELL_ENTRIES}")
    if len(frame) >= AT_QUOTE_ENTRIES and share is not None and share >= ENTRY_AT_QUOTE_SHARE:
        due.append(f"{share:.0%} of {len(frame)} entries filled at the quote (>= {ENTRY_AT_QUOTE_SHARE:.0%})")
    if _consecutive(bound, BOUND_WEEKS):
        due.append(f"weekly cap bound in {BOUND_WEEKS} consecutive ISO weeks")
    return EndDue(account=account, since=since, cells=cells, entries=len(frame), at_quote_share=share,
                  bound_weeks=bound, due=tuple(due))


def judge(con: sqlite3.Connection, accounts: Iterable[Any], now: pd.Timestamp) -> Check | None:
    """The module docstring's rules for every non-ICM account with a configured cohort; None when there is none or
    the ledger table is missing."""
    import pandas as pd

    from goldbot.research.evidence_exclusions import excluded
    named = [a for a in accounts if a.exploration.cohort is not None and a.broker != "icm"]
    if not named:
        return None
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'exploration_trades'").fetchone() is None:
        return None
    rows = con.execute("SELECT client_order_id, account_id, body FROM exploration_trades").fetchall()
    void = excluded(con, "cost_cells")
    at = pd.Timestamp(now).tz_convert("UTC")
    warns: list[str] = []
    parts: list[str] = []
    for acc in named:
        co = acc.exploration.cohort
        caps = {a: acc.exploration.arms[a].max_loss for a in co.arms if a in acc.exploration.arms}
        got = end_due(rows, account=acc.account_id, since=co.since, week_cap=co.week_loss_cap_gbp, now=at, void=void,
                      caps=caps)
        share = "n/a" if got.at_quote_share is None else f"{got.at_quote_share:.0%}"
        text = (f"{acc.account_id} since {co.since}: entries " + ", ".join(f"{c} {n}/{CELL_ENTRIES}"
                                                                        for c, n in got.cells.items())
                + f" ({got.entries} in all, {share} at the quote); weekly cap bound in "
                + (", ".join(got.bound_weeks) or "no week"))
        if str(at.date()) > co.until:
            parts.append(f"{text}; ended (until {co.until})")
        elif got.due:
            warns.append(f"{acc.account_id}: cohort end due ({'; '.join(got.due)}): the research director sets "
                         f"`until` to today (rule 7). {text}")
        else:
            parts.append(text)
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts))


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=182, when=_brain)
def check_vantage_cohort_end_due(ctx: HealthContext) -> Check | None:
    """The vantage cohort's rule-7 end condition, counts only (module docstring)."""
    import pandas as pd

    from goldbot.db.connection import db_path
    from goldbot.ops.accounts import load_accounts
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        accounts = [a for a in load_accounts(logins=False).values() if a.enabled]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Check(name=NAME, status="warn", reason=f"can't read config/accounts.yaml: {type(exc).__name__}")
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            return judge(con, accounts, now)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read the cohort's entries: {type(exc).__name__}")
