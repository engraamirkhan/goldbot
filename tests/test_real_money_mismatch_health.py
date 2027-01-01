"""Finding ADR0106-REAL-MONEY-MISMATCH-HEALTH: an engine that had to start wound down because the owner's real-money limits
(ADR 0106) were missing FAILs health by name and is told on Telegram. Every state file read here is written by the
real engine service (`run_engine` against a stand-in terminal), so a reason renamed on one side breaks the test."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.execution import bridge as bridge_mod
from goldbot.execution.paper import PaperBroker
from goldbot.ops import accounts, health
from goldbot.ops import run as run_mod
from goldbot.ops.health import AccountRef, HealthReport
from goldbot.ops.services import engine as engine_service
from tests.test_engine_watchdog import ACC
from tests.test_health import make_ctx

LIVE = ACC.model_copy(update={"account_id": "icm-live", "mode": "live"})
NAME = "real_money_mismatch:icm-live"


class _StopLoop(Exception):
    pass


def _start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, lose_the_limits: bool) -> dict[str, Any]:
    """The state file `run_engine` writes for a live account whose limits path lost (or kept) the real-money flag."""
    monkeypatch.chdir(tmp_path)
    phase = tmp_path / "state" / "phase_state.json"
    phase.parent.mkdir()
    phase.write_text(json.dumps({"phase": 3, "gates_passed": list(accounts.GATES[:3])}))
    monkeypatch.setattr(accounts, "PHASE_FILE", phase)
    monkeypatch.setattr(accounts, "load_accounts", lambda path=None, **k: {LIVE.account_id: LIVE})
    monkeypatch.setattr(accounts, "bridge_endpoint", lambda aid: ("http://127.0.0.1:1", "t"))
    monkeypatch.setattr(accounts, "verify_terminal_account", lambda acc, info: None)
    monkeypatch.setattr(engine_service, "approval_ids_problem", lambda aid: None)
    monkeypatch.setattr(bridge_mod, "RemoteBroker", lambda *a, **k: PaperBroker(symbol=LIVE.symbol))
    monkeypatch.setattr(run_mod, "paper_stand_in", lambda broker: False)        # it stands for the real terminal
    real = engine_service.engine_limits
    if lose_the_limits:
        monkeypatch.setattr(run_mod, "engine_limits",
                            lambda *a, **k: real(*a, **k).model_copy(update={"real_money": False}))
    passes = {"n": 0}

    def sleep(_s: float) -> None:
        passes["n"] += 1
        if passes["n"] >= 3:
            raise _StopLoop
    monkeypatch.setattr(run_mod.time, "sleep", sleep)
    with pytest.raises(_StopLoop):
        run_mod.run_engine(LIVE.account_id)
    out: dict[str, Any] = json.loads((phase.parent / f"engine_{LIVE.account_id}.json").read_text())
    return out


def _report(tmp_path: Path) -> HealthReport:
    return health.run_checks(make_ctx(tmp_path / "state", now=pd.Timestamp.now("UTC"),
                                      accounts=[AccountRef(account_id=LIVE.account_id, live=True)]))


def test_an_engine_started_without_the_real_money_limits_fails_health_by_name_and_alerts(tmp_path, monkeypatch):
    state = _start(tmp_path, monkeypatch, lose_the_limits=True)
    assert "account_disabled" in state["entry_blocks"]                          # entries refused; exits are not gated
    report = _report(tmp_path)
    [check] = [c for c in report.checks if c.name == NAME]
    assert check.status == "fail" and "ADR 0106" in check.reason and "entries refused, exits run" in check.reason
    text = health.alert_text({}, report)
    assert text is not None and f"FAIL {NAME}" in text


def test_a_live_engine_with_its_limits_in_force_raises_nothing(tmp_path, monkeypatch):
    state = _start(tmp_path, monkeypatch, lose_the_limits=False)
    assert "account_disabled" not in state["entry_blocks"]
    assert NAME not in {c.name for c in _report(tmp_path).checks}


def test_an_account_wound_down_because_it_is_switched_off_is_not_called_a_mismatch(tmp_path):
    (tmp_path / "engine_icm-live.json").write_text(json.dumps({"wind_down": "account_disabled"}))
    assert health.check_real_money_mismatch(make_ctx(tmp_path), "icm-live") is None
