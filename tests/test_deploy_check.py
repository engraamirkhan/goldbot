"""goldbot.ops.deploy_check: the per-account rule-4 block goldbot-deploy-all prints 10 minutes after a deploy."""
from __future__ import annotations

import json
import os
from pathlib import Path

from goldbot.config import DeployCheckSettings
from goldbot.ops import deploy_check as dc

SINCE = 1_796_738_400.0            # Tue 2026-12-08 14:00 UTC: a 15m close (divisible by 900), gold open, far from the break
NOW = SINCE + 600                  # the 10-minute check
# the engine's published session table (engine_<account>.json "sessions"): IC Markets / Vantage gold, static rule on NY+7
NY7 = {"server_tz": "NY+7", "source": "static", "note": "", "covers_from": None, "covers_until": None,
       "broker_windows": None}
EVENING = 1_796_766_026.0          # Tue 2026-12-08 21:40:26 UTC: the 2026-12-08 box deploy (break 21:59-23:02 UTC)


def _state(tmp: Path, a: str = "icm-probe", *, started: float = SINCE + 20, passes: int = 40, beat: float = NOW - 5,
           phase: str = "loop", engine_ts: float = NOW - 3, sessions: object = NY7, **engine: object) -> Path:
    st = tmp / "state"
    st.mkdir(exist_ok=True)
    (st / f"heartbeat_engine-{a}.json").write_text(json.dumps(
        {"ts": beat, "started": started, "passes": passes, "phase": phase}))
    (st / f"engine_{a}.json").write_text(json.dumps({"ts": engine_ts, "open_positions": 2, "positions_unreadable": 0,
                                                      "unconfirmed_orders": {"count": 0, "oldest_age_s": None,
                                                                             "oldest_utc": None, "symbol": "XAUUSD"},
                                                      "sessions": sessions, **engine}))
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


def _evening(tmp: Path, now: float, a: str = "icm-demo", quiet: DeployCheckSettings | None = None) -> dc.AccountResult:
    """The 2026-12-08 21:40 box deploy on a gold-only account: engine running, no decision part since the deploy."""
    _state(tmp, a, started=EVENING - 86_400, beat=now - 5, engine_ts=now - 3)
    _decision_part(tmp, a, EVENING - 2400)                     # its last part: 21:00 UTC, before the deploy
    return dc.rule4(_checks(a), tmp / "state", tmp / "data", [a], EVENING, now, quiet)[0]


def test_a_decisions_gap_in_the_pre_close_quiet_window_is_pending_not_a_fault(tmp_path):
    """2026-12-08: the 21:45 close passed with no part on icm-demo / vantage-demo, which journal nothing from about an
    hour before the daily break (21:59 UTC on NY+7 in winter) until after the reopen (23:02): a wait, not a FAIL."""
    r = _evening(tmp_path, EVENING + 900)                      # 21:55:26, the rule-4 check of that night
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "wait", dec
    assert "quiet window" in dec.detail and "21:59" in dec.detail and "23:02" in dec.detail, dec.detail
    assert "00:15" in dec.detail, dec.detail                    # the first close an hour after the reopen
    assert r.verdict == "PENDING" and dc.exit_code([r]) == 3
    assert r.recheck_at == 1_796_775_300.0 + dc.CLOSE_GRACE_S   # 00:15 + the flush grace


def test_after_the_quiet_window_a_silent_engine_fails_again(tmp_path):
    r = _evening(tmp_path, 1_796_775_300.0 + 300)               # 00:20: the 00:15 close is outside the window
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "fail" and "00:15:00 close passed" in dec.detail, dec
    assert r.verdict == "FAIL"


def test_a_part_after_the_reopen_passes_the_evening_deploy(tmp_path):
    _decision_part(tmp_path, "icm-demo", 1_796_774_100.0)       # 23:55
    r = _evening(tmp_path, 1_796_775_300.0 + 300)
    assert dict((i.name, i.status) for i in r.items)["decisions"] == "ok"


def test_a_deploy_just_after_the_reopen_waits_for_the_first_close_an_hour_later(tmp_path):
    since = 1_796_771_400.0                                     # Tue 2026-12-08 23:10 UTC, the break ended 23:02
    _state(tmp_path, "icm-demo", started=since - 86_400, beat=since + 895, engine_ts=since + 897)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], since, since + 900)[0]
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "wait" and "reopened at 23:02:00" in dec.detail and "00:15:00 close" in dec.detail, dec


def test_the_quiet_window_follows_the_server_clock_across_dst(tmp_path):
    """NY+7 is UTC+3 in the northern summer: the break starts 20:59 UTC, so a 20:40 deploy's 20:45 close is quiet."""
    since = 1_781_037_600.0                                     # Tue 2026-06-09 20:40 UTC
    _state(tmp_path, "icm-demo", started=since - 86_400, beat=since + 895, engine_ts=since + 897)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], since, since + 900)[0]
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "wait" and "20:59" in dec.detail, dec


def test_the_quiet_margins_are_the_settings(tmp_path):
    """With no pre-close margin the 21:45 close is an open-market close like any other: FAIL (fail closed)."""
    r = _evening(tmp_path, EVENING + 900, quiet=DeployCheckSettings(pre_close_quiet_min=0, reopen_quiet_min=0))
    assert dict((i.name, i.status) for i in r.items)["decisions"] == "fail"


def test_the_settings_yaml_carries_the_deploy_check_margins():
    from goldbot.config import load_settings
    s = load_settings()
    assert s.deploy_check == DeployCheckSettings()
    assert s.deploy_check.pre_close_quiet_min == 60 and s.deploy_check.reopen_quiet_min == 60


def test_an_unreadable_session_table_falls_back_to_the_static_rule_on_the_engines_zone(tmp_path):
    """A malformed "sessions" never widens the wait beyond the static gold rule; no table at all is the static one."""
    _state(tmp_path, "icm-demo", sessions={"server_tz": "NY+7", "broker_windows": "x"}, beat=SINCE + 1195,
           engine_ts=SINCE + 1195)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], SINCE, SINCE + 1200)[0]
    assert dict((i.name, i.status) for i in r.items)["decisions"] == "fail"    # 14:15 is an open-market close


def test_an_always_open_account_has_no_quiet_window(tmp_path):
    _state(tmp_path, "vantage-247", sessions={**NY7, "always_open": True, "pauses": []}, beat=EVENING + 895,
           engine_ts=EVENING + 897)
    r = dc.rule4(_checks("vantage-247"), tmp_path / "state", tmp_path / "data", ["vantage-247"], EVENING,
                 EVENING + 900)[0]
    assert dict((i.name, i.status) for i in r.items)["decisions"] == "fail"


def test_a_pending_block_prints_when_and_how_to_check_again(tmp_path):
    r = _evening(tmp_path, EVENING + 900)
    text = dc.render([r], EVENING, EVENING + 900)
    assert f"(recheck_at={int(r.recheck_at or 0)})" in text, text
    assert "python -m goldbot.ops.deploy_check --since 1796766026" in text and "00:17:00 UTC" in text, text


def test_a_passing_block_prints_no_recheck(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    r = _one(tmp_path)
    assert r.recheck_at is None and "recheck_at" not in dc.render([r], SINCE, NOW)
