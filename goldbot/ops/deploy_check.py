"""The post-deploy check per account (CTO rule 4; red-team 2026-12-07 F4/A3): about 10 minutes after a deploy, for
every enabled account, the bridge answers, an engine pass completed, decisions are journalled, entry status is open
(or closed for a stated reason) and broker positions reconcile. goldbot-deploy-all prints this block into its deploy
log, so every deploy note carries the per-account result instead of heartbeats only.

Read-only: it reads `goldbot run health`'s checks (run here, or a report written with `--out`), the engine's loop
heartbeat (state/heartbeat_engine-<account>.json), its state file (state/engine_<account>.json) and the modification
time of the decisions journal's part files (<data_root>/decisions/source=<account>/...). It changes nothing and never
restarts anything; acting on a FAIL (rolling back) stays with the operator (RUNBOOK "Rule 4 after a deploy").

Each item is ok, wait or fail. `wait` is not a fault yet: no 15m decision close has passed since the deploy (the
engine journals on its decision closes), or the market is closed. An account is PASS when every item is ok, PENDING
when the worst is wait, FAIL otherwise. Exit 0 all PASS, 3 some PENDING (re-check after the next close), 1 any FAIL.

Decisions are evidence only at a close where the engine has something to journal. The rule (2026-12-08, a 21:40 UTC
box deploy false-FAILed the gold-only accounts at 21:55): "a decisions gap that falls in the account's pre-close /
daily-break quiet window is a wait, with the time decisions are next expected; a silent engine at an open-market close
stays a FAIL". A 15m close is *expected* when the account's session table (the one its engine publishes in
engine_<account>.json "sessions": the broker's windows, else the static rule on its server_tz, NY+7 DST included) has
the market open from `deploy_check.reopen_quiet_min` before it to `deploy_check.pre_close_quiet_min` after it
(settings.yaml; on the week-close day the market counts as closed from the table's friday_cut, when entries stop). No
part since the deploy although `deploy_check.missed_closes` expected closes passed (each plus CLOSE_GRACE_S) is a FAIL;
otherwise a wait naming the close it is judged at, and the block ends with when and how to check again (`recheck_at`, read by
goldbot-deploy-all). A table that cannot be read is the static rule; one that cannot be evaluated makes every close
expected (fail closed).

Known limit: the engine journals only when it has something to record, so a healthy engine can miss open-market
closes too (vantage-demo wrote no part for ~20 closes on 2026-12-02 01:45-07:00); a deploy inside such a run is
FAILed. Only an engine per-close marker removes this (finding DECISIONS-FRESHNESS).

CLI (as the service user on the brain, in /opt/goldbot):
  python -m goldbot.ops.deploy_check --since <epoch s> [--health report.json] [--state-dir state] [--json] [--alert
  [--hint brain|boxes|both] [--box <ssh alias> ...]]
`--alert` queues one owner notice (Telegram) for a PENDING or FAIL result: the recheck goldbot-deploy-all schedules on
the brain (a transient systemd timer) when the check is due too late to wait for.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.config import DeployCheckSettings
from goldbot.data.calendar import DEFAULT_SESSIONS, SessionTable, session_table_from_cache
from goldbot.data.timeutil import server_wall

Status = Literal["ok", "wait", "fail"]
ITEMS = ("bridge", "pass", "decisions", "entry", "positions")
LOOP_FRESH_S = 120.0            # LoopWatch beats every 15 s; health's engine_loop FAILs later, this is a 10-min check
DECISION_PERIOD_S = 900         # the engine's decision_tf (15m): decisions are journalled at its closes
CLOSE_GRACE_S = 120             # a close's decisions are flushed within this long of it
LOOKAHEAD_S = 4 * 86_400        # the next expected close is searched this far ahead (a weekend plus a holiday)
RANK = {"ok": 0, "wait": 1, "fail": 2}


class Item(FrozenRecord):
    name: str
    status: Status
    detail: str
    until: float | None = None      # a wait: when (epoch s) it can be judged again; None when not known


class AccountResult(FrozenRecord):
    account: str
    items: tuple[Item, ...]

    @property
    def verdict(self) -> str:
        worst = max((RANK[i.status] for i in self.items), default=2)
        return ("PASS", "PENDING", "FAIL")[worst]

    @property
    def recheck_at(self) -> float | None:
        """PENDING: when every waiting item can be judged (the latest `until`); None when PASS / FAIL or not known."""
        waits = [i.until for i in self.items if i.status == "wait"]
        if self.verdict != "PENDING" or not waits or any(u is None for u in waits):
            return None
        return max(u for u in waits if u is not None)


def _read_json(p: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.gmtime(ts))


def _when(ts: float, now: float) -> str:
    """HH:MM:SS, with the weekday when `ts` is on another UTC day than `now`."""
    same = time.gmtime(ts)[:3] == time.gmtime(now)[:3]
    return _hhmm(ts) if same else time.strftime("%a %H:%M:%S", time.gmtime(ts))


def _bridge(checks: dict[str, dict[str, Any]], a: str) -> Item:
    rows = [checks[n] for n in (f"bridge:{a}", f"bridge_compat:{a}") if n in checks]
    if not rows:
        return Item(name="bridge", status="ok", detail="no bridge check (paper or local terminal)")
    bad = [r for r in rows if r.get("status") == "fail"]
    if bad:
        return Item(name="bridge", status="fail", detail="; ".join(f"{r['name']} {str(r.get('reason', ''))[:120]}"
                                                                    for r in bad))
    return Item(name="bridge", status="ok", detail=", ".join(f"{r['name']} {r.get('status')}" for r in rows))


def _pass(state_dir: Path, a: str, since: float, now: float) -> Item:
    hb = _read_json(state_dir / f"heartbeat_engine-{a}.json")
    if hb is None:
        return Item(name="pass", status="fail", detail="no loop heartbeat (engine not running)")
    try:
        ts, started, passes = float(hb["ts"]), float(hb.get("started") or hb["ts"]), int(hb.get("passes") or 0)
    except (KeyError, TypeError, ValueError):
        return Item(name="pass", status="fail", detail="loop heartbeat unreadable")
    if not (math.isfinite(ts) and math.isfinite(started)):
        return Item(name="pass", status="fail", detail="loop heartbeat unreadable")
    restarted = "restarted by the deploy" if started >= since else "not restarted by the deploy"
    if now - ts > LOOP_FRESH_S:
        return Item(name="pass", status="fail", detail=f"loop silent for {now - ts:.0f} s ({restarted})")
    if passes < 1 or hb.get("phase") == "starting":
        return Item(name="pass", status="fail", detail=f"no completed pass since its start at {_hhmm(started)}")
    return Item(name="pass", status="ok", detail=f"{passes} passes since {_hhmm(started)} ({restarted})")


def _newest_part(root: Path) -> float | None:
    newest = None
    try:
        for p in root.rglob("*.parquet"):
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            newest = m if newest is None or m > newest else newest
    except OSError:
        return None
    return newest


def _session_table(engine: dict[str, Any] | None) -> SessionTable:
    """The session table the engine publishes; the static rule on its server zone when unreadable, else the default."""
    d = engine.get("sessions") if engine is not None else None
    if not isinstance(d, dict):
        return DEFAULT_SESSIONS
    t = session_table_from_cache(d)
    if t is not None:
        return t
    tz = d.get("server_tz")
    return DEFAULT_SESSIONS.model_copy(update={"server_tz": tz}) if isinstance(tz, str) and tz else DEFAULT_SESSIONS


class _Calendar:
    """Which 15m closes from the deploy on are expected (module docstring), on one minute grid over the table."""

    def __init__(self, table: SessionTable, quiet: DeployCheckSettings, since: float, now: float) -> None:
        self.pre, self.post = quiet.pre_close_quiet_min * 60, quiet.reopen_quiet_min * 60
        self.first = math.ceil(since / DECISION_PERIOD_S) * DECISION_PERIOD_S
        self.start = self.first - self.post - 60
        end = max(now, self.first) + LOOKAHEAD_S + self.pre
        grid = pd.date_range(pd.Timestamp(self.start, unit="s", tz="UTC"), pd.Timestamp(end, unit="s", tz="UTC"),
                             freq="min")
        self.open = np.asarray(table.is_open(grid), dtype=bool)
        if not table.always_open:       # entries stop at the week-close day's cut, and so do the decisions (12-04)
            wall = server_wall(grid, table.server_tz)
            cut = table.friday_cut.hour * 60 + table.friday_cut.minute
            self.open &= ~((wall.dayofweek == table.week_close_day) & (wall.hour * 60 + wall.minute >= cut))
        self.closes = np.arange(self.first, end - self.pre + 1, DECISION_PERIOD_S, dtype=np.float64)

    def _i(self, ts: float) -> int:
        return int((ts - self.start) // 60)

    def expected(self, c: float) -> bool:
        return bool(self.open[self._i(c - self.post):self._i(c + self.pre) + 1].all())

    def expected_from(self, after: float, k: int) -> float | None:
        """The k-th expected close later than `after` (k >= 1); None when not within LOOKAHEAD_S."""
        seen = 0
        for c in self.closes:
            if c > after and self.expected(float(c)):
                seen += 1
                if seen == k:
                    return float(c)
        return None

    def why(self, c: float) -> str:
        """The closure that makes the close `c` quiet, e.g. "the market closes at X and reopens at Y UTC"."""
        o = self.open
        shut = next((k for k in range(self._i(c - self.post), self._i(c + self.pre) + 1) if not o[k]), None)
        if shut is None:
            return "outside the session"
        back = shut
        while back > 0 and not o[back - 1]:
            back -= 1
        again = next((k for k in range(shut, len(o)) if o[k]), None)

        def t(k: int) -> str:
            return _hhmm(self.start + k * 60)
        if again is not None and self.start + again * 60 <= c:
            return f"the market reopened at {t(again)} UTC"
        closes = f"closes at {t(back)}" if back > 0 else "is closed"
        return f"the market {closes} and reopens at {t(again)} UTC" if again is not None else f"the market {closes}"


def _decisions(data_root: Path | None, engine: dict[str, Any] | None, a: str, since: float, now: float,
               quiet: DeployCheckSettings) -> Item:
    if data_root is None:
        return Item(name="decisions", status="fail", detail="data_root unknown (settings did not load)")
    newest = _newest_part(data_root / "decisions" / f"source={a}")
    if newest is not None and newest >= since:
        return Item(name="decisions", status="ok", detail=f"journalled (newest part {_hhmm(newest)})")
    closed = engine is not None and engine.get("market_closed") is True
    first_close = math.ceil(since / DECISION_PERIOD_S) * DECISION_PERIOD_S
    n = quiet.missed_closes
    try:
        cal: _Calendar | None = _Calendar(_session_table(engine), quiet, since, now)
    except Exception:                    # noqa: BLE001 - an unusable table: every close is expected (fail closed)
        cal = None
    passed = [float(c) for c in np.arange(first_close, now - CLOSE_GRACE_S + 1, DECISION_PERIOD_S)]
    missed = [c for c in passed if cal is None or cal.expected(c)]
    if len(missed) >= n and not closed:
        return Item(name="decisions", status="fail",
                    detail=f"none journalled since the deploy ({_hhmm(since)}) although {len(missed)} expected closes "
                           f"passed (the last at {_when(missed[-1], now)}; FAIL from {n})")
    last = missed[-1] if missed else first_close - DECISION_PERIOD_S
    judged = (cal.expected_from(last, n - len(missed)) if cal is not None
              else last + (n - len(missed)) * DECISION_PERIOD_S)
    until = judged + CLOSE_GRACE_S if judged is not None else None
    then = (f"; FAIL if still none after the {_when(judged, now)} close, the {n}th expected close since the deploy "
            f"(re-check after {_when(until, now)} UTC)" if judged is not None and until is not None else "")
    if closed:
        return Item(name="decisions", status="wait", detail=f"none since the deploy: market closed{then}", until=until)
    if cal is not None and not missed and not cal.expected(first_close):
        return Item(name="decisions", status="wait", until=until,
                    detail=f"none since the deploy: quiet window ({cal.why(first_close)}; decisions are not expected "
                           f"{quiet.pre_close_quiet_min} min before a close to {quiet.reopen_quiet_min} min after a "
                           f"reopen){then}")
    if not passed:
        return Item(name="decisions", status="wait", until=until,
                    detail=f"none yet: first decision close after the deploy is {_hhmm(first_close)}{then}")
    return Item(name="decisions", status="wait", until=until,
                detail=f"none yet: {len(missed)} of {n} expected closes since the deploy passed without a part (an "
                       f"engine journals only when it has something to record){then}")


def _entry(checks: dict[str, dict[str, Any]], a: str) -> Item:
    row = checks.get(f"entry_status:{a}")
    if row is None:
        return Item(name="entry", status="fail", detail="no entry_status check in the report")
    reason = str(row.get("reason", ""))[:160]
    return Item(name="entry", status="fail" if row.get("status") == "fail" else "ok", detail=reason)


def _positions(checks: dict[str, dict[str, Any]], engine: dict[str, Any] | None, a: str, since: float) -> Item:
    if engine is None:
        return Item(name="positions", status="fail", detail=f"no engine_{a}.json")
    try:
        written = float(engine.get("ts", 0))
    except (TypeError, ValueError):
        written = 0.0
    if not written >= since:
        return Item(name="positions", status="fail", detail="engine state not written since the deploy (no reconcile)")
    problems = []
    if int(engine.get("positions_unreadable") or 0):
        problems.append(f"broker positions unreadable {engine.get('positions_unreadable')}x in a row")
    # engine/unconfirmed.py summary() is always a dict ({"count": 0, ...} when none): judge the count, not truthiness.
    # A shape it cannot read fails closed.
    unconfirmed = engine.get("unconfirmed_orders") or {}
    try:
        n_unconfirmed = int(unconfirmed.get("count") or 0) if isinstance(unconfirmed, dict) else -1
    except (TypeError, ValueError):
        n_unconfirmed = -1
    if n_unconfirmed < 0:
        problems.append(f"unconfirmed_orders unreadable ({str(unconfirmed)[:60]})")
    elif n_unconfirmed > 0:
        problems.append(f"{n_unconfirmed} unconfirmed orders")
    stops = checks.get(f"stop_coverage:{a}")
    if stops is not None and stops.get("status") == "fail":
        problems.append(f"stop_coverage {str(stops.get('reason', ''))[:120]}")
    if problems:
        return Item(name="positions", status="fail", detail="; ".join(problems))
    return Item(name="positions", status="ok",
                detail=f"{engine.get('open_positions', 0)} open, read by the broker after the deploy")


def rule4(checks: list[dict[str, Any]], state_dir: Path, data_root: Path | None, accounts: list[str], since: float,
          now: float, quiet: DeployCheckSettings | None = None) -> list[AccountResult]:
    """One result per account, items in ITEMS order. Pure over its inputs (files are only read). `quiet`: the
    settings' deploy_check margins (defaults when None)."""
    q = quiet if quiet is not None else DeployCheckSettings()
    by_name = {str(c.get("name")): c for c in checks if isinstance(c, dict)}
    out = []
    for a in accounts:
        engine = _read_json(state_dir / f"engine_{a}.json")
        out.append(AccountResult(account=a, items=(
            _bridge(by_name, a), _pass(state_dir, a, since, now), _decisions(data_root, engine, a, since, now, q),
            _entry(by_name, a), _positions(by_name, engine, a, since))))
    return out


def render(results: list[AccountResult], since: float, now: float) -> str:
    lines = [f"rule 4 at {_hhmm(now)} UTC, deploy at {_hhmm(since)} UTC ({(now - since) / 60:.0f} min):"]
    for r in results:
        lines.append(f"  {r.account}: {r.verdict}")
        lines.extend(f"    {i.name:<9} {i.status:<4} {i.detail}" for i in r.items)
    if not results:
        lines.append("  no enabled account")
    pending = [r for r in results if r.verdict == "PENDING"]
    if pending:
        cmd = f"python -m goldbot.ops.deploy_check --since {since:.0f}"
        ats = [r.recheck_at for r in pending]
        if all(at is not None for at in ats):
            at = max(a for a in ats if a is not None)
            lines.append(f"  re-check after {_when(at, now)} UTC (recheck_at={at:.0f}): {cmd}")
        else:
            lines.append(f"  re-check after the next 15m close: {cmd}")
    return "\n".join(lines)


def exit_code(results: list[AccountResult]) -> int:
    verdicts = {r.verdict for r in results}
    return 1 if "FAIL" in verdicts or not results else 3 if "PENDING" in verdicts else 0


NOTICE_ROLE = "deploy_check"
HINTS = ("brain", "boxes", "both")
_ALIAS = re.compile(r"[a-z0-9][a-z0-9-]*")
_ROLLBACK = "ssh {} 'sudo goldbot-deploy --rollback <previous sha>'"


def rollback_hint(hint: str | None, boxes: Sequence[str] = ()) -> tuple[str | None, tuple[str, ...]]:
    """goldbot-deploy-all's fixed-token hint of what its run changed (SRE D4): `hint` one of HINTS, else None; the
    boxes kept only as ssh aliases ([a-z0-9-], not starting with "-"), and only with a hint naming boxes. Nothing
    else from the command line reaches the owner's message."""
    h = hint if hint in HINTS else None
    kept = tuple(b for b in boxes if _ALIAS.fullmatch(b)) if h in ("boxes", "both") else ()
    return h, kept


def _rollback_lines(hint: str | None, boxes: Sequence[str]) -> list[str]:
    h, kept = rollback_hint(hint, boxes)
    if h is None:
        return ["Roll back what the deploy changed (RUNBOOK 'Rule 4 in every deploy log')."]
    out = []
    if h == "brain":
        out.append("Roll back the brain: " + _ROLLBACK.format("goldbot-brain"))
    elif h == "both":
        out.append("Not sure which the run changed: roll back the brain (" + _ROLLBACK.format("goldbot-brain")
                   + ") and/or the boxes:")
    else:
        out.append("The brain was not deployed by that run; roll back the boxes it changed:")
    if h != "brain":
        out.extend(_ROLLBACK.format(b) for b in kept)
        if not kept:
            out.append("no MT5 box was changed by that run")
    return out


def alert(state_dir: Path, results: list[AccountResult], since: float, now: float, *, hint: str | None = None,
          boxes: Sequence[str] = ()) -> bool:
    """`--alert` (the recheck goldbot-deploy-all schedules on the brain when it is due too late to wait for): one owner
    notice for a PENDING or FAIL result, through the existing notice path (`limits_job.queue_notice`:
    state/agent_runs.jsonl, relayed by the Telegram service). Nothing when every account passes. A FAIL names the
    rollback `hint` / `boxes` say (`rollback_hint`), else the generic RUNBOOK line. Returns whether one was queued."""
    bad = [r for r in results if r.verdict != "PASS"] if results else []
    if results and not bad:
        return False
    from goldbot.ops.limits_job import queue_notice
    lines = [f"Rule 4 after the deploy at {_hhmm(since)} UTC, checked {_hhmm(now)} UTC:"]
    for r in bad:
        worst = [i for i in r.items if i.status != "ok"]
        lines.append(f"{r.account} {r.verdict}: " + "; ".join(f"{i.name} {i.detail}"[:200] for i in worst))
    if not results:
        lines.append("no enabled account")
    if any(r.verdict == "FAIL" for r in bad) or not results:
        lines.extend(_rollback_lines(hint, boxes))
    else:
        lines.append(f"Check again: python -m goldbot.ops.deploy_check --since {since:.0f}")
    return queue_notice(state_dir, "\n".join(lines), role=NOTICE_ROLE)


def main(argv: list[str]) -> int:  # pragma: no cover - thin CLI over rule4 (tested)
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.deploy_check")
    ap.add_argument("--since", type=float, required=True, help="the deploy's start, epoch seconds (brain clock)")
    ap.add_argument("--health", help="a `goldbot run health --out` report; default: run the checks now")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--alert", action="store_true", help="queue an owner notice (Telegram) unless every account passes")
    ap.add_argument("--hint", help="with --alert: what the deploy changed, brain | boxes | both (else ignored)")
    ap.add_argument("--box", action="append", default=[], help="with --hint boxes|both: a box's ssh alias (repeat)")
    args = ap.parse_args(argv)
    from goldbot.ops.health import HealthContext, run_checks
    ctx = HealthContext.from_runtime(args.state_dir)
    if args.health:
        checks = json.loads(Path(args.health).read_text(encoding="utf-8")).get("checks", [])
    else:
        checks = [c.model_dump() for c in run_checks(ctx).checks]
    data_root = Path(ctx.settings.data_root).expanduser() if ctx.settings is not None else None
    quiet = ctx.settings.deploy_check if ctx.settings is not None else None
    now = time.time()
    results = rule4(checks, Path(args.state_dir), data_root, [a.account_id for a in ctx.accounts], args.since, now,
                    quiet)
    if args.json:
        print(json.dumps([{"account": r.account, "verdict": r.verdict, "recheck_at": r.recheck_at,
                           "items": [i.model_dump() for i in r.items]} for r in results]))
    else:
        print(render(results, args.since, now))
    if args.alert:
        alert(Path(args.state_dir), results, args.since, now, hint=args.hint, boxes=args.box)
    return exit_code(results)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
