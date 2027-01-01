"""Finding GATE-LOST-RECORD: "The phase gate reads not met while closed-trade evidence is lost, unreadable or unknown",
the stop rule never eases because the losing trade is gone, and neither a recording nor a live unlock passes a gate the
evidence does not meet. Every change here only refuses more: no item, gate or unlock becomes easier."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.ops import accounts as acc_mod
from goldbot.ops import gates_phase
from goldbot.ops.checks.risk import check_phase_gates, check_stop_rule
from goldbot.ops.closed_evidence import evidence_gaps
from goldbot.ops.gates_phase import closed_trade_files, evaluate_gates
from goldbot.ops.ledger import TradeDiff
from tests import test_closed_trades_absent as absent
from tests import test_phase_gates as pg
from tests.live_prereqs import write_prereqs

PAPER, LIVE = "paper_to_tiny_live", "tiny_live_to_full_size"
ACC = "icmarkets-demo"                    # the paper account of test_phase_gates.full_state
MISSING = [TradeDiff(position_id=999, kind="missing", where="closed")]


def _lost(state: Path) -> None:
    absent._reconciled(state, 500, account=ACC)


def _unreadable_line(state: Path) -> None:
    with open(closed_trade_files(state)[0], "a") as fh:
        fh.write('{"torn\n')


def _broker_close_in_no_record(state: Path) -> None:
    absent._reconciled(state, 0, account=ACC, diffs=MISSING)


def _no_aux(state: Path) -> None:
    for f in state.glob("aux.db*"):
        f.unlink()


def _unreadable_aux(state: Path) -> None:
    _no_aux(state)
    (state / "aux.db").write_bytes(b"not a database" * 100)


def _recreated_aux(state: Path) -> None:
    """The file was lost and the next service start made it again: every table, no row."""
    _no_aux(state)
    with Database.open(state, "aux").write():
        pass


GAPS = [_lost, _unreadable_line, _broker_close_in_no_record, _no_aux, _unreadable_aux, _recreated_aux]


@pytest.mark.parametrize("gap", GAPS)
def test_the_paper_and_live_gates_read_not_met_while_closed_trade_evidence_is_missing_or_unknown(tmp_path, gap):
    state, trials = pg.full_state(tmp_path)
    whole = pg.report(state, trials)
    assert all(g.met for g in whole.gates) and whole.errors == []
    gap(state)
    rep = pg.report(state, trials)
    assert [g.met for g in rep.gates] == [True, True, False, False] and rep.errors
    unmet = {g.gate: {i.name for i in g.items if i.required and not i.met} for g in rep.gates}
    assert {"paper_trades", "paper_expectancy", "no_incident", "as_if_real_money", "paper_sharpe", "beats_buy_and_hold",
            "paper_cost_share"} == unmet[PAPER]
    assert {"live_trades", "live_expectancy", "live_drawdown", "brokers_agree", "no_incident"} == unmet[LIVE]
    assert "record incomplete" in pg.evidence(rep, PAPER, "paper_trades")


def test_an_account_that_only_explored_leaves_the_gates_and_the_stop_rule_as_they_were(tmp_path):
    state, trials = pg.full_state(tmp_path)
    absent._explored(state, account="icm-probe")
    absent._reconciled(state, 0, account="icm-probe", diffs=[TradeDiff(position_id=7, kind="missing", where="closed")])
    rep = pg.report(state, trials)
    assert all(g.met for g in rep.gates) and rep.errors == []
    assert check_stop_rule(pg.ctx(state)).status == "ok"


def test_every_item_read_from_the_closed_trades_is_on_the_list_that_a_gap_turns_off(tmp_path):
    """A new paper or live item is either computed from something else or added to RECORD_ITEMS."""
    state, trials = pg.full_state(tmp_path)
    other = {"previous_gate", "paper_days", "live_days", "fills", "chaos_drill"}
    names = {i.name for g in pg.report(state, trials).gates[2:] for i in g.items if i.required}
    assert names - gates_phase.RECORD_ITEMS == other


def _no_record(state: Path) -> None:
    for f in closed_trade_files(state):
        f.unlink()


@pytest.mark.parametrize("gap", [*GAPS, _no_record])
def test_a_stop_rule_breach_stays_a_fail_when_the_losing_trade_vanishes(tmp_path, gap):
    """A breach by one trade; then its evidence goes (the record rewritten without it, or removed) in each way."""
    state, _ = pg.full_state(tmp_path)
    _no_aux(state)                                    # only the count below, of the two trades written here
    good = [pg.trade(0.001, days_ago=5.0, account=ACC)]
    pg.write_trades(state, [*good, pg.trade(-0.2, days_ago=4.0, account=ACC)])
    absent._reconciled(state, 2, account=ACC)
    assert check_stop_rule(pg.ctx(state)).reason.startswith("STOP RULE BREACHED")
    pg.write_trades(state, good)
    gap(state)
    c = check_stop_rule(pg.ctx(state))
    assert c.status == "fail" and "cannot be judged" in c.reason


def test_one_account_the_broker_ledger_never_counted_is_a_gap_though_the_others_were(tmp_path):
    state, _ = pg.full_state(tmp_path)
    trades, err = gates_phase.load_closed_trades(state)
    assert evidence_gaps(state, trades, err) == []
    gaps = evidence_gaps(state, [*trades, pg.trade(0.001, account="icm-probe")], err)
    assert len(gaps) == 1 and "icm-probe" in gaps[0] and "no broker-ledger report" in gaps[0]


def test_a_fresh_install_has_no_gap_and_its_stop_rule_is_ok(tmp_path):
    assert check_stop_rule(pg.ctx(tmp_path)).status == "ok"
    assert evaluate_gates(tmp_path, pg.SETTINGS, pg.NOW, trials_path=tmp_path / "none").errors == []


def test_every_report_names_a_broker_close_that_no_record_holds(tmp_path):
    absent._reconciled(tmp_path, 0, diffs=MISSING)
    out = absent._reports(tmp_path)
    assert out["stop_rule"].startswith("fail: ")
    assert "closed-trade record lost trades or cannot be checked" in out.pop("digest")       # its one line for both
    assert {k: "in no record" in v for k, v in out.items()} == dict.fromkeys(out, True)


def test_health_names_the_unmet_items_of_a_gate_with_lost_evidence(tmp_path):
    state, _ = pg.full_state(tmp_path)
    pg.write_phase(state, {"foundation_to_backtest": pg.PAPER_START, "backtest_to_paper": pg.PAPER_START})
    _lost(state)
    assert "not met" in check_phase_gates(pg.ctx(state)).reason


# ------------------------------------------------------------------------------------------------ recording, unlocking
@pytest.fixture
def phase_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    f = tmp_path / "state" / "phase_state.json"
    f.parent.mkdir()
    monkeypatch.setattr(acc_mod, "PHASE_FILE", f)
    return f


def test_a_gate_is_recorded_only_when_its_items_are_met(phase_file):
    state = phase_file.parent
    with pytest.raises(ValueError, match="not met on the evidence.*shuffle_auc"):
        acc_mod.record_gate("foundation_to_backtest", "checklist done")
    assert not phase_file.exists()
    for name, val in (("shuffle_auc", 0.51), ("asof_violations", 0.0), ("feed_mismatch_share", 0.005)):
        gates_phase.record_evidence(state, name, value=val)
    assert acc_mod.record_gate("foundation_to_backtest", "checklist done")["phase"] == 1


def test_a_gate_that_cannot_be_evaluated_is_not_recorded(phase_file, monkeypatch):
    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk")
    monkeypatch.setattr(gates_phase, "evaluate_gates", broken)
    with pytest.raises(ValueError, match="cannot be evaluated"):
        acc_mod.record_gate("foundation_to_backtest", "x")


@pytest.mark.parametrize("lost", [False, True])
def test_a_paper_gate_recorded_earlier_is_evaluated_again_before_a_live_unlock(tmp_path, monkeypatch, capsys, lost):
    """Recorded on a full record; the record then loses trades: the recorded name no longer unlocks."""
    state, trials = pg.full_state(tmp_path)
    cfg = tmp_path / "accounts.yaml"
    cfg.write_text(acc_mod.ACCOUNTS_FILE.read_text())
    for name, value in (("ACCOUNTS_FILE", cfg), ("PHASE_FILE", state / "phase_state.json"), ("ROOT", tmp_path),
                        ("keyring", None), ("_PLATFORM", "linux")):
        monkeypatch.setattr(acc_mod, name, value)
    write_prereqs(tmp_path)
    monkeypatch.setattr(gates_phase, "report_now", lambda *a: pg.report(state, trials))   # the fixture's own clock
    if lost:
        _lost(state)
    before = cfg.read_text()
    assert acc_mod.unlock_live("icm-live", "ENABLE LIVE icm-live", cfg) is not lost
    if lost:
        assert "recorded but not met on the evidence now" in capsys.readouterr().out
        assert cfg.read_text() == before
    assert PAPER in json.loads((state / "phase_state.json").read_text())["gates_passed"]   # the record is never edited


def test_the_gates_command_and_the_recording_read_one_evaluation(tmp_path, monkeypatch, capsys):
    seen: list[pd.Timestamp] = []
    real = gates_phase.report_now

    def counted(d: Path, s: Any, now: pd.Timestamp) -> Any:
        seen.append(now)
        return real(d, s, now)
    monkeypatch.setattr(gates_phase, "report_now", counted)
    gates_phase.main(["--no-write"], state_dir=tmp_path, settings=pg.SETTINGS, now=pg.NOW)
    monkeypatch.setattr(acc_mod, "PHASE_FILE", tmp_path / "phase_state.json")
    assert acc_mod.gate_unmet(PAPER) and len(seen) == 2
