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

CLI (as the service user on the brain, in /opt/goldbot):
  python -m goldbot.ops.deploy_check --since <epoch s> [--health report.json] [--state-dir state] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Literal

from goldbot.base import FrozenRecord

Status = Literal["ok", "wait", "fail"]
ITEMS = ("bridge", "pass", "decisions", "entry", "positions")
LOOP_FRESH_S = 120.0            # LoopWatch beats every 15 s; health's engine_loop FAILs later, this is a 10-min check
DECISION_PERIOD_S = 900         # the engine's decision_tf (15m): decisions are journalled at its closes
CLOSE_GRACE_S = 120             # a close's decisions are flushed within this long of it
RANK = {"ok": 0, "wait": 1, "fail": 2}


class Item(FrozenRecord):
    name: str
    status: Status
    detail: str


class AccountResult(FrozenRecord):
    account: str
    items: tuple[Item, ...]

    @property
    def verdict(self) -> str:
        worst = max((RANK[i.status] for i in self.items), default=2)
        return ("PASS", "PENDING", "FAIL")[worst]


def _read_json(p: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.gmtime(ts))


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


def _decisions(data_root: Path | None, engine: dict[str, Any] | None, a: str, since: float, now: float) -> Item:
    if data_root is None:
        return Item(name="decisions", status="fail", detail="data_root unknown (settings did not load)")
    newest = _newest_part(data_root / "decisions" / f"source={a}")
    if newest is not None and newest >= since:
        return Item(name="decisions", status="ok", detail=f"journalled (newest part {_hhmm(newest)})")
    if engine is not None and engine.get("market_closed") is True:
        return Item(name="decisions", status="wait", detail="none since the deploy: market closed")
    first_close = math.ceil(since / DECISION_PERIOD_S) * DECISION_PERIOD_S
    if now < first_close + CLOSE_GRACE_S:
        return Item(name="decisions", status="wait",
                    detail=f"none yet: first decision close after the deploy is {_hhmm(first_close)}")
    return Item(name="decisions", status="fail",
                detail=f"none journalled since the deploy ({_hhmm(since)}) although the {_hhmm(first_close)} close passed")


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
          now: float) -> list[AccountResult]:
    """One result per account, items in ITEMS order. Pure over its inputs (files are only read)."""
    by_name = {str(c.get("name")): c for c in checks if isinstance(c, dict)}
    out = []
    for a in accounts:
        engine = _read_json(state_dir / f"engine_{a}.json")
        out.append(AccountResult(account=a, items=(
            _bridge(by_name, a), _pass(state_dir, a, since, now), _decisions(data_root, engine, a, since, now),
            _entry(by_name, a), _positions(by_name, engine, a, since))))
    return out


def render(results: list[AccountResult], since: float, now: float) -> str:
    lines = [f"rule 4 at {_hhmm(now)} UTC, deploy at {_hhmm(since)} UTC ({(now - since) / 60:.0f} min):"]
    for r in results:
        lines.append(f"  {r.account}: {r.verdict}")
        lines.extend(f"    {i.name:<9} {i.status:<4} {i.detail}" for i in r.items)
    if not results:
        lines.append("  no enabled account")
    return "\n".join(lines)


def exit_code(results: list[AccountResult]) -> int:
    verdicts = {r.verdict for r in results}
    return 1 if "FAIL" in verdicts or not results else 3 if "PENDING" in verdicts else 0


def main(argv: list[str]) -> int:  # pragma: no cover - thin CLI over rule4 (tested)
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.deploy_check")
    ap.add_argument("--since", type=float, required=True, help="the deploy's start, epoch seconds (brain clock)")
    ap.add_argument("--health", help="a `goldbot run health --out` report; default: run the checks now")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    from goldbot.ops.health import HealthContext, run_checks
    ctx = HealthContext.from_runtime(args.state_dir)
    if args.health:
        checks = json.loads(Path(args.health).read_text(encoding="utf-8")).get("checks", [])
    else:
        checks = [c.model_dump() for c in run_checks(ctx).checks]
    data_root = Path(ctx.settings.data_root).expanduser() if ctx.settings is not None else None
    now = time.time()
    results = rule4(checks, Path(args.state_dir), data_root, [a.account_id for a in ctx.accounts], args.since, now)
    if args.json:
        print(json.dumps([{"account": r.account, "verdict": r.verdict, "items": [i.model_dump() for i in r.items]}
                          for r in results]))
    else:
        print(render(results, args.since, now))
    return exit_code(results)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
