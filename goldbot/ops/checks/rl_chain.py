"""The rl-v1 daily chain (SRE follow-up of the R201 slice A reviews; research/rl_update.py, ops/rl_targets.py):
rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15 UTC, each step waiting for the previous one's mark in aux
`rl_job_marks`. Every job can finish "ok" and still leave its step undone: rl_targets ran before rl_shadow's mark
(`pending`), rl_update before rl_targets' (`targets_pending`). The day's fit is then skipped. The next night catches
up (the shadow step fills every event with no row, the targets step every settled day), so one miss costs one day of
learning, but two in a row leave the served posterior older than rl_posterior.STALE_AFTER (49 h) and the engine
refuses rl_gate:stale. `job:<name>` sees only a failed or overdue job; this line sees the chain.

  rl_chain   absent while RL is off (no enabled demo probe_only account on an rl-v1 broker, rl_update.eligible),
             before the chain ever ran (no mark at an earlier cutoff and no step started since the judged one), or
             while no step of the chain is in the scheduler's status: rl-v1 closed by dependency 2026-12-05
             (docs/research/prereg-2026-11-30-rl-v1.md) and its jobs left JOBS 2026-12-11; a closed spec scheduled
             again is the learning_jobs check's FAIL (goldbot/ops/learning_contract.py)
             warn  the first missing link of the judged cutoff, per broker: rl_shadow's mark, rl_targets' mark, or
                   rl_update's report of the cutoff (skipped the broker as targets_pending, or no report at all)
             warn  an eligible account's newest served posterior (preserve_ok) of a variant is older than
                   STALE_AFTER while its broker's fit is meant to run
             warn  rl_targets' last run reported a cell (account, arm) of an eligible broker with more than 5 % of
                   its candidates masked `geometry_unlogged` (rl_reward.warn_geometry_unlogged: a geometry refusal
                   the row cannot show, decided on the block reason alone until BACKLOG obs-geometry-columns logs
                   box height and the broker's stops level)
             ok    per broker, what the update did: fitted, or not started by design (`dp_v1_unserved`,
                   `history_prior_missing`: "If dp-v1 v0 does not exist, rl-v1 does not start", card section 3)

The judged cutoff is the latest 21:00 UTC at least JUDGE_AFTER before now (from 22:00 UTC, that day's; before, the
day before's), so a chain that is still running is never judged. While rl_update has already reported a later cutoff
(21:15-22:00) its report of the judged one is gone and that link is not judged.

Never FAIL (deploy-watch note, 2026-12-01): DP and RL are off on purpose until dp-v1 serves, the chain is research
on demo probe accounts (0 K), and a failed or overdue job is already job:<name>'s FAIL. In NOTIFY_ON_WARN: one miss is
recoverable by the next night, so the owner hears of it while there is still a night to fix it in. RUNBOOK
"rl-v1 daily chain". Reads aux.db read-only and the scheduler's status; no order path.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "rl_chain"
JUDGE_AFTER = pd.Timedelta(hours=1)          # rl_update's slot 21:15 + 45 min
OFF_BY_DESIGN = ("dp_v1_unserved", "history_prior_missing")
CHAIN_JOBS = frozenset({"rl_shadow", "rl_targets", "rl_update"})


def _ts(v: Any) -> pd.Timestamp | None:
    if not v:
        return None
    try:
        t = pd.Timestamp(v)
    except (ValueError, TypeError):
        return None
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _has(con: sqlite3.Connection, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def judge(con: sqlite3.Connection, now: pd.Timestamp, accounts: Sequence[Any],
          jobs: Mapping[str, Mapping[str, Any]]) -> Check | None:
    """The rules of the module docstring; `accounts`: the configured accounts, `jobs`: the scheduler's job states."""
    from goldbot.research import rl_posterior as P
    from goldbot.research import rl_update as U
    ok_accounts = [a for a in accounts if U.eligible(a) and a.broker in U.ARMS]
    brokers = sorted({str(a.broker) for a in ok_accounts})
    if not brokers or not _has(con, "rl_job_marks") or not CHAIN_JOBS & set(jobs):
        return None                           # RL off, never ran, or unscheduled (rl-v1 closed 2026-12-05)
    cutoff = U.cutoff_of(pd.Timestamp(now) - JUDGE_AFTER)
    c_ns = int(cutoff.value)
    marks = {(str(j), str(b), int(n)) for j, b, n in con.execute(
        f"SELECT job, broker, cutoff_ns FROM rl_job_marks WHERE broker IN ({', '.join('?' for _ in brokers)})",
        brokers)}
    earlier = {b for _, b, n in marks if n < c_ns}

    def ran(job: str) -> bool:
        started = _ts((jobs.get(job) or {}).get("last_started"))
        return started is not None and started >= cutoff

    upd = dict((jobs.get("rl_update") or {}).get("last_result") or {})
    upd_cut = _ts(upd.get("cutoff"))
    not_started = [str(x) for x in upd.get("not_started") or []]
    day = f"{cutoff:%Y-%m-%d %H:%M} UTC"
    warns: list[str] = []
    parts: list[str] = []
    off: set[str] = set()
    judged = False
    for b in brokers:
        started = b in earlier
        if ("shadow", b, c_ns) not in marks:
            if started or ran("rl_shadow"):
                judged = True
                warns.append(f"{b}: rl_shadow left its {day} mark pending (no shadow rows: rl_targets and rl_update "
                             "skip the day's fit; see job:rl_shadow)")
            continue
        judged = True
        if ("targets", b, c_ns) not in marks:
            if started or ran("rl_targets"):
                warns.append(f"{b}: rl_targets left its {day} mark pending (no replay targets: rl_update skips the "
                             "day's fit; see job:rl_targets)")
            continue
        if upd_cut is not None and upd_cut > cutoff:
            parts.append(f"{b} {day}: shadow and targets marked (rl_update already on {upd_cut:%Y-%m-%d})")
            continue
        if upd_cut != cutoff:
            warns.append(f"{b}: rl_update has not reported the {day} cutoff (the day's fit did not run; see "
                         "job:rl_update)")
            continue
        mine = [x.split(":", 1)[1] for x in not_started if x.startswith(f"{b}:")]
        if "targets_pending" in mine:
            warns.append(f"{b}: rl_update ran before rl_targets' {day} mark and skipped the day's fit")
        elif mine:
            if all(m in OFF_BY_DESIGN for m in mine):
                off.add(b)
            parts.append(f"{b} {day}: chain complete; fit not started ({', '.join(mine)}: rl-v1 off by design)")
        else:
            parts.append(f"{b} {day}: chain complete, {int(upd.get('published') or 0)} published")
    if _has(con, "rl_posteriors"):
        for a in sorted(ok_accounts, key=lambda a: str(a.account_id)):
            if a.broker in off:
                continue
            for variant, pub in con.execute("SELECT variant_id, MAX(published_ns) FROM rl_posteriors WHERE "
                                            "account_id = ? AND preserve_ok = 1 GROUP BY variant_id ORDER BY variant_id",
                                            (str(a.account_id),)):
                age = pd.Timestamp(now).value - int(pub)
                if age > P.STALE_AFTER.value:
                    judged = True
                    warns.append(f"{a.account_id}/{variant}: served posterior published {age / 3.6e12:.0f} h ago "
                                 f"> {P.STALE_AFTER.total_seconds() / 3600:.0f} h (the engine refuses rl_gate:stale)")
    geo = dict((jobs.get("rl_targets") or {}).get("last_result") or {}).get("geometry_unlogged") or {}
    for b in brokers:
        if cells := dict(geo.get(b) or {}):
            judged = True
            warns.append(f"{b}: geometry_unlogged above 5% of a cell's candidates (masked on the block reason alone): "
                         + ", ".join(f"{k} {v}" for k, v in sorted(cells.items())))
    if not judged and not parts:
        return None                           # the chain never ran here
    if warns:
        return Check(name=NAME, status="warn", reason="; ".join(warns + parts)[:600])
    return Check(name=NAME, status="ok", reason="; ".join(parts)[:600])


def _jobs(ctx: HealthContext) -> dict[str, Any]:
    """The scheduler's job states, read as check_scheduler reads them ({} when none)."""
    from goldbot.db.bookkeeping import scheduler_status
    doc = scheduler_status(ctx.state_dir)
    if doc is None:
        f = ctx.state_dir / "scheduler.json"
        try:
            doc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        except (ValueError, OSError):
            doc = None
    jobs = (doc or {}).get("jobs") if isinstance(doc, dict) else None
    return dict(jobs) if isinstance(jobs, dict) else {}


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=177, when=_brain)
def check_rl_chain(ctx: HealthContext) -> Check | None:
    """The rl-v1 daily chain's pending marks and stale posteriors (module docstring)."""
    from goldbot.db.connection import db_path
    from goldbot.ops import accounts as ACC
    if not _brain(ctx):
        return None
    try:
        accounts = list(ACC.load_accounts(logins=False).values())
    except Exception as exc:          # noqa: BLE001 - which accounts run rl-v1 is unknown: say so
        return Check(name=NAME, status="warn", reason=f"can't check: the accounts are unreadable ({type(exc).__name__})")
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            return judge(con, now, accounts, _jobs(ctx))
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't check: aux.db unreadable ({type(exc).__name__})")
