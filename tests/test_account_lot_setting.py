"""The per-account XAUUSD lot setting (ADR 0125 section 4a; security review of the DR carrier 2026-12-16, findings 1-5):
"one adjustable per-account setting, default 0.01", a whole number of 0.01 steps up to a hard ceiling, 0.01 only off
demo, and never a lot the broker's minimum cannot match without someone being told: the RiskGate refuses every minimum-
lot entry at any other lot, so a mismatch would silently stop the box-learn-v1 rows."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.engine import exploration, level_lot
from goldbot.ops import accounts as acc_mod
from goldbot.ops import entry_silence as es
from goldbot.ops import health
from goldbot.ops.entry_silence import AccountSupply, ArmSupply
from goldbot.ops.health import HealthContext
from tests.test_box_level_break import _engine_arm
from tests.test_exploration_engine import _engine
from tests.test_load_demotion import _bxl_cfg

ACC = "icm-probe"
NOW = pd.Timestamp("2026-12-16 10:30", tz="UTC")


def _account(lot: Any, **kw: Any) -> acc_mod.Account:
    base = acc_mod.load_accounts(logins=False)[ACC]
    return acc_mod.Account.model_validate({**base.model_dump(), **kw, "lot": lot})


@pytest.mark.parametrize("bad", [1e-12, True, float("inf"), float("nan"), 1e9, "0.02", 0.11, 0.015, 0.0, None])
def test_a_lot_that_is_not_a_plain_number_of_steps_inside_the_ceiling_is_refused(bad: Any) -> None:
    with pytest.raises(ValidationError):
        _account(bad)


@pytest.mark.parametrize("typed, lot", [(0.0100000001, 0.01), (0.01, 0.01), (0.07, 0.07), (0.1, 0.1)])
def test_an_accepted_lot_is_snapped_to_the_step_it_stands_for(typed: float, lot: float) -> None:
    assert _account(typed).lot == lot


def test_an_account_that_is_not_demo_trades_0_01_only() -> None:
    """The owner raises a real-money lot, never an edit of the file."""
    listed = acc_mod.load_accounts(logins=False)
    for acc in (a for a in listed.values() if a.mode != "demo"):
        assert acc.lot == 0.01
        with pytest.raises(ValidationError, match="real-money"):
            acc_mod.Account.model_validate({**acc.model_dump(), "lot": 0.02})
    assert any(a.mode != "demo" for a in listed.values()), "no non-demo account: the test is vacuous"


# ---------------------------------------------------------------------------------------------- the engine's start
def _lot_rows(eng: Any) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if str(d.get("action")).startswith("exploration_lot_")]


def _start(tmp_path: Path, arms: list[Any], lot: float, **kw: Any) -> Any:
    eng, _ = _engine(tmp_path, arms, caps={a.arm_id: 100.0 for a in arms}, **kw)
    eng.decisions.clear()
    eng.cfg = eng.cfg.model_copy(update={"lot": lot})
    assert eng.exploration is not None
    level_lot.check_start(eng, eng.exploration)
    return eng


def test_the_engine_says_at_its_start_that_a_lot_off_the_brokers_minimum_refuses_every_bxl_entry(tmp_path: Path,
                                                                                                caplog: Any) -> None:
    eng = _start(tmp_path, [_engine_arm("BXL15")], 0.02)
    [row] = _lot_rows(eng)
    assert row["action"] == level_lot.REFUSED and row["arms"] == ["BXL15"]
    assert (row["lot"], row["volume_min"]) == (0.02, 0.01)
    assert any("0.02" in r.message and r.levelname == "ERROR" for r in caplog.records)


def test_a_matching_lot_or_a_book_with_no_sending_level_arm_says_nothing(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert not _lot_rows(_start(tmp_path / "a", [_engine_arm("BXL15")], 0.01))
    twin = _engine_arm("BXLC15", "box_level_control", control="replay:BXL15")
    assert not _lot_rows(_start(tmp_path / "b", [twin], 0.02))


def test_a_broker_that_cannot_say_its_minimum_is_journalled_unchecked_and_never_stops_the_start(tmp_path: Path,
                                                                                               monkeypatch: Any) -> None:
    eng, _ = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    eng.decisions.clear()

    def down(symbol: str) -> Any:
        raise ConnectionError("no terminal")

    monkeypatch.setattr(eng.broker, "symbol_info", down)
    level_lot.check_start(eng, eng.exploration)                  # type: ignore[arg-type]
    [row] = _lot_rows(eng)
    assert row["action"] == level_lot.UNCHECKED


def test_the_exploration_start_runs_the_lot_check(tmp_path: Path, monkeypatch: Any) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(level_lot, "check_start", lambda eng, ex: seen.append(ex))
    eng, _ = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    assert seen == [eng.exploration]


# ---------------------------------------------------------------------------------------------- health
def _arm_load(tmp_path: Path, lot: float | None, volume_min: float | None) -> health.Check:
    import json
    terms = None if volume_min is None else {"volume_min": volume_min}
    (tmp_path / f"engine_{ACC}.json").write_text(json.dumps({"ts": NOW.timestamp(), "lot_terms": terms}))
    view = {ACC: AccountSupply(broker="icm", arms={"BXL15": ArmSupply(kind="edge")}, would_run=1, level_lot=lot)}
    c = health.check_arm_load(HealthContext(state_dir=tmp_path, now=NOW, get_secret=lambda k: None,
                                            entry_supply=lambda: view), ACC)
    assert c is not None
    return c


def test_health_warns_when_the_account_lot_is_not_the_brokers_minimum(tmp_path: Path) -> None:
    c = _arm_load(tmp_path, 0.02, 0.01)
    assert c.status == "warn" and "lot 0.02" in c.reason and "0.01" in c.reason and health._alerting(c.name, c.status)


@pytest.mark.parametrize("lot, volume_min", [(0.01, 0.01), (None, 0.01), (0.02, None)])
def test_health_is_quiet_on_a_match_with_no_sending_level_arm_or_with_unknown_terms(tmp_path: Path, lot: float | None,
                                                                                   volume_min: float | None) -> None:
    assert _arm_load(tmp_path, lot, volume_min).status == "ok"


@pytest.mark.parametrize("sending", [True, False])
def test_the_supply_view_carries_the_lot_of_an_account_with_sending_level_arms_only(monkeypatch: pytest.MonkeyPatch,
                                                                                    sending: bool) -> None:
    """Shipped, the box-learn arms are replay_only (quant M1, 2026-12-17): no order is sized, so no lot is judged."""
    accs, tfs = acc_mod.load_accounts(logins=False), ["15m", "1h", "4h"]
    if sending:
        cfg = _bxl_cfg(accs[ACC])
        monkeypatch.setattr(exploration, "config_for", lambda acc: cfg)
    probe = es.supply_for(accs[ACC], tfs)
    assert probe is not None and probe.level_lot == (accs[ACC].lot if sending else None)
    if not sending:
        demo = es.supply_for(accs["icm-demo"], tfs)
        assert demo is None or demo.level_lot is None


# ---------------------------------------------------------------------------------------------- refused windows
def _refused_windows(tmp_path: Path, closes: int, tf: str = "15m", state_age_s: float = 0.0) -> health.Check:
    import json
    row = {"since": "2026-12-14T00:00:00+00:00", "last": "2026-12-15T00:00:00+00:00", "closes": closes, "tf": tf,
           "reason": "history_gap"}
    (tmp_path / f"engine_{ACC}.json").write_text(json.dumps({"ts": NOW.timestamp() - state_age_s,
                                                             "level_window_refused": {"BXL15": row}}))
    view = {ACC: AccountSupply(broker="icm", arms={"BXL15": ArmSupply(kind="edge")}, would_run=1)}
    c = health.check_arm_load(HealthContext(state_dir=tmp_path, now=NOW, get_secret=lambda k: None,
                                            entry_supply=lambda: view), ACC)
    assert c is not None
    return c


@pytest.mark.parametrize("closes, tf", [(96, "15m"), (24, "1h"), (6, "4h")])
def test_a_level_arm_with_24_hours_of_closes_refused_in_a_row_warns_and_is_told(tmp_path: Path, closes: int,
                                                                                tf: str) -> None:
    c = _refused_windows(tmp_path, closes, tf)
    assert c.status == "warn" and "BXL15" in c.reason and "history_gap" in c.reason and health._alerting(c.name, c.status)
    assert _refused_windows(tmp_path, closes - 1, tf).status == "ok"        # counted in closes: a weekend is no streak


def test_a_refused_window_streak_left_by_an_engine_that_no_longer_runs_is_quiet(tmp_path: Path) -> None:
    """The boxes are reclaimed: a state file nobody writes says nothing about today (the engine check owns that)."""
    assert _refused_windows(tmp_path, 500, state_age_s=2 * 86_400).status == "ok"
