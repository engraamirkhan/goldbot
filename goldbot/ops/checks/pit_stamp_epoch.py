"""Health `pit_stamp_epoch` (BACKLOG 289, quant ruling (c); card prereg-2026-11-29-sr-v4-history-replay-filters.md rev 9
implementation note 4): whether the stamping-epoch rule covers every account's broker feeds.

The nightly snapshot writer (`nightly_costs` -> `feature_snapshots`, research/feature_snapshots.epoch_feeds) checks
per account and feed (ranks 0-2) that no row with ts_utc >= STAMP_EPOCH lacks a write time, and records the counts in
its result (`stamp_epoch`). A violation, or an unreadable feed, turns the rule off for that account and feed (fail
closed: its snapshots keep the note 3 count, usually `pit = nominal`). That is a research-data fault, not a trading
outage: WARN, naming the account, the feed and the count. OK when every feed is covered; nothing before the first
night that reports it. Reads only the scheduler state."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from goldbot.ops.checks._base import Check, _read_json
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "pit_stamp_epoch"
JOB = "nightly_costs"


def _jobs(ctx: HealthContext) -> dict[str, Any]:
    """The scheduler's jobs as check_scheduler reads them ({} when none)."""
    from goldbot.db.bookkeeping import scheduler_status
    doc = scheduler_status(ctx.state_dir)
    if doc is None:
        f = ctx.state_dir / "scheduler.json"
        try:
            doc = _read_json(f) if f.exists() else None
        except (ValueError, OSError):
            doc = None
    return dict((doc or {}).get("jobs") or {})


def evaluate(ctx: Any, jobs: dict[str, Any]) -> Check | None:
    """The check from the scheduler's jobs (module docstring)."""
    result = ((jobs.get(JOB) or {}).get("last_result") or {}).get("feature_snapshots") or {}
    report = result.get("stamp_epoch") if isinstance(result, dict) else None
    if not isinstance(report, dict) or not report:
        return None
    off: list[str] = []
    for account, feeds in sorted(report.items()):
        if not isinstance(feeds, dict) or "error" in feeds:
            err = feeds.get("error") if isinstance(feeds, dict) else feeds
            off.append(f"{account} all feeds (check unreadable: {err})")
            continue
        off += [f"{account} rank {rank} ({n} unstamped rows at or after STAMP_EPOCH)"
                for rank, n in sorted(feeds.items()) if int(n) != 0]
    if off:
        return Check(name=NAME, status="warn",
                     reason="stamping-epoch rule off (snapshots there stay on the note 3 count): " + "; ".join(off)
                     + " - find the unstamped writer or restore, log it and re-run P3 (card rev 9 note 4)")
    return Check(name=NAME, status="ok", reason=f"stamping-epoch rule covers ranks 0-2 of {len(report)} account(s)")


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return ctx.settings is not None and db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=176, when=_brain)
def check_pit_stamp_epoch(ctx: HealthContext) -> Check | None:
    """WARN when the stamping-epoch rule is off for any account's broker feed (module docstring)."""
    return evaluate(ctx, _jobs(ctx))
