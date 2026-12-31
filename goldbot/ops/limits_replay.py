"""A deterministic replay of the adaptive limits (ADR 0031) from the record: the closed trades, the shadow book and the
model registry of a state folder. Prints the decision of every risk day. Read only: nothing is written, not even the
core.db tables the nightly job keeps.

ADR 0031: "The rules below were therefore pre-registered (frozen) before any replay was run. A replay validates them;
it never tunes them. A change to any rule is a new ADR." So this prints, it never searches: no parameter of the rules
can be passed in. Every run is a validation that counts: record it (date, range, what it showed) in ADR 0031's replay
log.

What the record cannot give is taken on the strict side and said in the header: the drawdown and stage come from the
closed trades' realised equity path (a lower bound: floating losses are not seen), and ATR15 is unknown, as in
the nightly job (no volatility input since 2026-12-25, ADR 0031): the minimum-lot cap stays off. The job then also
holds every limit at its floor (`no_volatility_input`); the replay does not, so its rises are what the rules alone give.

BACKLOG 255: with `--data-root` the 20-day cost/model ratio is measured for every day by the job's own code
(`limits_job._cost_ratio` over the store's `exit_fills` and the labels' dukascopy 15m bars, `store_label_bars`; no
parameter of the R150 definition can be passed in). Without it the ratio is None and the cost rule inert, which the
header says. The nightly job itself reads no bars since 2026-12-26 (ADR 0031) and holds the floors instead; the store's
Dukascopy bars come from a weekly pull, so a day whose fills came after its last bar reads an unknown ratio. Two honest differences from an
earlier night: the bars are the store's today, so a fill the job held `pending` (entered after that week's last label
bar) is measured here; and the account's USD factor is the engine file's current one. The conservative bound (`CostRatio.ratio_bound`) is printed
beside it, reporting only.

    python scripts/replay_limits.py --account icm-demo --from 2026-10-20 --to 2026-11-30 [--state state]
        [--models models] [--data-root DIR]
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.ops.limits_job import (
    BarsReader,
    _cost_ratio,
    _ns,
    bounds_for,
    build_evidence,
    demo_evidence,
    market_closed_day,
    shadow_evidence,
    store_exit_legs,
    strategy_freezes,
)
from goldbot.risk.adaptive import AdaptiveState, Limits, day_start_ns, step
from goldbot.risk.gate import Stage

if TYPE_CHECKING:
    from goldbot.config import Settings
    from goldbot.data.store import Store
    from goldbot.ops.accounts import Account
    from goldbot.ops.gates_phase import ClosedTrade
    from goldbot.research.model_registry import ModelRegistry

HEADER = ("Validation replay of the frozen ADR 0031 rules (never a tuning step): record this run in ADR 0031's replay "
          "log. Drawdown and stage from realised closed trades (lower bound); cost/model {cost}; ATR15 unknown "
          "(no volatility input: minimum-lot cap off; the nightly job itself holds every limit at its floor).")


LABEL_BARS_SOURCE = "dukascopy"   # the 15m bars the research labels are built on: the cost model's bar spread


def store_label_bars(store: Store) -> BarsReader:
    """The labels' own 15m bars: the cost ratio's model spread (BACKLOG 90)."""
    return lambda s, e: store.read("bars_15m", source=LABEL_BARS_SOURCE, start=s, end=e)


class ReplayDay(FrozenRecord):
    day: date
    limits: Limits
    reasons: tuple[str, ...]
    demo_trades: int
    shadow_trades: int
    drawdown: float
    problems: tuple[str, ...] = ()
    cost_ratio_20d: float | None = None     # the ADR 0031 cost rule's input, as the nightly job measures it
    cost_ratio_bound: float | None = None   # reporting only: unmeasured fills at the window's worst (never an input)


def realised_drawdown(trades: Sequence[ClosedTrade], account_id: str, before_ns: int) -> float:
    """1 - equity / high-water mark on the realised path of the account's closed trades before `before_ns` (each
    trade's equity before plus its P&L). 0 without trades."""
    rows = sorted((t for t in trades if t.account_id == account_id and _ns(t.exit_utc) < before_ns),
                  key=lambda t: _ns(t.exit_utc))
    hwm = eq = 0.0
    for t in rows:
        hwm = max(hwm, t.equity_before)
        eq = t.equity_before + t.pnl
        hwm = max(hwm, eq)
    return max(0.0, 1.0 - eq / hwm) if hwm > 0 else 0.0


def replay(settings: Settings, acc: Account, accounts: Sequence[Account], *, state_dir: Path, models: ModelRegistry,
           start: date, end: date,
           exit_legs: Callable[[pd.Timestamp, pd.Timestamp], pd.DataFrame] | None = None,
           cost_bars_15m: Callable[[pd.Timestamp, pd.Timestamp], pd.DataFrame] | None = None) -> list[ReplayDay]:
    """`step` for every risk day from `start` to `end` inclusive, each on the evidence closed before it, from no prior
    state. Pure in its inputs: the same folder gives the same days. `exit_legs` / `cost_bars_15m` as in
    `limits_job.decide_account`: without them the cost ratio is None (BACKLOG 255)."""
    from goldbot.engine.shadow import ShadowBook
    from goldbot.execution.costs import settings_extra_cost_usd, settings_swap
    from goldbot.ops.closed_evidence import ABSENT, record_gap
    from goldbot.ops.cost_imputation import CostImputer
    from goldbot.ops.gates_phase import load_closed_trades
    bounds = bounds_for(settings, acc, accounts)
    freezes = strategy_freezes(models)
    trades, err = load_closed_trades(Path(state_dir))
    gap = record_gap(state_dir, trades, acc.account_id)
    # as the nightly job: incomplete closed trades hold the floors and still cut; the run validates nothing (Run 1)
    missing = (["closed_trades_unreadable"] if err else []) + \
        ([f"{ABSENT}:{gap.state}"] if gap is not None and gap.absent else [])
    if missing:
        bounds = bounds.without_rise()
    book = ShadowBook(state_dir)
    imputer = CostImputer.from_state(Path(state_dir), settings)
    r = settings.risk
    out: list[ReplayDay] = []
    prev: AdaptiveState | None = None
    day = start
    while day <= end:
        if market_closed_day(day):                     # as the nightly job: no decision for a weekend day
            day += timedelta(days=1)
            continue
        as_of = day_start_ns(day)
        demo, problems = demo_evidence(trades, acc.account_id, imputer, freezes, as_of)
        shadow = shadow_evidence(book, freezes, extra_cost_usd=settings_extra_cost_usd(settings),
                                 swap=settings_swap(settings), before_ns=as_of)
        dd = realised_drawdown(trades, acc.account_id, as_of)
        stage = Stage.HALTED if dd >= r.drawdown_stage2 else Stage.SIZE_DOWN if dd >= r.drawdown_stage1 else Stage.NORMAL
        cost = _cost_ratio(settings, acc.account_id, day, trades, imputer, state_dir=Path(state_dir),
                           end=pd.Timestamp(as_of, unit="ns", tz="UTC"), exit_legs=exit_legs,
                           cost_bars_15m=cost_bars_15m)
        ev = None if problems else build_evidence(acc.account_id, as_of, demo=demo, shadow=shadow, freezes=freezes,
                                                  drawdown=dd, stage=stage, cost_ratio_20d=cost.ratio)
        prev, reasons = step(prev, ev, day, bounds, account_id=acc.account_id)
        out.append(ReplayDay(day=day, limits=prev.limits, reasons=reasons, demo_trades=len(demo),
                             shadow_trades=len(shadow), drawdown=dd, problems=tuple([*missing, *problems][:5]),
                             cost_ratio_20d=cost.ratio, cost_ratio_bound=cost.ratio_bound))
        day += timedelta(days=1)
    return out


def _pct(v: float | None) -> str:
    return "off" if v is None else f"{v * 100:.2f}%"


def _ratio(v: float | None) -> str:
    return "-" if v is None else f"{v:.2f}"


def render(days: Sequence[ReplayDay], cost: str = "not given (None: the cost rule inert)") -> list[str]:
    lines = [HEADER.format(cost=cost), "",
             "day         daily   weekly  sup-d   sup-w   min-lot  demo shadow    dd  cost  bound  reasons"]
    for d in days:
        L = d.limits
        why = ",".join(r for r in d.reasons if ":" not in r) or "-"
        if d.problems:
            why += " [" + ",".join(d.problems) + "]"
        lines.append(f"{d.day.isoformat()}  {_pct(L.daily_cap):>6}  {_pct(L.weekly_cap):>6}  "
                     f"{_pct(L.supervisor_daily_cap):>6}  {_pct(L.supervisor_weekly_cap):>6}  "
                     f"{_pct(L.min_lot_risk_cap):>7}  {d.demo_trades:>4} {d.shadow_trades:>6}  {d.drawdown:>5.1%}  "
                     f"{_ratio(d.cost_ratio_20d):>4}  {_ratio(d.cost_ratio_bound):>5}  {why}")
    return lines


def main(argv: list[str] | None = None) -> int:
    from goldbot.config import load_settings
    from goldbot.ops import accounts
    from goldbot.research.model_registry import ModelRegistry
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--account", required=True)
    ap.add_argument("--state", default="state", type=Path)
    ap.add_argument("--models", default="models", type=Path)
    ap.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    ap.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    ap.add_argument("--data-root", type=Path, default=None,
                    help="Parquet store with exit_fills and the labels' bars_15m (the cost/model ratio)")
    a = ap.parse_args(argv)
    settings = load_settings()
    configured = accounts.load_accounts()
    if a.account not in configured:
        ap.error("unknown account (see config/accounts.yaml)")
    legs = label_bars = None
    if a.data_root is not None:
        from goldbot.data.store import Store
        store = Store(a.data_root)
        legs, label_bars = store_exit_legs(store, a.account), store_label_bars(store)
    days = replay(settings, configured[a.account], list(configured.values()), state_dir=a.state,
                  models=ModelRegistry(a.models), start=a.start, end=a.end, exit_legs=legs, cost_bars_15m=label_bars)
    print("\n".join(render(days, f"from {a.data_root}") if a.data_root else render(days)))
    return 0


__all__: list[Any] = ["ReplayDay", "main", "realised_drawdown", "render", "replay"]
