"""R140: the feedback-loop health check (goldbot/ops/checks/loop.py) fails when a feedback writer is stale or failing,
reports "can't check" (never a pass) on unreadable state, and the daily loop_check job opens a `ci-loop` issue."""
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd

from goldbot.ops import health
from goldbot.ops.checks import loop
from goldbot.research.daily_review import VariantProposal, WeeklyRollup, mark_weekly_consumed, weekly_path
from tests.test_health import SETTINGS, make_ctx, write

NOW = pd.Timestamp("2026-11-11 14:00", tz="UTC")          # Wednesday
FORBIDDEN = ("failed: HTTP 403 on POST uploads.github.com/repos/o/r/releases/404493121/assets: the keyring "
             "`github-token` lacks the fine-grained permission 'Contents: Read and write'")


def _job(finished: pd.Timestamp | None, *, ok: bool | None = True, result: dict[str, Any] | None = None,
         error: str | None = None) -> dict[str, Any]:
    return {"last_started": finished.isoformat() if finished is not None else None,
            "last_finished": finished.isoformat() if finished is not None else None,
            "last_ok": ok, "last_error": error, "last_result": result, "failures": 0 if ok is not False else 1}


def _scheduler(tmp: Path, **jobs: dict[str, Any]) -> None:
    write(tmp / "scheduler.json", {"ts": NOW.isoformat(), "jobs": jobs})


def _weights(tmp: Path, **runs: pd.Timestamp | None) -> None:
    con = sqlite3.connect(tmp / "aux.db")
    con.execute("CREATE TABLE exploration_broker_weights (broker TEXT, run_ns INTEGER)")
    con.execute("CREATE TABLE exploration_obs (broker TEXT, taken INTEGER, exit_ns INTEGER)")
    for broker, ts in runs.items():
        con.execute("INSERT INTO exploration_obs VALUES (?, 1, ?)", (broker, int((NOW - pd.Timedelta("5D")).value)))
        if ts is not None:
            con.execute("INSERT INTO exploration_broker_weights VALUES (?, ?)", (broker, int(ts.value)))
    con.commit()
    con.close()


def _reviews(tmp: Path, *days: str) -> None:
    for d in days:
        write(tmp / "aux" / "daily_review" / f"{d}.json", {"day": d})


def _healthy(tmp: Path) -> None:
    review = NOW.normalize() + pd.Timedelta("6h15min")
    _scheduler(tmp, daily_review=_job(review, result={"day": "2026-11-10"}),
               research_director=_job(NOW - pd.Timedelta("4D"), result={"registry_sync": 206}))
    _weights(tmp, icm=NOW - pd.Timedelta("15h"), vantage=NOW - pd.Timedelta("15h"))
    _reviews(tmp, "2026-11-10", "2026-11-09", "2026-11-08")
    write(weekly_path(tmp, "2026-11-08"), json.loads(WeeklyRollup(week_ending="2026-11-08",
                                                                  generated_utc=NOW - pd.Timedelta("2D")).model_dump_json()))


def _check(tmp: Path, now: pd.Timestamp = NOW) -> health.Check:
    return loop.check_feedback_loop(make_ctx(tmp, now=now))


def test_healthy_loop_passes(tmp_path):
    _healthy(tmp_path)
    c = _check(tmp_path)
    assert c.status == "ok", c.reason
    assert c.name == "feedback_loop"


def test_registry_sync_403_fails_the_check(tmp_path):
    _healthy(tmp_path)
    _scheduler(tmp_path, daily_review=_job(NOW.normalize() + pd.Timedelta("6h15min")),
               cpcv_quarterly=_job(NOW - pd.Timedelta("10D"), result={"registry_sync": 206}),
               monthly_research=_job(NOW - pd.Timedelta("9D"), result={"registry_sync": {"before": FORBIDDEN}}))
    c = _check(tmp_path)
    assert c.status == "fail"
    assert "registry" in c.reason and "403" in c.reason
    assert "404493121" not in c.reason                    # ids scrubbed: the text goes to a public issue


def test_registry_sync_superseded_failure_is_not_reported(tmp_path):
    _healthy(tmp_path)                                    # research_director (newer) synced after the 403
    _scheduler(tmp_path, daily_review=_job(NOW.normalize() + pd.Timedelta("6h15min")),
               monthly_research=_job(NOW - pd.Timedelta("9D"), result={"registry_sync": FORBIDDEN}),
               research_director=_job(NOW - pd.Timedelta("4D"), result={"registry_sync": 206}))
    assert _check(tmp_path).status == "ok"


def test_registry_outbox_unpublished_for_36h_fails(tmp_path):
    _healthy(tmp_path)
    box = tmp_path / "registry_outbox"
    box.mkdir()
    entry = box / "b17fc166242b390f.jsonl"
    entry.write_text('{"ts": "x"}\n')
    old = (NOW - pd.Timedelta("6D")).timestamp()
    os.utime(entry, (old, old))
    c = _check(tmp_path)
    assert c.status == "fail" and "registry_publish.sh" in c.reason
    os.utime(entry, (NOW.timestamp() - 3600, NOW.timestamp() - 3600))
    assert _check(tmp_path).status == "ok"


def test_registry_outbox_pending_since_marker_wins_over_mtime(tmp_path):
    """A newer payload replaces the file (new mtime); the marker keeps how long rows have waited."""
    from goldbot.research.registry_sync import _outbox_clear, _outbox_write
    box = tmp_path / "registry_outbox"
    _outbox_write(box, [{"ts": "a"}])
    since = loop.outbox_pending_since(box)
    assert since is not None
    _outbox_write(box, [{"ts": "a"}, {"ts": "b"}])
    assert loop.outbox_pending_since(box) == since
    _outbox_clear(box)
    assert loop.outbox_pending_since(box) is None


def test_health_fails_while_outbox_rows_are_missing_and_turns_ok_once_the_daily_check_finds_them_released(tmp_path,
                                                                                                         monkeypatch):
    """Incident 2026-11-18: the brain re-checks the release daily (job `registry_outbox`) and clears the outbox when
    the release holds its rows, so health does not wait for the weekly sync after the Mac published."""
    from goldbot.research import registry_sync as rs
    from goldbot.research.registry import TrialRegistry
    _healthy(tmp_path)
    local = tmp_path / "research_registry.jsonl"
    TrialRegistry(local).record(agent_id="k", family="learning", config={"x": 1}, feature_version="f1",
                                rationale="t", results={})
    rs._outbox_write(tmp_path / rs.OUTBOX, rs.read_rows(local))
    (tmp_path / rs.OUTBOX / rs.OUTBOX_SINCE).write_text((NOW - pd.Timedelta("4D")).isoformat() + "\n")
    monkeypatch.setattr(rs, "pull_stamped", lambda t, bootstrap=False: ([], (1, "t", 1, "d")))
    assert rs.check_outbox(object(), local)["outbox"] == "waiting"  # type: ignore[arg-type]
    c = _check(tmp_path)
    assert c.status == "fail" and "registry rows waiting" in c.reason
    monkeypatch.setattr(rs, "pull_stamped", lambda t, bootstrap=False: (rs.read_rows(local), (1, "t", 1, "d")))
    assert rs.check_outbox(object(), local)["outbox"] == "cleared"  # type: ignore[arg-type]
    assert _check(tmp_path).status == "ok"


def test_weights_older_than_36h_fail_closed(tmp_path):
    _healthy(tmp_path)
    (tmp_path / "aux.db").unlink()
    _weights(tmp_path, icm=NOW - pd.Timedelta("40h"), vantage=NOW - pd.Timedelta("15h"))
    c = _check(tmp_path)
    assert c.status == "fail" and "icm" in c.reason and "weights" in c.reason
    (tmp_path / "aux.db").unlink()
    _weights(tmp_path, icm=NOW - pd.Timedelta("15h"), vantage=None)     # a broker that trades but never got weights
    c = _check(tmp_path)
    assert c.status == "fail" and "vantage" in c.reason


def test_weights_age_skips_the_weekend(tmp_path):
    """The learner runs Mon-Fri: Friday's weights are fresh on Monday morning, and stale by Tuesday midday."""
    _healthy(tmp_path)
    (tmp_path / "aux.db").unlink()
    friday = pd.Timestamp("2026-11-06 23:10", tz="UTC")
    _weights(tmp_path, icm=friday)
    def weights(now: pd.Timestamp) -> str:
        return next(i.verdict for i in loop.loop_items(tmp_path, now, SETTINGS) if i.writer == "weights")
    assert weights(pd.Timestamp("2026-11-09 12:00", tz="UTC")) == "ok"           # Monday: 12.8 weekday hours
    assert weights(pd.Timestamp("2026-11-10 13:00", tz="UTC")) == "fail"         # Tuesday: Monday's run missed


def test_unreadable_state_reports_cant_check(tmp_path):
    _healthy(tmp_path)
    (tmp_path / "aux.db").write_bytes(b"not a database" * 100)
    (tmp_path / "scheduler.json").write_text("{")
    c = _check(tmp_path)
    assert c.status != "ok"
    assert "can't check" in c.reason
    assert c.name.startswith(health.NOTIFY_ON_WARN)        # a warn still reaches the owner


def test_daily_review_missing_for_its_slot_fails(tmp_path):
    _healthy(tmp_path)
    (tmp_path / "aux" / "daily_review" / "2026-11-10.json").unlink()
    c = _check(tmp_path, NOW + pd.Timedelta("6h"))         # past the 06:15 slot's 12 h grace
    assert c.status == "fail" and "2026-11-10" in c.reason


def test_weekly_review_missing_fails(tmp_path):
    _healthy(tmp_path)
    weekly_path(tmp_path, "2026-11-08").unlink()
    c = _check(tmp_path)
    assert c.status == "fail" and "weekly-2026-11-08" in c.reason


def test_weekly_proposals_unread_fail_until_consumed_while_their_reader_is_scheduled(tmp_path, monkeypatch):
    from goldbot.ops import jobs
    monkeypatch.setitem(jobs.JOBS, loop.PROPOSALS_READER, lambda ctx, slot: {})
    _healthy(tmp_path)
    week = WeeklyRollup(week_ending="2026-11-01", generated_utc=NOW - pd.Timedelta("9D"),
                        proposals=[VariantProposal(title="t", rationale="r")])
    write(weekly_path(tmp_path, "2026-11-01"), json.loads(week.model_dump_json()))
    c = _check(tmp_path)
    assert c.status == "fail" and "weekly-2026-11-01" in c.reason and "unread" in c.reason
    mark_weekly_consumed(tmp_path, "weekly-2026-11-01.json", by="research_director", now=NOW)
    assert _check(tmp_path).status == "ok"


def test_errored_job_fails(tmp_path):
    _healthy(tmp_path)
    doc = json.loads((tmp_path / "scheduler.json").read_text())
    doc["jobs"]["nightly_costs"] = _job(NOW - pd.Timedelta("15h"), ok=False, error="boom at 10.0.0.1\nmore")
    write(tmp_path / "scheduler.json", doc)
    c = _check(tmp_path)
    assert c.status == "fail" and "nightly_costs" in c.reason and "10.0.0.1" not in c.reason


def test_a_self_retrain_run_with_one_broker_errored_inside_fails_the_jobs_line(tmp_path):
    _healthy(tmp_path)
    doc = json.loads((tmp_path / "scheduler.json").read_text())
    doc["jobs"]["self_retrain"] = _job(NOW - pd.Timedelta("3D"), result={
        "brokers": {"icm": {"run_id": "r", "labels": 812}, "vantage": {"error": "LabelsMissing", "demoted": 2}},
        "health": "WARN: self-retrain run failed"})
    write(tmp_path / "scheduler.json", doc)
    items = {i.writer: i for i in loop.loop_items(tmp_path, NOW, None)}
    assert items["jobs"].verdict == "fail", items["jobs"]
    assert "self_retrain" in items["jobs"].reason and "vantage" in items["jobs"].reason
    assert "LabelsMissing" in items["jobs"].reason and "icm" not in items["jobs"].reason
    assert _check(tmp_path).status == "fail"


def test_a_job_whose_result_carries_a_top_level_error_or_errors_fails_the_jobs_line(tmp_path):
    results: list[dict[str, Any]] = [{"error": "keyring locked at 10.0.0.1"}, {"errors": ["a: timeout"], "done": 3}]
    for n, result in enumerate(results):
        tmp = tmp_path / str(n)
        tmp.mkdir()
        _healthy(tmp)
        doc = json.loads((tmp / "scheduler.json").read_text())
        doc["jobs"]["setup"] = _job(NOW - pd.Timedelta("1h"), result=result)
        write(tmp / "scheduler.json", doc)
        item = {i.writer: i for i in loop.loop_items(tmp, NOW, None)}["jobs"]
        assert item.verdict == "fail" and "setup" in item.reason, (result, item)
        assert "10.0.0.1" not in item.reason


def test_a_result_with_an_empty_error_field_is_not_a_failure(tmp_path):
    _healthy(tmp_path)
    doc = json.loads((tmp_path / "scheduler.json").read_text())
    doc["jobs"]["setup"] = _job(NOW - pd.Timedelta("1h"), result={"error": None, "errors": [],
                                                                    "brokers": {"icm": {"error": ""}}})
    write(tmp_path / "scheduler.json", doc)
    assert {i.writer: i for i in loop.loop_items(tmp_path, NOW, None)}["jobs"].verdict == "ok"


def test_registered_in_the_health_report(tmp_path):
    _healthy(tmp_path)
    names = [c.name for c in health.run_checks(make_ctx(tmp_path, now=NOW)).checks]
    assert "feedback_loop" in names
    assert health.check_feedback_loop is loop.check_feedback_loop


class Sink:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def comment(self, number: int, body: str) -> str:
        raise AssertionError("loop_check never comments on a numbered issue")

    def open_or_comment(self, label: str, title: str, body: str) -> str:
        self.calls.append((label, title, body))
        return "https://example.invalid/1"


def test_loop_job_opens_a_ci_loop_issue_once_a_day(tmp_path):
    _healthy(tmp_path)
    _scheduler(tmp_path, daily_review=_job(NOW.normalize() + pd.Timedelta("6h15min")),
               monthly_research=_job(NOW - pd.Timedelta("1D"), result={"registry_sync": FORBIDDEN}))
    sink = Sink()
    out = loop.run_loop_check(tmp_path, NOW, SETTINGS, sink)
    assert out["status"] == "fail" and out["posted"] == "posted"
    assert len(sink.calls) == 1
    label, title, body = sink.calls[0]
    assert label == "ci-loop" and "403" in body and "404493121" not in body
    loop.run_loop_check(tmp_path, NOW + pd.Timedelta("1h"), SETTINGS, sink)
    assert len(sink.calls) == 1                           # once a day


def test_loop_job_posts_nothing_when_healthy_and_keeps_text_without_a_token(tmp_path):
    _healthy(tmp_path)
    sink = Sink()
    assert loop.run_loop_check(tmp_path, NOW, SETTINGS, sink)["status"] == "ok"
    assert sink.calls == []
    _scheduler(tmp_path, monthly_research=_job(NOW - pd.Timedelta("1D"), result={"registry_sync": FORBIDDEN}))
    out = loop.run_loop_check(tmp_path, NOW, SETTINGS, None)
    assert out["posted"] == "outbox"


def test_job_errors_mask_hostnames_emails_and_urls_but_keep_python_names():
    """Security review of d8d1e14a: the jobs line reaches a public issue. A dotted DNS name ending in a known TLD
    (loop.HOST_TLDS), an email and a scheme://host URL read <host>; qualified Python names, quoted keys and decimals
    stay readable."""
    got = loop._clean("ConnectError: brain.vcn.oraclevcn.com refused; mail ops+x@example.org; "
                      "GET https://api.github.com/repos/o/r failed")
    assert "oraclevcn" not in got and "example.org" not in got and "api.github.com" not in got, got
    assert got.count("<host>") == 3, got
    for keep in ("KeyError: 'arm_id' in goldbot.ops.jobs.self_retrain", "ratio 0.75 of 1.5", "pd.Timestamp.now",
                 "self.app.config", "settings.local.yaml", "jobs.py line 12"):
        assert loop._clean(keep) == keep
    assert loop._clean("at 10.0.0.1 id 1234567") == "at <host> id <n>"


def _nightly(tmp: Path, monkeypatch: Any, learn: dict[str, Any], snapshots: Exception | None) -> dict[str, Any]:
    from types import SimpleNamespace

    from goldbot.ops import jobs

    def fake_snapshots(ctx: Any, slot: Any) -> dict[str, Any]:
        if snapshots is not None:
            raise snapshots
        return {"written": 3}
    monkeypatch.setattr(jobs, "exploration_learn", lambda ctx, slot: learn)
    monkeypatch.setattr(jobs, "feature_snapshots", fake_snapshots)
    ctx = SimpleNamespace(settings=SimpleNamespace(research=SimpleNamespace(cost_window_days=7, fills_window_days=7)),
                          accounts=[], upload_costs=None, state_dir=tmp)
    return jobs.nightly_costs(ctx, NOW)  # type: ignore[arg-type]


def test_nightly_costs_nested_failures_reach_a_top_level_errors_list_and_fail_the_jobs_line(tmp_path, monkeypatch):
    """Code review of d8d1e14a (MEDIUM): nightly_costs nests its failures (exploration.brokers.<b>.error,
    exploration.error, exploration.label_void.error, feature_snapshots.error); the job lists them in a top-level
    `errors`, so the generic jobs line FAILs on them. A clean night has no `errors` key and stays ok."""
    learn = {"labelled": 4, "brokers": {"icm": {"arms": 3}, "vantage": {"error": "KeyError"}},
             "label_void": {"error": "label_void:OperationalError"}, "replay_v2": {"error": None}}
    out = _nightly(tmp_path, monkeypatch, learn, RuntimeError("disk at 10.0.0.1"))
    assert out["errors"] == ["exploration.brokers.vantage: KeyError",
                             "exploration.label_void: label_void:OperationalError",
                             "feature_snapshots: RuntimeError"]
    _healthy(tmp_path)
    doc = json.loads((tmp_path / "scheduler.json").read_text())
    doc["jobs"]["nightly_costs"] = _job(NOW - pd.Timedelta("8h"), result=json.loads(json.dumps(out, default=str)))
    write(tmp_path / "scheduler.json", doc)
    item = {i.writer: i for i in loop.loop_items(tmp_path, NOW, None)}["jobs"]
    assert item.verdict == "fail" and "nightly_costs" in item.reason and "vantage" in item.reason, item

    top = _nightly(tmp_path, monkeypatch, {"error": "evidence_exclusions:ValueError"}, None)
    assert top["errors"] == ["exploration: evidence_exclusions:ValueError"]
    clean = _nightly(tmp_path, monkeypatch, {"labelled": 4, "brokers": {"icm": {"arms": 3}}, "label_void": {}}, None)
    assert "errors" not in clean


def _replay_v2(error: str | None) -> dict[str, Any]:
    """exploration_learn's replay_v2 block as it builds it (goldbot/ops/jobs.py)."""
    return {"labelled": {}, "cost_model": {"icm": "v2-2026-12-01"}, "legs": {"icm": {"entry": 40, "stop": 12}},
            "entry_at_quote_share": {"icm": 0.31}, "legs_excluded": {"stop_no_bar": 0}, "synthetic_stop_fills": {},
            "error": error}


def _account_row(**extra: Any) -> dict[str, Any]:
    """One account's row of nightly_costs as it builds it."""
    return {"ticks": 120_000, "fills": 300, "probe_fills": 14, "round_trip_usd": {"asia": 0.2, "london": 0.18,
                                                                                 "newyork": 0.19},
            "swap_measured": True, "commission_measured": True, "spread_profile_days": 12, **extra}


def test_a_replay_v2_failure_and_a_classifier_failure_reach_the_top_level_errors_in_short_form(tmp_path, monkeypatch):
    """quant MED-2 follow-up 2026-12-02: exploration.replay_v2.error (r2 is failure-isolated, so the run was ok) and an
    account's classifier_error are listed too: the reason as the job tags it, the classifier's as its exception type
    only. A clean night (replay_v2.error None, no classifier_error) still has no `errors`."""
    from goldbot.ops import jobs
    learn = {"labelled": {"icm-demo": 4}, "no_bars": [], "cost_model": {"icm": "v1"}, "stamped": 0, "unkeyed": 0,
             "evidence_exclusions": 0, "brokers": {"icm": {"arms": 3}}, "label_void": {"voided": 0},
             "replay_v2": _replay_v2("icm-probe:KeyError"), "no_entry_bar": {"r1": {}, "r2": {}}}
    out = _nightly(tmp_path, monkeypatch, learn, None)
    assert out["errors"] == ["exploration.replay_v2: icm-probe:KeyError"]
    night = {"icm-demo": _account_row(classifier_error="OSError: classifier file unreadable or invalid"),
             "icm-probe": _account_row(account_class="ecn", classifier_reason="spread"),
             "exploration": {**learn, "replay_v2": _replay_v2("ledger_legs:RuntimeError")},
             "feature_snapshots": {"written": 3}}
    assert jobs.nightly_errors(night) == ["exploration.replay_v2: ledger_legs:RuntimeError", "icm-demo.classifier: OSError"]
    quiet = {"icm-demo": _account_row(), "exploration": {**learn, "replay_v2": _replay_v2(None)},
             "feature_snapshots": {"written": 3}}
    assert jobs.nightly_errors(quiet) == []
