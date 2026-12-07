"""goldbot.ops.deploy_check: the per-account rule-4 block goldbot-deploy-all prints 10 minutes after a deploy."""
from __future__ import annotations

import json
import os
from pathlib import Path

from goldbot.ops import deploy_check as dc

SINCE = 1_765_000_800.0            # a 15m close (divisible by 900)
NOW = SINCE + 600                  # the 10-minute check


def _state(tmp: Path, a: str = "icm-probe", *, started: float = SINCE + 20, passes: int = 40, beat: float = NOW - 5,
           phase: str = "loop", engine_ts: float = NOW - 3, **engine: object) -> Path:
    st = tmp / "state"
    st.mkdir(exist_ok=True)
    (st / f"heartbeat_engine-{a}.json").write_text(json.dumps(
        {"ts": beat, "started": started, "passes": passes, "phase": phase}))
    (st / f"engine_{a}.json").write_text(json.dumps({"ts": engine_ts, "open_positions": 2, "positions_unreadable": 0,
                                                      "unconfirmed_orders": {"count": 0, "oldest_age_s": None,
                                                                             "oldest_utc": None, "symbol": "XAUUSD"},
                                                      **engine}))
    return st


def _decision_part(tmp: Path, a: str, mtime: float) -> Path:
    d = tmp / "data" / "decisions" / f"source={a}" / "symbol=XAUUSD" / "year=2025" / "month=12"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"part-{int(mtime)}.parquet"
    p.write_bytes(b"x")
    os.utime(p, (mtime, mtime))
    return p


def _checks(a: str = "icm-probe", **status: str) -> list[dict]:
    base = {f"bridge:{a}": "ok", f"bridge_compat:{a}": "ok", f"entry_status:{a}": "ok", f"stop_coverage:{a}": "ok"}
    base.update({k.replace("__", ":"): v for k, v in status.items()})
    return [{"name": n, "status": s, "reason": "OPEN: entries allowed" if n.startswith("entry") else "r"}
            for n, s in base.items()]


def _one(tmp: Path, checks: list[dict] | None = None, now: float = NOW, a: str = "icm-probe") -> dc.AccountResult:
    return dc.rule4(checks if checks is not None else _checks(a), tmp / "state", tmp / "data", [a], SINCE, now)[0]


def test_a_healthy_account_passes_every_item(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    r = _one(tmp_path)
    assert [i.name for i in r.items] == list(dc.ITEMS)
    assert r.verdict == "PASS", r
    assert dc.exit_code([r]) == 0
    text = dc.render([r], SINCE, NOW)
    assert "icm-probe: PASS" in text and "restarted by the deploy" in text and "OPEN" in text


def test_an_empty_unconfirmed_summary_is_not_an_unconfirmed_order(tmp_path):
    """engine/unconfirmed.py summary() always writes a dict; {"count": 0, ...} is truthy but means none."""
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    pos = dict((i.name, i) for i in _one(tmp_path).items)["positions"]
    assert pos.status == "ok", pos


def test_a_positive_unconfirmed_count_fails_positions(tmp_path):
    _state(tmp_path, unconfirmed_orders={"count": 2, "oldest_age_s": 40.0, "oldest_utc": "x", "symbol": "XAUUSD"})
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    pos = dict((i.name, i) for i in _one(tmp_path).items)["positions"]
    assert pos.status == "fail" and "2 unconfirmed orders" in pos.detail


def test_an_unreadable_unconfirmed_summary_fails_closed(tmp_path):
    _state(tmp_path, unconfirmed_orders={"count": "many"})
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    pos = dict((i.name, i) for i in _one(tmp_path).items)["positions"]
    assert pos.status == "fail" and "unreadable" in pos.detail


def test_no_decision_close_yet_is_pending_not_a_fault(tmp_path):
    _state(tmp_path)
    r = dc.rule4(_checks(), tmp_path / "state", tmp_path / "data", ["icm-probe"], SINCE + 60, SINCE + 660)[0]
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "wait" and "first decision close" in dec.detail
    assert r.verdict == "PENDING" and dc.exit_code([r]) == 3


def test_no_decisions_after_a_close_has_passed_fails(tmp_path):
    _state(tmp_path, beat=SINCE + 1195, engine_ts=SINCE + 1195)
    _decision_part(tmp_path, "icm-probe", SINCE - 60)           # an old part only: written before the deploy
    r = _one(tmp_path, now=SINCE + 1200)
    assert dict((i.name, i) for i in r.items)["decisions"].status == "fail"
    assert r.verdict == "FAIL" and dc.exit_code([r]) == 1


def test_a_closed_market_waits_for_decisions(tmp_path):
    _state(tmp_path, market_closed=True, beat=SINCE + 1195, engine_ts=SINCE + 1195)
    r = _one(tmp_path, now=SINCE + 1200)
    assert dict((i.name, i) for i in r.items)["decisions"].status == "wait"


def test_an_engine_without_a_completed_pass_fails(tmp_path):
    _state(tmp_path, passes=0, phase="starting")
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    r = _one(tmp_path)
    assert dict((i.name, i) for i in r.items)["pass"].status == "fail" and r.verdict == "FAIL"


def test_a_silent_loop_fails(tmp_path):
    _state(tmp_path, beat=NOW - 400)
    r = _one(tmp_path)
    p = dict((i.name, i) for i in r.items)["pass"]
    assert p.status == "fail" and "silent" in p.detail


def test_a_failing_bridge_entry_status_or_stop_coverage_fails_its_item(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    r = _one(tmp_path, _checks(**{"bridge__icm-probe": "fail", "entry_status__icm-probe": "fail",
                                  "stop_coverage__icm-probe": "fail"}))
    items = dict((i.name, i.status) for i in r.items)
    assert items["bridge"] == items["entry"] == items["positions"] == "fail"


def test_positions_need_an_engine_state_written_after_the_deploy(tmp_path):
    _state(tmp_path, engine_ts=SINCE - 30)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    pos = dict((i.name, i) for i in _one(tmp_path).items)["positions"]
    assert pos.status == "fail" and "not written since the deploy" in pos.detail


def test_unreadable_broker_positions_fail_positions(tmp_path):
    _state(tmp_path, positions_unreadable=3)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    assert dict((i.name, i.status) for i in _one(tmp_path).items)["positions"] == "fail"


def test_a_missing_engine_fails_every_engine_item_and_no_account_is_a_fail(tmp_path):
    (tmp_path / "state").mkdir()
    r = _one(tmp_path, a="vantage-demo")
    assert r.verdict == "FAIL"
    assert dc.exit_code([]) == 1


def test_an_account_without_a_bridge_check_is_not_failed_for_it(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    checks = [c for c in _checks() if not c["name"].startswith("bridge")]
    assert dict((i.name, i.status) for i in _one(tmp_path, checks).items)["bridge"] == "ok"
