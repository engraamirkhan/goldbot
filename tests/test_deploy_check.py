"""goldbot.ops.deploy_check: the per-account rule-4 block goldbot-deploy-all prints 10 minutes after a deploy."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pandas as pd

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


def test_no_decisions_after_missed_closes_expected_closes_fails(tmp_path):
    """A silent engine at open-market closes still FAILs, once `missed_closes` (5) expected closes passed."""
    end = SINCE + 4 * 900 + dc.CLOSE_GRACE_S                    # 15:00 + grace: the 5th close (14:00 .. 15:00)
    _state(tmp_path, beat=end - 5, engine_ts=end - 3)
    _decision_part(tmp_path, "icm-probe", SINCE - 60)           # an old part only: written before the deploy
    r = _one(tmp_path, now=end)
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "fail" and "5 expected closes passed" in dec.detail, dec
    assert r.verdict == "FAIL" and dc.exit_code([r]) == 1


def test_fewer_than_missed_closes_expected_closes_without_a_part_is_pending(tmp_path):
    end = SINCE + 4 * 900 + dc.CLOSE_GRACE_S - 1
    _state(tmp_path, beat=end - 5, engine_ts=end - 3)
    r = _one(tmp_path, now=end)
    dec = dict((i.name, i) for i in r.items)["decisions"]
    assert dec.status == "wait" and "4 of 5 expected closes" in dec.detail, dec
    assert r.recheck_at == SINCE + 4 * 900 + dc.CLOSE_GRACE_S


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


def _t(text: str) -> float:
    return pd.Timestamp(text, tz="UTC").timestamp()


def _evening(tmp: Path, now: float, a: str = "icm-demo", quiet: DeployCheckSettings | None = None) -> dc.AccountResult:
    """The 2026-12-08 21:40 box deploy on a gold-only account: engine running, no decision part since the deploy."""
    _state(tmp, a, started=EVENING - 86_400, beat=now - 5, engine_ts=now - 3)
    _decision_part(tmp, a, EVENING - 2400)                     # its last part: 21:00 UTC, before the deploy
    return dc.rule4(_checks(a), tmp / "state", tmp / "data", [a], EVENING, now, quiet)[0]


def _dec(r: dc.AccountResult) -> dc.Item:
    return dict((i.name, i) for i in r.items)["decisions"]


def test_a_decisions_gap_in_the_pre_close_quiet_window_is_pending_not_a_fault(tmp_path):
    """2026-12-08: the 21:45 close passed with no part on icm-demo / vantage-demo, which journal nothing from about an
    hour before the daily break (21:59 UTC on NY+7 in winter) until after the reopen (23:02): a wait, not a FAIL."""
    r = _evening(tmp_path, EVENING + 900)                      # 21:55:26, the rule-4 check of that night
    dec = _dec(r)
    assert dec.status == "wait", dec
    assert "quiet window" in dec.detail and "21:59" in dec.detail and "23:02" in dec.detail, dec.detail
    # expected closes start 90 min after the 23:02 reopen (00:45); the 5th is 01:45
    assert "01:45:00 close" in dec.detail, dec.detail
    assert r.verdict == "PENDING" and dc.exit_code([r]) == 3
    assert r.recheck_at == _t("2026-12-09 01:45") + dc.CLOSE_GRACE_S


def test_after_the_quiet_window_a_silent_engine_fails_again(tmp_path):
    r = _evening(tmp_path, _t("2026-12-09 01:50"))
    dec = _dec(r)
    assert dec.status == "fail" and "the last at 01:45:00" in dec.detail, dec
    assert r.verdict == "FAIL"


def test_a_part_after_the_reopen_passes_the_evening_deploy(tmp_path):
    _decision_part(tmp_path, "icm-demo", _t("2026-12-08 23:55"))
    r = _evening(tmp_path, _t("2026-12-09 01:50"))
    assert _dec(r).status == "ok"


def test_a_deploy_just_after_the_reopen_waits_for_the_expected_closes(tmp_path):
    since = _t("2026-12-08 23:10")                              # the break ended 23:02
    _state(tmp_path, "icm-demo", started=since - 86_400, beat=since + 895, engine_ts=since + 897)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], since, since + 900)[0]
    dec = _dec(r)
    assert dec.status == "wait" and "reopened at 23:02:00" in dec.detail and "01:45:00 close" in dec.detail, dec


def test_the_quiet_window_follows_the_server_clock_across_dst(tmp_path):
    """NY+7 is UTC+3 in the northern summer: the break starts 20:59 UTC, so a 20:40 deploy's 20:45 close is quiet."""
    since = _t("2026-06-09 20:40")
    _state(tmp_path, "icm-demo", started=since - 86_400, beat=since + 895, engine_ts=since + 897)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], since, since + 900)[0]
    dec = _dec(r)
    assert dec.status == "wait" and "20:59" in dec.detail, dec


def test_on_the_week_close_day_the_quiet_window_starts_before_the_friday_cut(tmp_path):
    """Friday entries stop at the gold friday_cut (21:30 server = 19:30 UTC in winter) and the engines go silent from
    about 19:15 (2026-12-04): a 19:30 Friday deploy is PENDING until after the Sunday reopen, never FAIL."""
    since = _t("2026-12-11 19:30")
    for now in (since + 900, _t("2026-12-12 12:00"), _t("2026-12-13 23:40")):
        _state(tmp_path, "icm-demo", started=since - 86_400, beat=now - 5, engine_ts=now - 3)
        dec = _dec(dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], since, now)[0])
        assert dec.status == "wait", (now, dec)
    assert "19:30:00" in dec.detail, dec.detail


def test_the_quiet_margins_and_missed_closes_are_the_settings(tmp_path):
    """No margins and one close: the 21:45 close is an open-market close like any other, so FAIL (fail closed)."""
    q = DeployCheckSettings(pre_close_quiet_min=0, reopen_quiet_min=0, missed_closes=1)
    assert _dec(_evening(tmp_path, EVENING + 900, quiet=q)).status == "fail"


def test_the_settings_yaml_carries_the_deploy_check_settings():
    from goldbot.config import load_settings
    s = load_settings()
    assert s.deploy_check == DeployCheckSettings()
    assert (s.deploy_check.pre_close_quiet_min, s.deploy_check.reopen_quiet_min, s.deploy_check.missed_closes) == (
        60, 90, 5)


def test_an_unreadable_session_table_falls_back_to_the_static_rule_on_the_engines_zone(tmp_path):
    """A malformed "sessions" never widens the wait beyond the static gold rule; no table at all is the static one."""
    end = SINCE + 4 * 900 + dc.CLOSE_GRACE_S
    _state(tmp_path, "icm-demo", sessions={"server_tz": "NY+7", "broker_windows": "x"}, beat=end - 5,
           engine_ts=end - 3)
    r = dc.rule4(_checks("icm-demo"), tmp_path / "state", tmp_path / "data", ["icm-demo"], SINCE, end)[0]
    assert _dec(r).status == "fail"                             # 14:00 .. 15:00 are open-market closes


def test_an_always_open_account_has_no_quiet_window(tmp_path):
    end = EVENING + 6 * 900
    _state(tmp_path, "vantage-247", sessions={**NY7, "always_open": True, "pauses": []}, beat=end - 5,
           engine_ts=end - 3)
    r = dc.rule4(_checks("vantage-247"), tmp_path / "state", tmp_path / "data", ["vantage-247"], EVENING, end)[0]
    assert _dec(r).status == "fail"


def test_a_pending_block_prints_when_and_how_to_check_again(tmp_path):
    r = _evening(tmp_path, EVENING + 900)
    text = dc.render([r], EVENING, EVENING + 900)
    assert f"(recheck_at={int(r.recheck_at or 0)})" in text, text
    assert "python -m goldbot.ops.deploy_check --since 1796766026" in text and "01:47:00 UTC" in text, text


def test_a_passing_block_prints_no_recheck(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    r = _one(tmp_path)
    assert r.recheck_at is None and "recheck_at" not in dc.render([r], SINCE, NOW)


# ------------------------------------------------------------------ replays of the measured parts (SRE, 12-01..12-08)
def _replay(tmp: Path, a: str, since: float, parts: list[str], until: float, quiet: DeployCheckSettings | None = None
            ) -> list[tuple[str, str]]:
    """Every 5 min from the deploy to `until`, the decisions item with only the parts written by then on disk."""
    out: list[tuple[str, str]] = []
    now = since + 300
    while now <= until:
        root = tmp / f"{int(until)}" / str(int(now))
        root.mkdir(parents=True)
        _state(root, a, started=since - 86_400, beat=now - 5, engine_ts=now - 3)
        _decision_part(root, a, since - 900)
        for p in parts:
            if _t(p) <= now:
                _decision_part(root, a, _t(p))
        d = _dec(dc.rule4(_checks(a), root / "state", root / "data", [a], since, now, quiet)[0])
        out.append((time.strftime("%a %H:%M", time.gmtime(now)), d.status))
        now += 300
    return out


def test_replay_the_evening_with_the_latest_measured_first_part_after_the_reopen_never_fails(tmp_path):
    """vantage-demo 2026-12-04: last part Thursday 20:45, first after the reopen 00:15:01 (zero slack under a 60-min
    reopen margin): a 20:50 deploy is never FAILed."""
    seen = _replay(tmp_path, "vantage-demo", _t("2026-12-03 20:50"), ["2026-12-04 00:15:01"], _t("2026-12-04 01:00"))
    assert all(s != "fail" for _, s in seen), seen
    assert seen[-1][1] == "ok"


def test_replay_four_missed_open_market_closes_never_fail(tmp_path):
    """icm-demo 2026-12-02: runs of 4 open-market closes with no part. missed_closes 5 rides them out."""
    seen = _replay(tmp_path, "icm-demo", _t("2026-12-02 10:05"), ["2026-12-02 11:15:30"], _t("2026-12-02 11:20"))
    assert all(s != "fail" for _, s in seen), seen


def test_replay_four_missed_closes_would_false_fail_with_three(tmp_path):
    """Why 5, not 3: the same measured run FAILs a healthy engine at the third missed close."""
    q = DeployCheckSettings(missed_closes=3)
    seen = _replay(tmp_path, "icm-demo", _t("2026-12-02 10:05"), ["2026-12-02 11:15:30"], _t("2026-12-02 11:20"), q)
    assert ("Wed 10:50", "fail") in seen, seen


def test_replay_the_friday_silence_from_19_15_never_fails(tmp_path):
    """2026-12-04: all three gold engines silent from 19:15 (the 19:30 UTC friday_cut); a 19:10 deploy waits the
    weekend out; the Sunday reopen's first part (23:15 measured; 23:45 here) passes it."""
    since = _t("2026-12-04 19:10")
    seen = _replay(tmp_path, "icm-demo", since, ["2026-12-06 23:45"], since + 3 * 3600)
    assert all(s == "wait" for _, s in seen), seen
    late = _replay(tmp_path, "icm-demo", since, ["2026-12-06 23:45"], _t("2026-12-06 23:50"))
    assert late[-1][1] == "ok"


def test_replay_a_long_open_market_gap_still_fails_a_known_limit(tmp_path):
    """Known limit: vantage-demo 2026-12-02 wrote no part for ~20 open-market closes (01:45-07:00). A deploy then is
    FAILed although the engine was alive; only an engine per-close marker (finding DECISIONS-FRESHNESS) fixes that."""
    seen = _replay(tmp_path, "vantage-demo", _t("2026-12-02 01:40"), ["2026-12-02 07:00:30"], _t("2026-12-02 06:00"))
    assert ("Wed 02:50", "fail") in seen, seen


# ------------------------------------------------------------------ --alert (the recheck scheduled on the brain)
def test_alert_queues_one_owner_notice_for_a_pending_or_failing_check(tmp_path):
    """The scheduled recheck (goldbot-deploy-all, SRE F1) tells the owner through the existing notice path
    (state/agent_runs.jsonl, relayed by the Telegram service), never a new channel."""
    r = _evening(tmp_path, _t("2026-12-09 01:50"))
    assert dc.alert(tmp_path / "state", [r], EVENING, _t("2026-12-09 01:50")) is True
    rows = [json.loads(x) for x in (tmp_path / "state" / "agent_runs.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["status"] == "notice" and rows[0]["role"] == "deploy_check"
    assert "icm-demo FAIL" in rows[0]["detail"] and "decisions" in rows[0]["detail"]


def test_alert_sends_nothing_when_every_account_passes(tmp_path):
    _state(tmp_path)
    _decision_part(tmp_path, "icm-probe", SINCE + 300)
    assert dc.alert(tmp_path / "state", [_one(tmp_path)], SINCE, NOW) is False
    assert not (tmp_path / "state" / "agent_runs.jsonl").exists()


def _fail_rows(tmp: Path, hint: str | None, boxes: tuple[str, ...] = ()) -> str:
    tmp.mkdir(parents=True, exist_ok=True)
    r = _evening(tmp, _t("2026-12-09 01:50"))
    assert dc.alert(tmp / "state", [r], EVENING, _t("2026-12-09 01:50"), hint=hint, boxes=boxes)
    return json.loads((tmp / "state" / "agent_runs.jsonl").read_text().splitlines()[-1])["detail"]


def test_the_alert_names_the_rollback_goldbot_deploy_all_hinted(tmp_path):
    """SRE D4: the scheduled recheck knows what the run changed only from deploy-all's fixed-token hint."""
    brain = "ssh goldbot-brain 'sudo goldbot-deploy --rollback <previous sha>'"
    box = "ssh goldbot-mt5-icm2 'sudo goldbot-deploy --rollback <previous sha>'"
    text = _fail_rows(tmp_path / "a", "brain")
    assert brain in text and "goldbot-mt5" not in text, text
    text = _fail_rows(tmp_path / "b", "boxes", ("goldbot-mt5-icm2",))
    assert box in text and brain not in text and "not deployed by that run" in text, text
    text = _fail_rows(tmp_path / "c", "both", ("goldbot-mt5-icm2",))
    assert box in text and brain in text, text


def test_an_unknown_hint_or_a_box_that_is_not_an_alias_is_ignored_and_never_echoed(tmp_path):
    text = _fail_rows(tmp_path, "rm -rf; brain", ("-oProxyCommand=x", "evil;box", "goldbot-mt5-probe2"))
    assert "rm -rf" not in text and "ProxyCommand" not in text and "evil" not in text, text
    assert "goldbot-mt5-probe2" not in text                    # boxes only with a known hint
    assert "Roll back what the deploy changed" in text, text
    assert dc.rollback_hint("boxes", ("-x", "a;b", "goldbot-mt5-icm2")) == ("boxes", ("goldbot-mt5-icm2",))
