"""The demo learning class's ledger read in the engine (goldbot/engine/exploration_learning.py) for an rl-v1 row
(prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md, quant C1 (c)): `<ARM>RL` rows share one id on every
variant account, so their learning read (loss cap, 300-fill read) is per serving account, never the host's."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.db import Database
from goldbot.engine import exploration
from goldbot.engine.exploration import ExplorationRecord
from tests import test_exploration_demo_limits as tl
from tests.test_exploration_demo_limits import (  # noqa: F401 - autouse: K rows, rules, stop loss
    _registry,
    _rules,
)
from tests.test_exploration_engine import CLOSE, _at


def _fill(state: Path, cid: str, account: str, pnl: float, arm_id: str = "L1") -> None:
    sent = pd.Timestamp("2025-03-03 10:00", tz="UTC")
    rec = ExplorationRecord(
        client_order_id=cid, account_id=account, arm_id=arm_id, family="x", tf="15m", side=1, lots=0.01,
        signal_utc=sent, sent_utc=sent, atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=2400.0,
        stop_loss=2.0, cost=0.5, exit_utc=sent + pd.Timedelta(minutes=30), exit_price=2399.0, exit_reason="stop",
        pnl=pnl)
    with Database.open(state, "aux").write() as conn:
        exploration.LEDGER.upsert(conn, rec)


def _rl(arm: exploration.Arm) -> exploration.Arm:
    """The test's learning arm as an rl-v1 row of base B1 (the flag the read keys on; not a loadable RL_ROW)."""
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"rl_policy": True, "base_arm": "B1"})})


def _base(arm: exploration.Arm) -> exploration.Arm:
    """B1: the RL row's base, the same rule body as a strategy row."""
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"id": "B1", "role": "strategy",
                                                                       "learning": None})})


def test_rl_row_learning_read_is_its_own_account(tmp_path: Path) -> None:
    """Another account of the host (icm-demo, the same aux.db) has lost past the cap on the shared id: an ordinary
    learning arm reads the host and stops at its cap; the RL row reads only its serving account's (icm-probe) fills."""
    host = tmp_path / "host"
    host.mkdir()
    _fill(host, "p1", "icm-probe", -12.0)
    _fill(host, "d1", "icm-demo", -50.0)
    eng, pb = tl._engine(host, [tl._learning(loss_cap=40.0), tl._control()])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration is not None and eng.exploration.learning_loss["L1"] == 62.0
    assert "L1" not in tl._arms_sent(eng)
    own = tmp_path / "own"
    own.mkdir()
    _fill(own, "p1", "icm-probe", -12.0)
    _fill(own, "d1", "icm-demo", -50.0)
    eng, pb = tl._engine(own, [_rl(tl._learning(loss_cap=40.0)), _base(tl._learning()), tl._control()])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration is not None and eng.exploration.learning_loss["L1"] == 12.0
