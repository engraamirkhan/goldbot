"""Swap in the exploration fill ledger (RL plan item B2): the swap the broker booked on a position's deals is persisted on
its closed `exploration_trades` row (`ExplorationRecord.swap`, account currency, broker sign), read the same way as
its commission (`closed_record.exit_deals` -> `deals.exit_summary`). A deal history that does not report swap leaves
the field NULL, never 0: the RL reward (research/rl_reward.py) flags a missing swap instead of reading it as free."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import closed_record, exploration
from goldbot.engine.store import OpenTrade

ENTRY = pd.Timestamp("2025-03-04 20:00", tz="UTC")       # Tuesday evening: held through the 22:00 UTC rollover
EXIT = pd.Timestamp("2025-03-05 09:30", tz="UTC")
PID = 4242


def _deals(*, swap: float | None, with_column: bool = True) -> pd.DataFrame:
    """An MT5 deal history of one position: in (entry 0) and out at the stop (entry 1, reason 4)."""
    rows: list[dict[str, Any]] = [
        {"position_id": PID, "ts_utc": ENTRY, "entry": 0, "reason": 0, "volume": 0.01, "price": 2900.0,
         "profit": 0.0, "commission": -0.035, "fee": 0.0, "swap": 0.0 if swap is not None else None},
        {"position_id": PID, "ts_utc": EXIT, "entry": 1, "reason": 4, "volume": 0.01, "price": 2895.0,
         "profit": -5.0, "commission": -0.035, "fee": 0.0, "swap": swap}]
    d = pd.DataFrame(rows)
    return d if with_column else d.drop(columns=["swap"])


def _close(tmp_path: Path, deals: pd.DataFrame) -> exploration.ExplorationRecord:
    """`exploration.record_close` on a position whose broker deal history is `deals`, through the engine's real deal
    read (`closed_record.exit_deals`)."""
    eng: Any = SimpleNamespace(cfg=SimpleNamespace(account_id="icm-demo", state_dir=str(tmp_path)), exploration=None,
                               _recorded=set(), _read_deals=lambda since: deals, _contract_size=lambda: 100.0,
                               _log_exit_fill=lambda *a, **k: None)
    eng._exit_deals = lambda pid, tr: closed_record.exit_deals(eng, pid, tr)
    tr = OpenTrade(position_id=PID, agent_id=exploration.PREFIX + "a", side=1, lots=0.01, entry_bar_ts=ENTRY,
                   max_bars=96, sl=2895.0, initial_sl=2895.0, open_price=2900.0, opened_utc=ENTRY,
                   client_order_id="exabcde-1741118400-12345678")
    assert exploration.record_close(eng, PID, tr, "stop", 2895.0, EXIT)
    [row] = exploration.trades(str(tmp_path), "icm-demo")
    return row


def test_the_swap_booked_on_a_position_held_overnight_is_persisted_on_its_ledger_row(tmp_path):
    row = _close(tmp_path, _deals(swap=-0.42))
    assert row.swap == pytest.approx(-0.42)                    # broker sign, account currency
    assert row.commission == pytest.approx(0.07)               # read the same way, beside it
    assert row.pnl == pytest.approx(-5.0 - 0.07 - 0.42)


def test_a_deal_history_without_a_swap_column_leaves_the_swap_null_not_zero(tmp_path):
    row = _close(tmp_path, _deals(swap=None, with_column=False))
    assert row.swap is None
    assert row.commission == pytest.approx(0.07)


def test_a_swap_the_broker_reports_as_unknown_on_every_deal_stays_null(tmp_path):
    row = _close(tmp_path, _deals(swap=None))
    assert row.swap is None


def test_a_reported_zero_swap_is_kept_as_zero_not_null(tmp_path):
    """A position closed before the rollover: the broker reports 0, which is a measured 0, not a missing one."""
    row = _close(tmp_path, _deals(swap=0.0))
    assert row.swap == 0.0
