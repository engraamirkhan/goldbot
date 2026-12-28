"""Finding TIER1-NON-USD-BOOKS: "It closes when no non-gold book is configured on any account".

ADR 0125 section 2: "ADR 0074 (multi-instrument engine symbol books): gold only", section 1: "One instrument (XAUUSD)".
Gold is the instrument the registry calls XAUUSD under any broker's name for it (XAUUSD+, XAUUSD247), never another
metal nor a gold cross (XAUEUR is in the registry's `gold` correlation group and is still another book).

The books are off the accounts, not out of the engine: a position still open in a former book's magic range must keep
its exits ("exits are never gated"), which needs the account's `instrument_magic_index` to stay.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import ROOT, load_yaml
from goldbot.engine import Engine, EngineConfig, books
from goldbot.engine.books import book_dir
from goldbot.engine.magic import EXPLORATION_OFFSET
from goldbot.engine.store import JsonEngineStore, OpenTrade, OrdersSnapshot
from goldbot.execution.broker import Position
from goldbot.execution.paper import PaperBroker
from goldbot.instruments import GOLD, arm_instrument, instrument_magic_base, registry
from goldbot.ops import accounts
from goldbot.ops.services import engine as svc
from goldbot.research.arms import load_arms

T0 = pd.Timestamp("2025-03-05 10:00", tz="UTC")            # a Wednesday
# icm-probe's list until 2026-12-28; its orders carry magics 3_050_100 .. 3_051_799
FORMER_ICM = ("XAGUSD", "XAUEUR", "US500", "USTEC", "DE40", "UK100", "EURUSD", "USDJPY", "GBPUSD", "AUDUSD", "USDCAD",
              "USDCHF", "NZDUSD", "XTIUSD")


def _non_gold(acc: accounts.Account) -> list[str]:
    """Every name on the account that opens a book or a record of something other than XAUUSD; a symbol its broker
    does not map in the registry counts as not gold (fail closed)."""
    reg = registry()

    def gold(symbol: str) -> bool:
        spec = reg.resolve(symbol, acc.broker) or reg.resolve(symbol)
        return spec is not None and spec.key == GOLD
    return [n for n in (acc.symbol, *acc.observe_symbols, *acc.instruments) if not gold(n)]


def _shipped() -> dict[str, accounts.Account]:
    return accounts.load_accounts(ROOT / "config" / "accounts.yaml", logins=False)


def test_no_account_enabled_or_not_is_configured_with_a_non_gold_book() -> None:
    accs = _shipped()
    listed = load_yaml(ROOT / "config" / "accounts.yaml")["accounts"]
    assert set(accs) == set(listed)                 # none dropped at load, so none escapes the check
    assert {a: _non_gold(acc) for a, acc in accs.items() if _non_gold(acc)} == {}
    assert {a: svc.account_instruments(acc) for a, acc in accs.items() if svc.account_instruments(acc)} == {}


def test_no_account_registers_an_arm_on_a_non_gold_instrument() -> None:
    spec = {a.id: a for a in load_arms(ROOT / "config" / "exploration_arms.yaml")}
    for name, acc in _shipped().items():
        for arm in acc.exploration.arms:
            assert arm_instrument(spec[arm].params) == GOLD, (name, arm)


@pytest.mark.parametrize("change", [{"instruments": ("EURGBP",)}, {"instruments": ("XAUEUR",)}, {"symbol": "DE40"},
                                    {"symbol": "NOPE"}, {"observe_symbols": ("XAUUSD247", "XAGUSD")}])
def test_the_check_names_a_cross_an_index_a_gold_cross_and_an_unknown_symbol(change: dict[str, Any]) -> None:
    acc = _shipped()["vantage-247"]
    assert _non_gold(acc) == []                     # XAUUSD247 is gold
    assert len(_non_gold(acc.model_copy(update=change))) == 1


def test_an_empty_list_leaves_every_gold_magic_as_it_was() -> None:
    assert {a: svc.account_magic_bases(acc) for a, acc in _shipped().items()} == {
        "icm-demo": (260100,), "icm-probe": (260500,), "vantage-demo": (260200,), "icm-depth": (260600,),
        "vantage-247": (260700,), "vantage-live-obs": (260800,), "icm-live": (260300,), "vantage-live": (260400,)}


def _held(key: str) -> tuple[accounts.Account, PaperBroker, str]:
    """icm-probe as shipped, its broker holding one position of the former book `key`."""
    acc = _shipped()["icm-probe"]
    spec = registry().get(key)
    sym = spec.broker_symbols[acc.broker]
    assert acc.instrument_magic_index is not None, "without its magic index no former position gets its exits"
    pb = PaperBroker()
    pb._positions[7] = Position(position_id=7, symbol=sym, side=1, lots=0.1, open_price=100.0, sl=99.0, tp=None,
                                magic=instrument_magic_base(acc.instrument_magic_index, spec) + EXPLORATION_OFFSET,
                                comment="", open_time_utc=T0, profit=0.0)
    return acc, pb, sym


@pytest.mark.parametrize("key", FORMER_ICM)
def test_a_position_left_open_in_a_former_icm_probe_book_keeps_its_exits(key: str) -> None:
    acc, pb, _ = _held(key)
    [book] = svc.instrument_books(acc, pb, None)
    assert (book.key, book.blocked, book.exploration_config) == (key, books.WIND_DOWN, None)
    assert book.magic_base in svc.account_managed_bases(acc)       # the bridge still lets the engine move its stop


def test_the_stored_trade_of_a_former_book_is_loaded_again_with_its_stop_when_the_broker_still_holds_it(
        tmp_path: Path) -> None:
    acc, pb, sym = _held("XTIUSD")
    folder = book_dir(tmp_path, acc.account_id)
    folder.mkdir(parents=True)
    trade = OpenTrade(position_id=7, agent_id="S0-XTIUSD", side=1, lots=0.1, entry_bar_ts=T0, max_bars=10, sl=99.5)
    JsonEngineStore(folder, registry().get("XTIUSD").store_symbol).save_orders(
        OrdersSnapshot(sent={}, open={7: trade}, closing=[], records_lost=[]))
    eng = Engine(EngineConfig(account_id=acc.account_id, broker_name=acc.broker, mode="demo",
                              magic_base=acc.magic_base, state_dir=str(tmp_path),
                              instruments=svc.instrument_books(acc, pb, None)), pb, [], {})
    kept = eng.books[sym].__dict__["open"]
    assert set(kept) == {7} and kept[7].agent_id == "S0-XTIUSD" and kept[7].sl == 99.5
