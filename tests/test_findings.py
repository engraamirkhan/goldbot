"""The findings register (owner 2026-11-20, "feedback must close itself"; goldbot/ops/findings.py and
goldbot/ops/finding_checks.py): the shipped register loads, is public-safe and names only registered checks and agent
owners; each check measures what its row claims; a row's status and event follow its verdict and due date; the daily
job stores history in aux.db and announces once a day on the status issue; health WARNs on a past-due high row."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import ROOT, load_settings
from goldbot.ops import finding_checks as fc
from goldbot.ops import findings as fm
from goldbot.ops.learning_ledger import LearningClose, LearningCloses

SETTINGS = load_settings()
NOW = pd.Timestamp("2026-11-20 07:15", tz="UTC")          # Friday


def close(account: str = "icm-demo", kind: str = "exploration", arm: str | None = "Z3D", r: float | None = 0.1,
          opened: pd.Timestamp | None = None, censored: bool = False) -> LearningClose:
    t = opened if opened is not None else NOW - pd.Timedelta(hours=20)
    return LearningClose(account=account, kind=kind, family="f", arm_id=arm, opened_utc=t,
                         exit_utc=t + pd.Timedelta(minutes=30), side="long", r=r, net=True, censored=censored)


def ctx(tmp: Path, rows: list[LearningClose] | None = None, *, unreadable: list[str] | None = None,
        records: dict[str, Any] | None = None, github: Any = None, repo_root: Path | None = None,
        now: pd.Timestamp = NOW) -> fc.FindingsContext:
    return fc.FindingsContext(state_dir=tmp, repo_root=repo_root or tmp, now=now, settings=SETTINGS, github=github,
                              closes_loader=lambda: LearningCloses(rows=rows or [], unreadable=unreadable or []),
                              records_loader=lambda: records or {})


def run(name: str, c: fc.FindingsContext, **params: Any) -> fc.CheckResult:
    spec = fc.CHECKS[name]
    return spec.fn(c, spec.params.model_validate(params))


# --------------------------------------------------------------------------------------------- the register
def test_the_shipped_register_loads_with_registered_checks_and_agent_owners():
    reg = fm.load_register(ROOT / SETTINGS.findings.path)
    assert len(reg.findings) >= 40
    roles = {p.stem for p in (ROOT / ".claude" / "agents").glob("*.md")}
    assert {f.owner for f in reg.findings} <= roles
    assert {f.check.fn for f in reg.findings} <= set(fc.CHECKS)
    measured = [f for f in reg.findings if f.check.fn != "manual"]
    assert len(measured) >= 20, "a register of manual rows measures nothing"


def test_the_shipped_register_seeds_the_audit_headline_findings():
    ids = {f.id: f for f in fm.load_register(ROOT / SETTINGS.findings.path).findings}
    assert ids["A4-CONTROLS"].check.fn == "controls_to_signal_ratio"
    assert ids["A4-VOLUME"].check.fn == "manual"  # superseded 2026-11-24 by the evidence-only priority (11-22)
    assert ids["A4-VOLUME"].check.params["done_on"] is not None
    assert ids["RES-LEARNER"].check.fn == "manual"  # retired 2026-12-18: learner spec closed (ADR 0125), box-learn-v1 replaces it
    assert ids["RES-LEARNER"].check.params["done_on"] is not None
    assert ids["SEC-1"].check.fn == "github_security"
    assert ids["ENG-BRIDGE-BIND"].severity == "critical"
    assert {"LOOP-392", "P10-OCT-REVIEW"} <= set(ids)


def _write(tmp: Path, text: str) -> Path:
    p = tmp / "findings.yaml"
    p.write_text(text, encoding="utf-8")
    return p


ROW = """version: 1
findings:
  - id: X-ONE
    title: A test finding with a title
    owner: sre
    severity: high
    due: 2026-11-19
    source: a test
    check: {fn: manual, params: {}}
"""


def test_a_row_naming_an_unknown_check_is_refused_at_load(tmp_path):
    with pytest.raises(ValueError, match="unknown finding check"):
        fm.load_register(_write(tmp_path, ROW.replace("fn: manual", "fn: no_such_check")), agents_dir=None)


def test_a_row_with_a_bad_check_parameter_is_refused_at_load(tmp_path):
    bad = ROW.replace("{fn: manual, params: {}}", "{fn: trades_per_day, params: {min: 300, max: 250}}")
    with pytest.raises(ValueError, match="min must not exceed max"):
        fm.load_register(_write(tmp_path, bad), agents_dir=None)


def test_a_finding_id_used_twice_is_refused(tmp_path):
    twice = ROW + ROW.split("findings:\n", 1)[1]
    with pytest.raises(ValueError, match="appears twice"):
        fm.load_register(_write(tmp_path, twice), agents_dir=None)


def test_an_owner_that_is_not_an_agent_role_is_refused(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "program-director.md").write_text("x")
    with pytest.raises(ValueError, match="not agent roles"):
        fm.load_register(_write(tmp_path, ROW), agents_dir=agents)


@pytest.mark.parametrize("line", ["    source: login 51234567 on the box", "    source: lost 120 GBP",
                                  "    source: costs £ 33 a month", "    source: host 10.1.2.3"])
def test_a_register_carrying_a_login_host_or_money_figure_is_refused(tmp_path, line):
    with pytest.raises(ValueError, match="not public-safe"):
        fm.load_register(_write(tmp_path, ROW.replace("    source: a test", line)), agents_dir=None)


def test_a_manual_close_needs_both_a_date_and_evidence(tmp_path):
    half = ROW.replace("params: {}", "params: {done_on: 2026-11-20}")
    with pytest.raises(ValueError, match="needs both"):
        fm.load_register(_write(tmp_path, half), agents_dir=None)


# --------------------------------------------------------------------------------------------- the checks
def test_controls_ratio_fails_an_account_with_more_broker_controls_than_signal_trades(tmp_path):
    rows = [close("icm-demo", "control")] * 3 + [close("icm-demo")] + [close("icm-probe", "control")] + \
        [close("icm-probe")] + [close("icm-probe", "cost_probe")] * 5
    got = run("controls_to_signal_ratio", ctx(tmp_path, rows), max_ratio=1.0, days=7)
    assert got.verdict == "fail" and "icm-demo 3:1" in got.reason and "icm-probe" not in got.reason


def test_controls_ratio_passes_at_one_to_one_and_ignores_trades_outside_the_window(tmp_path):
    old = NOW - pd.Timedelta(days=9)
    rows = [close("icm-demo", "control"), close("icm-demo"), close("icm-demo", "control", opened=old)]
    assert run("controls_to_signal_ratio", ctx(tmp_path, rows), max_ratio=1.0, days=7).verdict == "pass"


def test_controls_ratio_fails_controls_with_no_signal_trade(tmp_path):
    got = run("controls_to_signal_ratio", ctx(tmp_path, [close("vantage-demo", "control")]))
    assert got.verdict == "fail"


def test_a_trade_check_on_an_unreadable_ledger_is_cant_check_never_a_pass(tmp_path):
    c = ctx(tmp_path, [], unreadable=["exploration"])
    needs: dict[str, dict[str, Any]] = {"bleeding_arms": {"max_mean_r": -0.2, "min_n": 5},
                                        "trades_per_day": {"min": 1, "max": 9}, "arms_not_trading": {"arms": ["X"]}}
    for name in ("controls_to_signal_ratio", "bleeding_arms", "trades_per_day", "arms_not_trading", "mean_net_r"):
        assert run(name, c, **needs.get(name, {})).verdict == "cant_check", name


def test_an_empty_trade_window_is_cant_check_never_a_pass(tmp_path):
    old = NOW - pd.Timedelta(days=30)
    c = ctx(tmp_path, [close(kind="control", opened=old)], records={})
    assert run("controls_to_signal_ratio", c).verdict == "cant_check"
    assert run("bleeding_arms", c, max_mean_r=-0.25, min_n=5).verdict == "cant_check"
    assert run("arms_not_trading", c, arms=["VEX15"]).verdict == "cant_check"
    assert run("failed_but_filled", c).verdict == "cant_check"


def test_trades_per_day_fails_a_weekday_outside_the_band_and_skips_the_weekend(tmp_path):
    thu, wed = NOW - pd.Timedelta(days=1), NOW - pd.Timedelta(days=2)
    sat = pd.Timestamp("2026-11-14 10:00", tz="UTC")
    rows = [close(opened=thu)] * 3 + [close(opened=wed)] * 1 + [close(opened=sat)] * 50 + [close(opened=NOW)] * 50
    got = run("trades_per_day", ctx(tmp_path, rows), min=2, max=4, days=2)
    assert got.verdict == "fail" and "11-18 1" in got.reason and "11-19" not in got.reason
    assert got.value == "11-18 1, 11-19 3"
    rows += [close(opened=wed)]
    assert run("trades_per_day", ctx(tmp_path, rows), min=2, max=4, days=2).verdict == "pass"


def test_bleeding_arms_fails_an_arm_still_trading_below_its_floor_and_ignores_a_stopped_one(tmp_path):
    recent, stale = NOW - pd.Timedelta(hours=5), NOW - pd.Timedelta(days=5)
    rows = [close(arm="BAD", r=-0.6, opened=recent)] * 6 + [close(arm="OLD", r=-0.9, opened=stale)] * 6 + \
        [close(arm="OK", r=0.2, opened=recent)] * 6 + [close(arm="THIN", r=-1.0, opened=recent)] * 2
    got = run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, days=14, active_days=2)
    assert got.verdict == "fail" and got.value == "BAD@icm-demo -0.60 R n 6"


def test_bleeding_arms_leaves_out_censored_trades(tmp_path):
    rows = [close(arm="A", r=-1.0, censored=True)] * 6 + [close(arm="A", r=0.1)] * 5
    assert run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5).verdict == "pass"


def test_mean_net_r_is_cant_check_when_too_thin_and_fails_a_losing_book(tmp_path):
    assert run("mean_net_r", ctx(tmp_path, [close(r=1.0)] * 5), min_n=10).verdict == "cant_check"
    got = run("mean_net_r", ctx(tmp_path, [close(r=-0.1)] * 12), min_n=10, min_mean_r=0.0)
    assert got.verdict == "fail" and "-0.100 R n 12" in got.reason
    assert run("mean_net_r", ctx(tmp_path, [close(r=0.05)] * 12), min_n=10).verdict == "pass"


def test_arms_not_trading_fails_while_a_named_arm_still_fills(tmp_path):
    rows = [close(arm="VEX15", kind="control")] * 2 + [close(arm="Z3D")]
    got = run("arms_not_trading", ctx(tmp_path, rows), arms=["VEX15", "IEX1H"], days=2)
    assert got.verdict == "fail" and got.value == "VEX15 2"
    assert run("arms_not_trading", ctx(tmp_path, rows), arms=["IEX1H"], days=2).verdict == "pass"


def test_failed_but_filled_counts_adopted_and_opened_closed_sends_in_the_window(tmp_path):
    from types import SimpleNamespace
    recs = {"a": SimpleNamespace(account_id="vantage-demo", resolution="adopted", sent_utc=NOW - pd.Timedelta(days=1)),
            "b": SimpleNamespace(account_id="vantage-demo", resolution="opened_closed", sent_utc=NOW - pd.Timedelta(days=2)),
            "c": SimpleNamespace(account_id="icm-demo", resolution="unfilled", sent_utc=NOW - pd.Timedelta(days=1)),
            "d": SimpleNamespace(account_id="icm-demo", resolution="adopted", sent_utc=NOW - pd.Timedelta(days=40)),
            "e": SimpleNamespace(account_id="icm-demo", resolution=None, sent_utc=NOW - pd.Timedelta(days=1))}
    got = run("failed_but_filled", ctx(tmp_path, records=recs), days=30, max_count=0)
    assert got.verdict == "fail" and got.value == "vantage-demo 2"
    assert run("failed_but_filled", ctx(tmp_path, records=recs), days=30, max_count=2).verdict == "pass"


def test_learner_outputs_fails_on_empty_model_tables_and_passes_once_weights_are_written(tmp_path):
    assert run("learner_outputs", ctx(tmp_path)).verdict == "cant_check"
    from goldbot.db.connection import Database
    db = Database.open(tmp_path, "aux")
    got = run("learner_outputs", ctx(tmp_path), tables=["exploration_weights"])
    assert got.verdict == "fail" and got.value == "exploration_weights 0"
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_weights VALUES (1, 'Z3D', 'scalp', 0.5, '{}')")
    assert run("learner_outputs", ctx(tmp_path), tables=["exploration_weights"]).verdict == "pass"
    assert run("learner_outputs", ctx(tmp_path), tables=["no_such_table"]).verdict == "fail"


def test_learner_outputs_refuses_a_table_name_that_is_not_an_identifier():
    with pytest.raises(ValueError):
        fc.parse_params("learner_outputs", {"tables": ["x; DROP TABLE y"]})


def test_file_exists_passes_on_a_matching_file_under_the_checkout(tmp_path):
    (tmp_path / "docs" / "incidents").mkdir(parents=True)
    c = ctx(tmp_path, repo_root=tmp_path)
    assert run("file_exists", c, pattern="docs/incidents/2026-11-*vantage*.md").verdict == "fail"
    (tmp_path / "docs" / "incidents" / "2026-11-19-vantage-quote-stall.md").write_text("x")
    got = run("file_exists", c, pattern="docs/incidents/2026-11-*vantage*.md")
    assert got.verdict == "pass" and got.value == "docs/incidents/2026-11-19-vantage-quote-stall.md"


@pytest.mark.parametrize("pattern", ["/etc/*", "../outside/*.md"])
def test_file_checks_refuse_a_pattern_outside_the_checkout(pattern):
    with pytest.raises(ValueError):
        fc.parse_params("file_exists", {"pattern": pattern})
    with pytest.raises(ValueError):
        fc.parse_params("file_text", {"patterns": [pattern], "regex": "x", "expect": "present"})


def test_file_text_absent_fails_while_an_adr_is_still_proposed(tmp_path):
    adr = tmp_path / "docs" / "decisions"
    adr.mkdir(parents=True)
    (adr / "0016-x.md").write_text("# ADR\n\nStatus: proposed (implementer)\n")
    c = ctx(tmp_path, repo_root=tmp_path)
    params = {"patterns": ["docs/decisions/0016-*.md"], "regex": "(?im)^status: proposed", "expect": "absent"}
    assert run("file_text", c, **params).verdict == "fail"
    (adr / "0016-x.md").write_text("# ADR\n\nStatus: accepted (cto, 2026-11-25)\n")
    assert run("file_text", c, **params).verdict == "pass"
    assert run("file_text", c, **{**params, "patterns": ["nothing/*.md"]}).verdict == "cant_check"


def test_state_field_set_reads_an_existing_state_file(tmp_path):
    c = ctx(tmp_path)
    assert run("state_field_set", c, file="backup_last.json", field="last_prune_ts").verdict == "cant_check"
    (tmp_path / "backup_last.json").write_text(json.dumps({"last_prune_ts": None}))
    assert run("state_field_set", c, file="backup_last.json", field="last_prune_ts").verdict == "fail"
    (tmp_path / "backup_last.json").write_text(json.dumps({"last_prune_ts": "2026-11-28T10:00:00Z"}))
    assert run("state_field_set", c, file="backup_last.json", field="last_prune_ts").verdict == "pass"
    with pytest.raises(ValueError):
        fc.parse_params("state_field_set", {"file": "../core.db", "field": "x"})


def test_health_ok_reads_the_last_health_statuses_by_pattern(tmp_path):
    c = ctx(tmp_path)
    assert run("health_ok", c, names=["reconcile:*"]).verdict == "cant_check"
    (tmp_path / "health_last.json").write_text(json.dumps(
        {"ts": NOW.isoformat(), "statuses": {"reconcile:icm-demo": "ok", "reconcile:vantage-demo": "warn"}}))
    got = run("health_ok", c, names=["reconcile:*"])
    assert got.verdict == "fail" and "reconcile:vantage-demo warn" in got.reason
    assert run("health_ok", c, names=["reconcile:*"], allow_warn=True).verdict == "pass"
    assert run("health_ok", c, names=["quote_age:*"]).verdict == "cant_check"


def _reconcile(tmp: Path, account: str, **counts: Any) -> None:
    """A stored reconcile report: SRE 2026-12-10's icm-probe 12-09 shape (9 of 1377 broker minutes missing while the
    engine was up, no price fault) unless `counts` say otherwise."""
    from goldbot.data import crossfeed as cf
    base: dict[str, Any] = dict(account_id=account, ts_utc=NOW - pd.Timedelta(hours=8),
                                window_from=NOW - pd.Timedelta(hours=32), window_to=NOW - pd.Timedelta(hours=8),
                                tolerance=0.02, broker_minutes=1377, engine_minutes=1368, matched=1368,
                                close_mismatch=0, missing_engine=9, missing_broker=0, max_close_diff=2.10,
                                divergence=0.0, severity="warning", edge_excluded=6, up_minutes=1376,
                                missing_engine_up=9, close_lag=360, close_bias_share=0.13)
    cf.ReconcileReport(**{**base, **counts}).save(tmp)


def _statuses(tmp: Path, statuses: dict[str, str]) -> None:
    (tmp / "health_last.json").write_text(json.dumps({"ts": NOW.isoformat(), "statuses": statuses}))


def test_a_coverage_only_reconcile_warning_is_no_stale_quote_fault(tmp_path):
    """SRE-VANTAGE-STALE asks whether quotes are stale or wrong, not whether minutes went missing: the icm-probe 12-09
    report (reconcile:icm-probe WARN on coverage alone) passes; the coverage gap stays a WARN on reconcile:* itself."""
    _statuses(tmp_path, {"reconcile:icm-probe": "warn", "reconcile:icm-demo": "ok", "quote_age:icm-probe": "ok"})
    _reconcile(tmp_path, "icm-probe")
    _reconcile(tmp_path, "icm-demo", missing_engine=0, missing_engine_up=0, edge_excluded=0, severity="ok")
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "pass", got
    assert got.value is not None and "icm-probe mismatch 0, stale 0" in got.value


def test_a_close_mismatch_over_its_grade_line_is_a_price_fault(tmp_path):
    _statuses(tmp_path, {"reconcile:icm-probe": "warn"})
    _reconcile(tmp_path, "icm-probe", close_mismatch=30)                    # 30 / 1368 = 2.2% > 0.5%
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "fail" and "icm-probe" in got.reason and "mismatch 30" in got.reason


def test_frozen_closes_or_a_price_offset_are_price_faults(tmp_path):
    _statuses(tmp_path, {"reconcile:icm-probe": "fail"})
    _reconcile(tmp_path, "icm-probe", stale_minutes=120)
    assert run("reconcile_price_ok", ctx(tmp_path)).verdict == "fail"
    _reconcile(tmp_path, "icm-probe", close_bias=0.05, close_bias_share=0.9)
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "fail" and "offset" in got.reason


def test_engine_bars_the_broker_never_quoted_are_a_price_fault(tmp_path):
    """missing_broker inside the span the broker served: the engine printed prices the broker never had (divergence)."""
    _statuses(tmp_path, {"reconcile:icm-probe": "fail"})
    _reconcile(tmp_path, "icm-probe", missing_broker=105)                   # 105 / 1368 = 7.7% > 5%: error
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "fail" and "missing broker 105" in got.reason
    _reconcile(tmp_path, "icm-probe", missing_broker=105, missing_broker_short=105)   # the broker served less: coverage
    assert run("reconcile_price_ok", ctx(tmp_path)).verdict == "pass"


def test_a_stalled_feed_while_the_engine_was_up_is_a_price_fault(tmp_path):
    """The engine up (loop heartbeat) and storing no bar for most of its run: frozen quotes, the stale-price fault."""
    _statuses(tmp_path, {"reconcile:icm-probe": "fail"})
    _reconcile(tmp_path, "icm-probe", missing_engine=900, missing_engine_up=900, engine_minutes=477, matched=477)
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "fail" and "stalled 900 of 1376" in got.reason


def test_minutes_lost_under_the_stall_line_while_the_engine_was_up_stay_coverage(tmp_path):
    """A few-minute bridge outage with no bars (105 of 1376 up minutes, under the stall line) is a coverage gap: it
    warns on reconcile:* itself, not on the stale-quote finding."""
    _statuses(tmp_path, {"reconcile:icm-probe": "warn"})
    _reconcile(tmp_path, "icm-probe", missing_engine=105, missing_engine_up=105, engine_minutes=1272, matched=1272)
    assert run("reconcile_price_ok", ctx(tmp_path)).verdict == "pass"


def test_a_quote_age_check_not_ok_fails_the_price_check(tmp_path):
    _statuses(tmp_path, {"reconcile:icm-probe": "ok", "quote_age:icm-probe": "warn"})
    _reconcile(tmp_path, "icm-probe", missing_engine=0, missing_engine_up=0)
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "fail" and "quote_age:icm-probe warn" in got.reason


def test_a_missing_or_old_reconcile_report_is_never_a_pass(tmp_path):
    assert run("reconcile_price_ok", ctx(tmp_path)).verdict == "cant_check"          # no health report
    _statuses(tmp_path, {"reconcile:icm-probe": "ok"})
    assert run("reconcile_price_ok", ctx(tmp_path)).verdict == "cant_check"          # no reconcile file
    _reconcile(tmp_path, "icm-probe", ts_utc=NOW - pd.Timedelta(days=5))
    got = run("reconcile_price_ok", ctx(tmp_path))
    assert got.verdict == "cant_check" and "h ago" in got.reason


def test_the_stale_quote_finding_reads_price_faults_not_coverage():
    ids = {f.id: f for f in fm.load_register(ROOT / SETTINGS.findings.path).findings}
    assert ids["SRE-VANTAGE-STALE"].check.fn == "reconcile_price_ok"


class Reader:
    def __init__(self, issue: dict[str, Any] | None = None, repo: dict[str, Any] | None = None,
                 pulls: list[dict[str, Any]] | None = None, commit: dict[str, Any] | None = None,
                 closed: list[dict[str, Any]] | None = None, alerts: list[dict[str, Any]] | None = None):
        self._closed, self._alerts = closed or [], alerts or []
        self._issue, self._repo, self._pulls, self._commit = issue or {}, repo or {}, pulls or [], commit

    def newest_commit(self, path: str) -> dict[str, Any] | None:
        return self._commit

    def closed_pulls(self) -> list[dict[str, Any]]:
        return self._closed

    def open_alerts(self) -> list[dict[str, Any]]:
        return self._alerts

    def open_pulls(self) -> list[dict[str, Any]]:
        return self._pulls

    def issue(self, number: int) -> dict[str, Any]:
        return self._issue

    def repository(self) -> dict[str, Any]:
        return self._repo


def test_github_checks_are_cant_check_without_a_token(tmp_path):
    assert run("github_issue_closed", ctx(tmp_path), number=392).verdict == "cant_check"
    assert run("github_security", ctx(tmp_path), features=["secret_scanning"]).verdict == "cant_check"


def test_github_issue_closed_passes_only_on_a_closed_issue(tmp_path):
    assert run("github_issue_closed", ctx(tmp_path, github=Reader({"state": "open"})), number=392).verdict == "fail"
    assert run("github_issue_closed", ctx(tmp_path, github=Reader({"state": "closed"})), number=392).verdict == "pass"


def _pull(number: int, days: float | None, login: str = "dependabot[bot]") -> dict[str, Any]:
    opened = None if days is None else (NOW - pd.Timedelta(days=days)).isoformat()
    return {"number": number, "created_at": opened, "user": {"login": login}}


def test_an_update_pr_open_longer_than_a_week_fails(tmp_path):
    def got(*pulls):
        return run("github_update_prs_fresh", ctx(tmp_path, github=Reader(pulls=list(pulls))), max_days=7)
    assert run("github_update_prs_fresh", ctx(tmp_path), max_days=7).verdict == "cant_check"      # no token
    assert got().verdict == "pass"
    assert got(_pull(1, 6.9), _pull(2, 40, login="someone")).verdict == "pass"
    stale = got(_pull(1, 7.1), _pull(3, 1))
    assert stale.verdict == "fail" and "#1" in stale.reason and "#3" not in stale.reason
    assert got(_pull(1, None)).verdict == "cant_check"
    page = [_pull(n, 2, login="someone") for n in range(100)]
    assert got(*page).verdict == "cant_check"                                                      # cut-off list
    assert got(_pull(200, 9), *page[1:]).verdict == "fail"


BOT = {"closed_by": {"login": "dependabot[bot]"}}


def _group(number: int, opened: float, closed: float | None = None, *, name: str = "web/web", merged: bool = False
           ) -> dict[str, Any]:
    """An update PR of one branch family, opened and closed so many days ago."""
    when = None if closed is None else (NOW - pd.Timedelta(days=closed)).isoformat()
    return _pull(number, opened) | {"closed_at": when, "merged_at": when if merged else None,
                                    "head": {"ref": f"dependabot/npm_and_yarn/{name}-{number:010x}"}}


def test_the_age_of_an_update_carries_through_the_prs_that_replaced_each_other(tmp_path):
    """UPDATE-PR-AGE-RESET: Dependabot closes its weekly group PR and opens the next, so no PR ever got old."""
    def got(closed, issue=BOT):
        reader = Reader(issue, pulls=[_group(9, 1)], closed=closed)
        return run("github_update_prs_fresh", ctx(tmp_path, github=reader), max_days=7)
    assert got([]).verdict == "pass"
    one = got([_group(8, 7.5, 1)])
    assert one.verdict == "fail" and "#9" in one.reason and "since #8" in one.reason
    assert got([_group(8, 5, 1), _group(7, 11, 5)]).verdict == "fail"                  # two steps back
    assert got([_group(8, 5, 1), _group(7, 11, 5, merged=True)]).verdict == "pass"     # merged: a new start
    assert got([_group(8, 7.5, 1, name="web/vite")]).verdict == "pass"                 # another family
    assert got([_group(8, 20, 12)]).verdict == "pass"                                  # not replaced by #9: a gap
    assert got([_group(8, 7.5, 1)], {"closed_by": {"login": "owner"}}).verdict == "pass"     # closed with a reason
    assert got([_group(8, 7.5, 1)], {}).verdict == "cant_check"                        # closer unknown: never a pass


def test_an_old_alert_with_a_fix_fails_and_one_without_a_fix_does_not(tmp_path):
    def got(days: float | None, fix: str | None):
        alert = {"number": 5, "created_at": None if days is None else (NOW - pd.Timedelta(days=days)).isoformat(),
                 "security_vulnerability": {"first_patched_version": {"identifier": fix} if fix else None}}
        return run("github_update_prs_fresh", ctx(tmp_path, github=Reader(alerts=[alert])), max_days=7)
    old = got(8, "1.2")
    assert old.verdict == "fail" and "1 other dependency update(s)" in old.reason and "5" not in old.reason
    assert got(6, "1.2").verdict == "pass"
    assert got(30, None).verdict == "pass"                      # read in docs/ops/advisory-readings.md
    assert got(None, "1.2").verdict == "cant_check"


def test_a_failed_alerts_read_never_hides_a_stale_update_pr(tmp_path):
    class NoAlerts(Reader):
        def open_alerts(self) -> list[dict[str, Any]]:
            raise RuntimeError("HTTP 403")

    def got(days: float):
        return run("github_update_prs_fresh", ctx(tmp_path, github=NoAlerts(pulls=[_pull(1, days)])), max_days=7)
    assert got(28).verdict == "fail" and "#1" in got(28).reason
    assert got(1).verdict == "cant_check" and "403" not in got(1).reason


@pytest.mark.parametrize("call", ["closed_pulls", "issue", "open_alerts"])
def test_no_failed_read_hides_a_stale_update_pr(tmp_path, call):
    def refuse(*_: Any) -> Any:
        raise RuntimeError("HTTP 403")

    def got(*pulls):
        reader = Reader(BOT, pulls=list(pulls), closed=[_group(8, 7.5, 1)])
        setattr(reader, call, refuse)
        return run("github_update_prs_fresh", ctx(tmp_path, github=reader), max_days=7)
    both = got(_group(9, 1), _pull(10, 28))
    assert both.verdict == "fail" and "#10" in both.reason
    if call != "open_alerts":
        assert got(_group(9, 1)).verdict == "cant_check"


def test_unrelated_multi_package_updates_are_not_one_family(tmp_path):
    reader = Reader(BOT, pulls=[_group(9, 1, name="web/multi")], closed=[_group(8, 7.5, 1, name="web/multi")])
    assert run("github_update_prs_fresh", ctx(tmp_path, github=reader), max_days=7).verdict == "pass"


def test_a_stopped_cycle_shows_as_a_path_nobody_changed(tmp_path):
    def got(commit):
        return run("github_path_fresh", ctx(tmp_path, github=Reader(commit=commit)), path="docs/x", max_days=3)

    def at(days):
        return {"commit": {"committer": {"date": (NOW - pd.Timedelta(days=days)).isoformat()}}}
    assert got(at(2.9)).verdict == "pass"
    assert got(at(3.1)).verdict == "fail"
    for unreadable in (None, {}, {"commit": None}, {"commit": {"committer": {"date": "soon"}}}):
        assert got(unreadable).verdict == "cant_check"
    assert run("github_path_fresh", ctx(tmp_path), path="docs/x", max_days=3).verdict == "cant_check"      # no token


class Blind(Reader):
    def newest_commit(self, path: str) -> dict[str, Any] | None:
        raise RuntimeError("HTTP 401")


@pytest.mark.parametrize("github", [None, Blind(), Reader(commit=None)])
def test_a_stopped_cycle_fails_from_the_last_date_read_while_github_cannot_be_read(tmp_path, github):
    def got(days: float | None) -> fc.CheckResult:
        seen = None if days is None else NOW - pd.Timedelta(days=days)
        c = ctx(tmp_path, github=github).model_copy(update={"last_seen": seen})
        return run("github_path_fresh", c, path="docs/x", max_days=3)
    old = got(3.1)
    assert old.verdict == "fail" and "2026-11-17" in old.reason and "can't be read" in old.reason
    assert got(2.9).verdict == "cant_check"        # still inside the limit: nothing measured, nothing passed
    assert got(None).verdict == "cant_check"       # never read


def test_github_security_fails_a_disabled_feature_and_cannot_check_without_admin_rights(tmp_path):
    feats = ["secret_scanning", "secret_scanning_push_protection"]
    repo = {"security_and_analysis": {"secret_scanning": {"status": "enabled"},
                                      "secret_scanning_push_protection": {"status": "disabled"}}}
    got = run("github_security", ctx(tmp_path, github=Reader(repo=repo)), features=feats)
    assert got.verdict == "fail" and "secret_scanning_push_protection" in got.reason
    assert run("github_security", ctx(tmp_path, github=Reader(repo={})), features=feats).verdict == "cant_check"


def test_a_check_that_raises_is_cant_check_never_a_pass(tmp_path):
    reg = fm.Register.model_validate({"version": 1, "findings": [
        {"id": "X-ONE", "title": "raises", "owner": "sre", "severity": "high", "due": "2026-12-01", "source": "test",
         "check": {"fn": "controls_to_signal_ratio", "params": {}}}]})

    def boom() -> LearningCloses:
        raise RuntimeError("torn")
    c = fc.FindingsContext(state_dir=tmp_path, repo_root=tmp_path, now=NOW, closes_loader=boom)
    assert fm.evaluate_one(reg.findings[0], c).verdict == "cant_check"


# --------------------------------------------------------------------------------------------- status and events
def finding(due: str = "2026-11-27", severity: fm.Severity = "high") -> fm.Finding:
    return fm.Finding(id="A4-CONTROLS", title="controls one to one", owner="program-director", severity=severity,
                      due=pd.Timestamp(due).date(), source="test", check=fm.CheckRef(fn="manual"))


FAIL = fc.CheckResult(verdict="fail", reason="2:1")
PASS = fc.CheckResult(verdict="pass", reason="1:1")
CANT = fc.CheckResult(verdict="cant_check", reason="no data")


def test_a_first_failing_run_is_new_and_the_next_identical_run_is_silent():
    first = fm.classify(finding(), FAIL, NOW, None, 7)
    assert (first.status, first.event) == ("open", "new")
    again = fm.classify(finding(), FAIL, NOW + pd.Timedelta(days=1), first, 7)
    assert (again.status, again.event) == ("open", None) and again.announced_utc == first.announced_utc


def test_a_closed_row_that_fails_again_is_regressed_and_a_fixed_row_is_closed():
    closed = fm.classify(finding(), PASS, NOW, fm.classify(finding(), FAIL, NOW, None, 7), 7)
    assert (closed.status, closed.event) == ("closed", "closed")
    back = fm.classify(finding(), FAIL, NOW + pd.Timedelta(days=1), closed, 7)
    assert (back.status, back.event) == ("open", "regressed")
    assert fm.classify(finding(), PASS, NOW, None, 7).event is None       # closed from the start: nothing to say


def test_a_failing_row_past_due_raises_past_due_once_then_a_reminder_after_remind_days():
    t0 = pd.Timestamp("2026-11-26 07:15", tz="UTC")
    s = fm.classify(finding(), FAIL, t0, None, 7)
    s = fm.classify(finding(), FAIL, t0 + pd.Timedelta(days=2), s, 7)
    assert (s.status, s.event) == ("overdue", "past_due")
    quiet = fm.classify(finding(), FAIL, t0 + pd.Timedelta(days=5), s, 7)
    assert quiet.event is None
    later = fm.classify(finding(), FAIL, t0 + pd.Timedelta(days=9), quiet, 7)
    assert later.event == "reminder"


def test_a_check_that_cannot_read_its_data_is_unknown_before_due_and_overdue_after():
    before = fm.classify(finding(), CANT, NOW, None, 7)
    assert (before.status, before.event) == ("unknown", None)
    after = fm.classify(finding(due="2026-11-19"), CANT, NOW, None, 7)
    assert (after.status, after.event) == ("overdue", "new")
    first_fail = fm.classify(finding(), FAIL, NOW, before, 7)
    assert first_fail.event == "new"


def test_missing_data_after_a_measurement_keeps_the_last_status_and_raises_no_event():
    closed = fm.classify(finding(), PASS, NOW, None, 7)
    kept = fm.classify(finding(), CANT, NOW + pd.Timedelta(days=1), closed, 7)
    assert (kept.status, kept.event, kept.verdict) == ("closed", None, "cant_check")
    assert kept.reason.startswith("can't check now (no data); last measured closed")
    opened = fm.classify(finding(), FAIL, NOW, None, 7)
    still = fm.classify(finding(), CANT, NOW + pd.Timedelta(days=1), opened, 7)
    assert (still.status, still.event) == ("open", None)
    late = fm.classify(finding(), CANT, pd.Timestamp("2026-11-28 07:15", tz="UTC"), still, 7)
    assert (late.status, late.event) == ("overdue", "past_due")


def test_the_due_day_itself_is_not_overdue():
    assert fm.classify(finding(due="2026-11-20"), FAIL, NOW, None, 7).status == "open"


# --------------------------------------------------------------------------------------------- the job
class Sink:
    def __init__(self, fail: bool = False):
        self.posts: list[tuple[int, str]] = []
        self.fail = fail

    def comment(self, number: int, body: str) -> str:
        if self.fail:
            raise RuntimeError("HTTP 502")
        self.posts.append((number, body))
        return "url"

    def open_or_comment(self, label: str, title: str, body: str) -> str:
        raise AssertionError("findings only comment on the status issue")


REG = """version: 1
findings:
  - id: A4-CONTROLS
    title: Controls one per signal trade
    owner: program-director
    severity: high
    due: 2026-11-27
    source: test
    check: {fn: controls_to_signal_ratio, params: {max_ratio: 1.0, days: 7}}
  - id: SEC-GITLEAKS
    title: gitleaks hook present
    owner: security-reviewer
    severity: medium
    due: 2026-11-19
    source: test
    check: {fn: manual, params: {}}
  - id: L1-DONE
    title: Done long ago
    owner: ml-researcher
    severity: low
    due: 2026-11-21
    source: test
    check: {fn: manual, params: {done_on: 2026-11-20, evidence: "trial 3439"}}
"""


def job(tmp: Path, rows: list[LearningClose], sink: Any, now: pd.Timestamp = NOW, settings: Any = SETTINGS
        ) -> dict[str, Any]:
    reg = tmp / "findings.yaml"
    if not reg.exists():
        reg.write_text(REG, encoding="utf-8")
    return fm.run_findings_check(tmp, now, settings, sink, register=reg, agents_dir=None,
                                 closes_loader=lambda: LearningCloses(rows=rows, unreadable=[]),
                                 records_loader=dict)


def history(tmp: Path) -> list[tuple[str, str, str | None, int]]:
    con = sqlite3.connect(tmp / "aux.db")
    try:
        return con.execute("SELECT finding_id, status, event, posted FROM findings_history ORDER BY run_ns, finding_id"
                           ).fetchall()
    finally:
        con.close()


BAD = [close(kind="control")] * 3 + [close()]


def test_the_job_stores_every_row_and_posts_one_comment_on_the_status_issue(tmp_path):
    sink = Sink()
    out = job(tmp_path, BAD, sink)
    assert history(tmp_path) == [("A4-CONTROLS", "open", "new", 1), ("L1-DONE", "closed", None, 0),
                                 ("SEC-GITLEAKS", "overdue", "new", 1)]
    assert len(sink.posts) == 1 and sink.posts[0][0] == 34
    body = sink.posts[0][1]
    assert "| new | A4-CONTROLS" in body and "| new | SEC-GITLEAKS" in body and "L1-DONE" not in body
    assert "1 overdue, 1 open, 0 can't check, 1 closed" in body
    assert out["events"] == {"A4-CONTROLS": "new", "SEC-GITLEAKS": "new"}


def test_the_job_posts_at_most_once_a_day_and_carries_new_events_to_the_next_day(tmp_path):
    sink = Sink()
    job(tmp_path, BAD, sink)
    out = job(tmp_path, [close(kind="control"), close()], sink, now=NOW + pd.Timedelta(hours=2))   # A4 closes
    assert len(sink.posts) == 1 and "wait for tomorrow" in out["posted"]
    job(tmp_path, [close(kind="control"), close()], sink, now=NOW + pd.Timedelta(days=1))
    assert len(sink.posts) == 2 and "| closed | A4-CONTROLS" in sink.posts[1][1]
    assert "Still overdue: SEC-GITLEAKS" in sink.posts[1][1]


def test_an_unchanged_register_posts_nothing_the_next_day(tmp_path):
    sink = Sink()
    job(tmp_path, BAD, sink)
    out = job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(days=1))
    assert len(sink.posts) == 1 and out["posted"] == "nothing to announce"


def test_a_failed_post_or_no_token_keeps_the_events_pending_for_the_next_run(tmp_path):
    out = job(tmp_path, BAD, Sink(fail=True))
    assert "post failed" in out["posted"]
    assert job(tmp_path, BAD, None, now=NOW + pd.Timedelta(hours=1))["posted"].startswith("no token: events pending")
    sink = Sink()
    job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(hours=2))
    assert len(sink.posts) == 1 and "| new | A4-CONTROLS" in sink.posts[0][1]
    assert all(posted == 1 for _, _, event, posted in history(tmp_path) if event is not None)


def _notices(tmp: Path) -> list[str]:
    p = tmp / "agent_runs.jsonl"
    return [json.loads(x)["detail"] for x in p.read_text().splitlines()] if p.exists() else []


@pytest.mark.parametrize("sink", [None, Sink(fail=True)])
def test_an_urgent_event_reaches_telegram_once_when_the_issue_post_fails(tmp_path, sink):
    job(tmp_path, BAD, sink)
    told = _notices(tmp_path)
    assert len(told) == 1 and "A4-CONTROLS new" in told[0] and "SEC-GITLEAKS" not in told[0]
    assert "not posted on issue #34" in told[0]
    job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(days=1))
    good = Sink()
    job(tmp_path, BAD, good, now=NOW + pd.Timedelta(days=2))
    assert "| new | A4-CONTROLS" in good.posts[0][1]           # the comment still carries it
    assert len(_notices(tmp_path)) == 1                        # and Telegram does not repeat it


def test_re_running_a_slot_repeats_no_telegram_line_and_keeps_the_date_read(tmp_path):
    job(tmp_path, BAD, None)
    good = Sink()
    job(tmp_path, BAD, good)                                   # the same slot, forced after the token is back
    assert len(good.posts) == 1 and len(_notices(tmp_path)) == 1

    other = tmp_path / "b"
    other.mkdir()
    reg = other / "findings.yaml"
    reg.write_text(STOPPED, encoding="utf-8")
    for github in (Reader(commit={"commit": {"committer": {"date": NOW.isoformat()}}}), Blind()):
        fm.run_findings_check(other, NOW, SETTINGS, None, github, register=reg, agents_dir=None)
    assert fm.latest(other)["CYCLE-STOPPED"].seen_at == NOW


def test_a_stored_row_that_does_not_read_is_replaced_by_a_re_run_of_its_slot(tmp_path):
    job(tmp_path, BAD, None)
    con = sqlite3.connect(tmp_path / "aux.db")
    con.execute("UPDATE findings_history SET body = json_set(body, '$.verdict', 'a_later_word') "
                "WHERE finding_id = 'A4-CONTROLS'")
    con.commit()
    con.close()
    with pytest.raises(ValueError):
        fm.latest(tmp_path)
    job(tmp_path, BAD, None)
    assert fm.latest(tmp_path)["A4-CONTROLS"].status == "open"


def test_a_notice_that_could_not_be_queued_is_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr("goldbot.ops.limits_job.queue_notice", lambda *a, **k: False)
    job(tmp_path, BAD, None)
    monkeypatch.undo()
    job(tmp_path, BAD, None, now=NOW + pd.Timedelta(days=1))
    assert len(_notices(tmp_path)) == 1


def test_telegram_stays_off_on_a_failed_post_when_the_setting_is_off(tmp_path):
    quiet = SETTINGS.model_copy(update={"findings": SETTINGS.findings.model_copy(update={"telegram": False})})
    job(tmp_path, BAD, None, settings=quiet)
    assert _notices(tmp_path) == []


STOPPED = """version: 1
findings:
  - id: CYCLE-STOPPED
    title: The work cycle delivers
    owner: sre
    severity: high
    due: 2026-12-31
    source: test
    check: {fn: github_path_fresh, params: {path: docs/x, max_days: 3}}
"""


def test_a_cycle_that_stops_after_the_github_token_ended_is_told(tmp_path):
    reg = tmp_path / "findings.yaml"
    reg.write_text(STOPPED, encoding="utf-8")

    def day(n: int, github: Any) -> dict[str, Any]:
        return fm.run_findings_check(tmp_path, NOW + pd.Timedelta(days=n), SETTINGS, None, github, register=reg,
                                     agents_dir=None)
    day(0, Reader(commit={"commit": {"committer": {"date": NOW.isoformat()}}}))
    for n in (1, 2, 3):
        assert day(n, Blind())["events"] == {}                 # the date read on day 0 is carried, inside the limit
    assert day(4, Blind())["events"] == {"CYCLE-STOPPED": "regressed"}
    assert day(5, Blind())["events"] == {}
    told = _notices(tmp_path)
    assert len(told) == 1 and "CYCLE-STOPPED regressed" in told[0]


def test_a_high_event_queues_one_telegram_line_and_a_medium_one_does_not(tmp_path):
    job(tmp_path, BAD, Sink())
    rows = [json.loads(x) for x in (tmp_path / "agent_runs.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["role"] == "findings" and "A4-CONTROLS new" in rows[0]["detail"]
    assert "SEC-GITLEAKS" not in rows[0]["detail"]


def test_telegram_stays_off_when_the_setting_is_off(tmp_path):
    quiet = SETTINGS.model_copy(update={"findings": SETTINGS.findings.model_copy(update={"telegram": False})})
    job(tmp_path, BAD, Sink(), settings=quiet)
    assert not (tmp_path / "agent_runs.jsonl").exists()


def test_the_comment_is_scrubbed_of_a_login_like_number(tmp_path):
    rows = [fm.classify(finding(), fc.CheckResult(verdict="fail", reason="account 51234567 over"), NOW, None, 7)]
    assert "51234567" not in fm.comment_body(rows, rows, NOW)


def test_a_status_row_a_newer_release_wrote_still_reads(tmp_path):
    job(tmp_path, BAD, Sink())
    before = fm.latest(tmp_path)
    con = sqlite3.connect(tmp_path / "aux.db")
    rows = con.execute("SELECT finding_id, run_ns, body FROM findings_history").fetchall()
    for fid, ns, body in rows:
        doc = json.loads(body)
        doc["from_a_newer_release"] = 1
        con.execute("UPDATE findings_history SET body = ? WHERE finding_id = ? AND run_ns = ?", (json.dumps(doc), fid, ns))
    con.commit()
    con.close()
    assert fm.latest(tmp_path) == before
    assert fm.stored_latest(tmp_path) == before


def test_a_register_that_does_not_load_fails_the_job(tmp_path):
    (tmp_path / "findings.yaml").write_text(REG.replace("fn: manual", "fn: nope"), encoding="utf-8")
    with pytest.raises(ValueError):
        job(tmp_path, BAD, Sink())


def test_findings_check_is_a_registered_daily_scheduler_job():
    from goldbot.ops.jobs import JOBS
    assert "findings_check" in JOBS
    sched = SETTINGS.scheduler.findings_check
    assert sched.kind == "daily" and sched.run_if_never_run


# --------------------------------------------------------------------------------------------- health and CLI
def _hctx(tmp: Path, now: pd.Timestamp = NOW) -> Any:
    from tests.test_health import make_ctx
    return make_ctx(tmp, now=now)


def test_health_findings_is_absent_until_the_job_has_stored_a_run(tmp_path):
    from goldbot.ops.checks import findings as hf
    assert not hf.findings_stored(_hctx(tmp_path))


def test_health_findings_warns_while_a_high_row_is_past_due_and_not_closed(tmp_path, monkeypatch):
    from goldbot.ops.checks import findings as hf
    reg = tmp_path / "findings.yaml"
    reg.write_text(REG, encoding="utf-8")
    monkeypatch.setattr(fm, "register_path", lambda settings: reg)
    job(tmp_path, BAD, Sink())
    assert hf.findings_stored(_hctx(tmp_path))
    got = hf.check_findings(_hctx(tmp_path))
    assert got.status == "ok" and "1 overdue" in got.reason              # only the medium row is past due
    late = hf.check_findings(_hctx(tmp_path, now=pd.Timestamp("2026-11-28 09:00", tz="UTC")))
    assert late.status == "warn" and "A4-CONTROLS (high, program-director, due 2026-11-27)" in late.reason
    fixed = pd.Timestamp("2026-11-27 12:00", tz="UTC")
    job(tmp_path, [close(kind="control", opened=fixed), close(opened=fixed)], Sink(),
        now=pd.Timestamp("2026-11-28 07:15", tz="UTC"))
    assert hf.check_findings(_hctx(tmp_path, now=pd.Timestamp("2026-11-28 09:00", tz="UTC"))).status == "ok"


def test_health_findings_cannot_check_an_unreadable_register(tmp_path, monkeypatch):
    from goldbot.ops.checks import findings as hf
    monkeypatch.setattr(fm, "register_path", lambda settings: tmp_path / "missing.yaml")
    got = hf.check_findings(_hctx(tmp_path))
    assert got.status == "warn" and got.reason.startswith("can't check")


def test_the_cli_prints_one_line_per_finding_from_the_last_stored_run(tmp_path, capsys):
    job(tmp_path, BAD, Sink())
    assert fm.main(["--state", str(tmp_path), "--register", str(tmp_path / "findings.yaml"), "--stored"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[2].startswith("SEC-GITLEAKS") and out[3].startswith("A4-CONTROLS") and out[4].startswith("L1-DONE")
    assert "1 overdue, 1 open, 0 can't check, 1 closed (3 findings)" in out[-1]


def test_findings_is_a_registered_ops_command():
    from goldbot.ops.commands.registry import find
    assert find("findings") is not None


# --------------------------------------------------------------------------------------------- review round of ee15815e
def test_open_security_rows_are_private_and_name_no_weakness():
    reg = fm.load_register(ROOT / SETTINGS.findings.path)
    sec = [f for f in reg.findings if f.id.startswith("SEC-") or f.owner == "security-reviewer"]
    assert sec and all(f.private for f in sec)
    for f in sec:
        assert "private notes" in f.title
        for word in ("password", "token", "ssh", "root", "email", "branch", "scanning", "tunnel", "mode"):
            assert word not in f.title.lower() and word not in f.source.lower(), (f.id, word)


def test_a_private_row_shows_no_measurement_in_the_comment_or_telegram():
    f = finding().model_copy(update={"private": True})
    rows = [fm.classify(f, fc.CheckResult(verdict="fail", reason="not enabled: secret_scanning"), NOW, None, 7)]
    body = fm.comment_body(rows, rows, NOW)
    assert "secret_scanning" not in body and "see private notes" in body
    assert "secret_scanning" not in (fm.telegram_text(rows) or "")


@pytest.mark.parametrize("line", ["    source: lost 120 gbp", "    source: GBP 120 lost", "    source: 40 pounds a month",
                                  "    source: usd 5 a box"])
def test_money_in_any_case_or_currency_first_is_refused(tmp_path, line):
    with pytest.raises(ValueError, match="not public-safe"):
        fm.load_register(_write(tmp_path, ROW.replace("    source: a test", line)), agents_dir=None)


def test_re_running_the_same_slot_keeps_a_pending_event(tmp_path):
    job(tmp_path, BAD, None)                                   # no token: events pending
    job(tmp_path, BAD, None)                                   # the same slot again (a scheduler retry)
    assert ("A4-CONTROLS", "open", "new", 0) in history(tmp_path)
    sink = Sink()
    job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(days=1))
    assert len(sink.posts) == 1 and "| new | A4-CONTROLS" in sink.posts[0][1]


def test_re_running_a_posted_slot_does_not_post_its_events_again(tmp_path):
    sink = Sink()
    job(tmp_path, BAD, sink)
    job(tmp_path, BAD, sink)                                   # the same slot again after the post
    job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(days=1))
    assert len(sink.posts) == 1


def test_events_are_marked_posted_as_soon_as_the_comment_succeeds(tmp_path, monkeypatch):
    def broken(*a: Any, **k: Any) -> bool:
        raise RuntimeError("disk full")
    monkeypatch.setattr("goldbot.ops.limits_job.queue_notice", broken)
    sink = Sink()
    with pytest.raises(RuntimeError):
        job(tmp_path, BAD, sink)
    job(tmp_path, BAD, sink, now=NOW + pd.Timedelta(days=1))
    assert len(sink.posts) == 1


def test_a_row_never_announced_open_closes_without_an_event():
    unknown = fm.classify(finding(), CANT, NOW, None, 7)
    assert fm.classify(finding(), PASS, NOW + pd.Timedelta(days=1), unknown, 7).event is None


def test_health_findings_warns_on_a_register_that_is_not_yaml(tmp_path, monkeypatch):
    from goldbot.ops.checks import findings as hf
    bad = tmp_path / "findings.yaml"
    bad.write_text("version: 1\nfindings: [\n  {id: : }", encoding="utf-8")
    monkeypatch.setattr(fm, "register_path", lambda settings: bad)
    got = hf.check_findings(_hctx(tmp_path))
    assert got.status == "warn" and got.reason.startswith("can't check")


def _waiver(**kw: Any) -> dict[str, Any]:
    base = {"account": "icm-demo", "arm": "BAD", "since": "2026-11-01T00:00:00Z", "until": "2026-11-30T00:00:00Z",
            "max_net_loss": 15.0, "max_fills_per_day": 3, "max_fills_from": "2026-11-01T00:00:00Z",
            "ruling": "rd 12-01"}
    return base | kw


def _pnl(rows: list[LearningClose], pnl: float) -> list[LearningClose]:
    return [r.model_copy(update={"pnl": pnl}) for r in rows]


def test_bleeding_arms_waiver_passes_a_waived_arm_and_names_it(tmp_path):
    # 6 fills spread over separate days so the per-day fill cap is not what is tested here
    rows = _pnl([close(arm="BAD", r=-0.6, opened=NOW - pd.Timedelta(hours=5 + 24 * i)) for i in range(6)], 0.5)
    got = run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert got.verdict == "pass" and "BAD@icm-demo -0.60 R n 6 waived to 2026-11-30 (rd 12-01; net +3.00 GBP" in (got.value or "")
    other = run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver(arm="X")])
    assert other.verdict == "fail"


def test_bleeding_arms_waiver_is_void_on_expiry_money_stop_or_too_many_fills_a_day(tmp_path):
    spread = [close(arm="BAD", r=-0.6, opened=NOW - pd.Timedelta(hours=5 + 24 * i)) for i in range(6)]
    expired = run("bleeding_arms", ctx(tmp_path, _pnl(spread, 0.5)), max_mean_r=-0.25, min_n=5,
                  waivers=[_waiver(until=str(NOW))])
    assert expired.verdict == "fail" and "waiver void: expired" in (expired.value or "")
    lost = run("bleeding_arms", ctx(tmp_path, _pnl(spread, -2.5)), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert lost.verdict == "fail" and "net -15.00" in (lost.value or "")
    one_day = _pnl([close(arm="BAD", r=-0.6, opened=NOW - pd.Timedelta(hours=5))] * 6, 0.5)
    busy = run("bleeding_arms", ctx(tmp_path, one_day), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert busy.verdict == "fail" and "6 fills on" in (busy.value or "")
    # fills before max_fills_from do not count toward the per-day cap
    calm = run("bleeding_arms", ctx(tmp_path, one_day), max_mean_r=-0.25, min_n=5,
               waivers=[_waiver(max_fills_from=str(NOW))])
    assert calm.verdict == "pass"


def test_a_void_waiver_fails_even_when_the_arm_is_above_the_floor_or_under_min_n(tmp_path):
    good = _pnl([close(arm="BAD", r=0.2, opened=NOW - pd.Timedelta(hours=5 + 24 * i)) for i in range(6)], -2.5)
    got = run("bleeding_arms", ctx(tmp_path, good), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert got.verdict == "fail" and "BAD@icm-demo waiver void: net -15.00" in (got.value or "")
    busy = _pnl([close(arm="BAD", r=0.2, opened=NOW - pd.Timedelta(hours=5))] * 4, 0.5)
    got = run("bleeding_arms", ctx(tmp_path, busy), max_mean_r=-0.25, min_n=30, waivers=[_waiver()])
    assert got.verdict == "fail" and "4 fills on" in (got.value or "")
    # an expired waiver on an arm that is not bleeding is no failure
    assert run("bleeding_arms", ctx(tmp_path, good), max_mean_r=-0.25, min_n=5,
               waivers=[_waiver(until=str(NOW))]).verdict == "pass"


def test_the_waiver_net_reads_the_whole_ledger_from_since_not_the_check_window(tmp_path):
    old = _pnl([close(arm="BAD", r=0.2, opened=NOW - pd.Timedelta(days=20))], -14.0)
    recent = _pnl([close(arm="BAD", r=0.2, opened=NOW - pd.Timedelta(hours=5))], -1.5)
    got = run("bleeding_arms", ctx(tmp_path, old + recent), max_mean_r=-0.25, min_n=5, days=14,
              waivers=[_waiver(since="2026-10-25T00:00:00Z", until="2026-11-25T00:00:00Z", max_fills_from="2026-10-25T00:00:00Z")])
    assert got.verdict == "fail" and "net -15.50" in (got.value or "")


def test_the_waiver_refuses_a_foreign_currency_and_duplicate_waivers(tmp_path):
    rows = [r.model_copy(update={"currency": "USD"}) for r in _pnl([close(arm="BAD", r=0.2)], 1.0)]
    got = run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert got.verdict == "fail" and "P&L in USD, not GBP" in (got.value or "")
    with pytest.raises(ValueError, match="more than one waiver"):
        run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver(), _waiver()])


def test_the_waiver_is_void_on_a_fill_without_pnl_and_refuses_bad_dates(tmp_path):
    rows = [close(arm="BAD", r=0.2, opened=NOW - pd.Timedelta(hours=5 + 24 * i)) for i in range(2)]
    got = run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver()])
    assert got.verdict == "fail" and "net unknown: 2 closed fill(s) without P&L" in (got.value or "")
    for bad in ({"until": "2026-10-31T00:00:00Z"}, {"until": "2026-12-30T00:00:00Z"},
                {"max_fills_from": "2026-10-01T00:00:00Z"}):
        with pytest.raises(ValueError, match="bleeding_arms waiver"):
            run("bleeding_arms", ctx(tmp_path, rows), max_mean_r=-0.25, min_n=5, waivers=[_waiver(**bad)])
