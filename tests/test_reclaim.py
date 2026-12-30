"""P9-RECLAIM-EXPECTED: a reclaimed MT5 box reads `reclaimed:<account>` in health, never a FAIL and never a page.

The brain cannot ask the provider whether an instance is gone (no provider credentials on the brain, by design), and
an unreachable bridge alone is a crash as often as a reclaim. So the state is two facts together: an operator marker
(`python -m goldbot.ops.reclaim mark`, set after the read-only provider query, RUNBOOK 0.3f) AND the bridge not
answering. A marker on a bridge that answers WARNs and judges the account as usual, so it can never hide a live box.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from goldbot.ops import health, reclaim
from goldbot.ops.checks import checkout_drift
from goldbot.ops.checks import reclaim as reclaim_check
from goldbot.ops.health import AccountRef
from tests.test_health import NOW, ago, healthy_state, make_ctx, write

B = "icm-b"


def _ctx(tmp_path: Path, *, down: set[str], live: bool = False, **kw):
    urls = {f"mt5-bridge-url-{a}": f"http://127.0.0.1:{18800 + i}" for i, a in enumerate(("icm-demo", B))}
    port_of = {v: k.removeprefix("mt5-bridge-url-") for k, v in urls.items()}
    secrets = {"telegram-bot-token", "mt5-icm-demo", f"mt5-{B}", "deadman-url", "anthropic-api-key", "github-token"}

    def get_secret(k: str) -> str | None:
        if k in urls:
            return urls[k]
        if k == "deadman-url":
            return "https://hc-ping.com/abc"
        return "s3cr3t" if k in secrets else None

    return make_ctx(tmp_path, get_secret=get_secret,
                    accounts=[AccountRef(account_id="icm-demo"), AccountRef(account_id=B, live=live)],
                    bridge_probe=lambda url: "connection refused" if port_of[url] in down else None, **kw)


def _lost_engine(tmp_path: Path, rows: list[dict], age_s: float = 3 * 3600, **kw) -> None:
    write(tmp_path / f"engine_{B}.json", {"account": B, "ts": ago(age_s), "stage": "normal", "open_positions": len(rows),
                                         "open_risk_positions": rows, **kw})


def _rows(report: health.HealthReport, account: str) -> list[health.Check]:
    return [c for c in report.checks if c.name.endswith(f":{account}")]


# ------------------------------------------------------------------------------------------------ the marker
def test_mark_show_clear_round_trip(tmp_path):
    r = reclaim.mark(tmp_path, B, "provider-terminated", box="probe2", now=NOW)
    assert r.account == B and r.cause == "provider-terminated" and r.box == "probe2"
    assert reclaim.marked(tmp_path) == {B: r}
    assert oct((tmp_path / reclaim.RECLAIM_FILE).stat().st_mode & 0o777) == "0o600"
    assert reclaim.clear(tmp_path, B) is True and reclaim.marked(tmp_path) == {}
    assert reclaim.clear(tmp_path, B) is False


@pytest.mark.parametrize("cause, box", [("deleted by me", None), ("provider-terminated", "10.0.0.1"),
                                        ("provider-terminated", "Probe 2"), ("provider-terminated", "x" * 40)])
def test_the_marker_takes_only_fixed_causes_and_box_names_never_an_address(tmp_path, cause, box):
    with pytest.raises(ValueError):
        reclaim.mark(tmp_path, B, cause, box=box, now=NOW)


def test_no_file_reads_as_no_marker_and_is_not_created(tmp_path):
    assert reclaim.marked(tmp_path) == {}
    assert not (tmp_path / reclaim.RECLAIM_FILE).exists()


def test_the_cli_refuses_an_account_accounts_yaml_does_not_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(reclaim, "_listed", lambda: {"icm-demo", B})
    assert reclaim.main(["mark", "nope", "--cause", "provider-terminated", "--state-dir", str(tmp_path)]) == 2
    assert reclaim.main(["mark", B, "--cause", "provider-terminated", "--box", "probe2",
                         "--state-dir", str(tmp_path)]) == 0
    assert reclaim.main(["show", "--state-dir", str(tmp_path)]) == 0
    assert "probe2" in capsys.readouterr().out
    assert reclaim.main(["clear", B, "--state-dir", str(tmp_path)]) == 0


# ------------------------------------------------------------------------------------------------ health
def test_marked_and_unreachable_reads_reclaimed_ok_and_drops_the_accounts_other_checks(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [])
    reclaim.mark(tmp_path, B, "provider-terminated", box="probe2", now=NOW - pd.Timedelta(hours=2))
    rep = health.run_checks(_ctx(tmp_path, down={B}))
    rows = _rows(rep, B)
    assert [c.name for c in rows] == [f"reclaimed:{B}"]
    c = rows[0]
    assert c.status == "ok" and "0 open positions" in c.reason and "RUNBOOK 0.3f" in c.reason
    assert "proven" in c.reason                                      # rebuild only after a strategy is proven
    assert not any(x.status == "fail" for x in rep.checks if B in x.name)
    assert any(x.name == "engine:icm-demo" for x in rep.checks)      # the surviving account is judged as before


def test_open_positions_with_a_broker_stop_and_target_are_proven_protected(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [{"position_id": 7, "sl": 2600.0, "tp": 2700.0}, {"position_id": 8, "sl": 2590.0, "tp": 2710.0}])
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW)
    c = (health.check_reclaimed(_ctx(tmp_path, down={B})) or [])[0]
    assert c.status == "ok" and "2 open position(s), each with a broker stop and target" in c.reason


@pytest.mark.parametrize("rows, why", [
    ([{"position_id": 7, "sl": 2600.0, "tp": None}], "7 without a target"),
    ([{"position_id": 7, "sl": None, "tp": 2700.0}], "7 without a stop"),
    ([{"position_id": 7, "sl": 2600.0}], "7 without a target"),              # an engine before `tp` was published
])
def test_an_unproven_position_warns_and_is_told(tmp_path, rows, why):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, rows)
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW)
    c = (health.check_reclaimed(_ctx(tmp_path, down={B})) or [])[0]
    assert c.status == "warn" and why in c.reason and "MT5" in c.reason
    assert health._alerting(c.name, c.status) and not health.alerts_at_once(c)


def test_a_real_money_account_with_an_unproven_position_fails(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [{"position_id": 7, "sl": 2600.0}])
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW)
    c = (health.check_reclaimed(_ctx(tmp_path, down={B}, live=True)) or [])[0]
    assert c.status == "fail"


def test_a_real_money_account_with_proven_protection_still_fails_critical(tmp_path):
    """Security S1 / trading-safety LOW-3 (review 2026-12-16): on real money no bridge means the time and weekend
    exits and the kill switch cannot act, so a broker stop and target are not enough to read OK."""
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [{"position_id": 7, "sl": 2600.0, "tp": 2700.0}])
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW)
    c = (health.check_reclaimed(_ctx(tmp_path, down={B}, live=True)) or [])[0]
    assert c.status == "fail" and c.reason.startswith("CRITICAL: ")
    assert "real money with no bridge: time/weekend exits and the kill switch cannot act" in c.reason


def test_a_reclaimed_real_money_account_keeps_its_per_account_checks(tmp_path):
    """A marker never hides a real-money account: its bridge, engine and other per-account rows are still judged,
    and its bridge outage record is kept so the outage keeps paging."""
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [])
    reclaim.mark(tmp_path, B, "provider-terminated", box="probe2", now=NOW)
    ctx = _ctx(tmp_path, down={B}, live=True)
    assert reclaim_check.reclaimed_accounts(ctx) == frozenset() and reclaim_check.reclaimed_boxes(ctx) == frozenset()
    names = {c.name for c in _rows(health.run_checks(ctx), B)}
    assert {f"reclaimed:{B}", f"bridge:{B}", f"engine:{B}"} <= names, names


def test_an_engine_still_running_on_a_reclaimed_account_warns_until_stopped(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [], age_s=30)
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW)
    c = (health.check_reclaimed(_ctx(tmp_path, down={B})) or [])[0]
    assert c.status == "warn" and f"goldbot-engine@{B}" in c.reason


def test_a_marker_on_a_bridge_that_answers_warns_and_the_account_is_judged_as_usual(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [], age_s=30)
    reclaim.mark(tmp_path, B, "provider-stopped", now=NOW)
    rep = health.run_checks(_ctx(tmp_path, down=set()))
    names = [c.name for c in _rows(rep, B)]
    assert f"reclaimed:{B}" in names and f"engine:{B}" in names and f"bridge:{B}" in names
    c = next(c for c in rep.checks if c.name == f"reclaimed:{B}")
    assert c.status == "warn" and "bridge answers" in c.reason and "reclaim clear" in c.reason


def test_an_unmarked_bridge_outage_still_pages(tmp_path):
    healthy_state(tmp_path)
    ctx = _ctx(tmp_path, down={B})
    health.check_bridge(ctx, B)
    later = _ctx(tmp_path, down={B}, now=NOW + pd.Timedelta(minutes=6))
    got = health.check_bridge(later, B)
    assert got is not None and got.status == "fail"
    assert health.check_reclaimed(later) is None


def test_a_reclaim_forgets_the_bridge_outage_so_the_rebuilt_bridge_starts_clean(tmp_path):
    healthy_state(tmp_path)
    _lost_engine(tmp_path, [])
    health.check_bridge(_ctx(tmp_path, down={B}), B)
    health.check_bridge(_ctx(tmp_path, down={B}, now=NOW + pd.Timedelta(minutes=6)), B)   # FAIL recorded
    reclaim.mark(tmp_path, B, "provider-terminated", now=NOW + pd.Timedelta(minutes=10))
    health.run_checks(_ctx(tmp_path, down={B}, now=NOW + pd.Timedelta(minutes=11)))
    reclaim.clear(tmp_path, B)
    back = health.check_bridge(_ctx(tmp_path, down=set(), now=NOW + pd.Timedelta(hours=2)), B)
    assert back is not None and back.status == "ok"


def test_a_torn_marker_file_judges_every_account_as_usual(tmp_path):
    healthy_state(tmp_path)
    (tmp_path / reclaim.RECLAIM_FILE).write_bytes(b"not a database")
    rep = health.run_checks(_ctx(tmp_path, down={B}))
    assert any(c.name == f"bridge:{B}" for c in rep.checks)
    assert not any(c.name.startswith("reclaimed:") for c in rep.checks)


def test_the_reclaimed_boxs_drift_line_is_skipped(tmp_path, monkeypatch):
    healthy_state(tmp_path)
    conf = tmp_path / "drift.conf"
    conf.write_text("Host goldbot-drift-probe2\nHost goldbot-drift-icm2\n")
    monkeypatch.setattr(checkout_drift, "DRIFT_SSH_CONFIG", conf)
    seen: list[str] = []

    def fetch(alias: str, *a, **k) -> bytes:
        seen.append(alias)
        raise checkout_drift.CantCheck("ssh failed")
    monkeypatch.setattr(checkout_drift, "fetch_report", fetch)
    checkout_drift._MT5_CACHE.clear()
    checkout_drift._RAW_CACHE.clear()
    reclaim.mark(tmp_path, B, "provider-terminated", box="probe2", now=NOW)
    got = health.check_checkout_drift_mt5(_ctx(tmp_path, down={B})) or []
    assert [c.name for c in got] == ["checkout_drift:mt5:icm2"] and seen == ["goldbot-drift-icm2"]


def test_reclaimed_rows_are_told_on_warn_only():
    assert health._alerting(f"reclaimed:{B}", "warn") and not health._alerting(f"reclaimed:{B}", "ok")


def test_the_marker_table_is_the_outage_databases(tmp_path):
    reclaim.mark(tmp_path, B, "provider-reclaimed", now=NOW)
    con = sqlite3.connect(tmp_path / reclaim.RECLAIM_FILE)
    assert con.execute("SELECT account, cause FROM host_reclaim").fetchall() == [(B, "provider-reclaimed")]


def test_a_box_listed_under_its_accounts_name_is_skipped_too_without_an_ssh(tmp_path, monkeypatch):
    """The brain's drift list names boxes by account while the records name them by alias (found 2026-12-30: three
    standing "can't check" lines, an ssh per box every 10 min)."""
    from goldbot.ops.checks import mt5_terminal
    conf = tmp_path / "drift.conf"
    conf.write_text(f"Host goldbot-drift-{B}\nHost goldbot-drift-icm-demo\n")
    monkeypatch.setattr(checkout_drift, "DRIFT_SSH_CONFIG", conf)
    seen: list[str] = []

    def fetch(alias: str, config: Path, spawn: object = None) -> bytes:
        seen.append(alias)
        raise checkout_drift.CantCheck("ssh failed")
    monkeypatch.setattr(checkout_drift, "fetch_report", fetch)

    def lines(ctx: health.HealthContext) -> dict[str, str]:
        checkout_drift._MT5_CACHE.clear()
        checkout_drift._RAW_CACHE.clear()
        seen.clear()
        got = health.check_checkout_drift_mt5(ctx) or []
        assert mt5_terminal.check_mt5_terminal(ctx) is None
        return {c.name: c.status for c in got}
    demo, b = "checkout_drift:mt5:icm-demo", f"checkout_drift:mt5:{B}"
    reclaim.mark(tmp_path, B, "provider-stopped", box="mt5-probe2", now=NOW)
    assert lines(_ctx(tmp_path, down={B})) == {demo: "warn"} and seen == ["goldbot-drift-icm-demo"]
    both = {demo: "warn", b: "warn"}
    assert lines(_ctx(tmp_path, down=set())) == both                        # rebuilt: its bridge answers again
    assert lines(_ctx(tmp_path, down={B}, live=True)) == both               # real money is never hidden by a record
    reclaim.clear(tmp_path, B)
    assert lines(_ctx(tmp_path, down={B})) == both                          # unreachable without a record


# ------------------------------------------------------------------------------------------------ a rebuilt brain
def _no_box_keys(tmp_path: Path, *, live: bool = False, probe=None, urls: bool = False):
    def get_secret(k: str) -> str | None:
        if k.startswith("mt5-bridge-url-"):
            return "http://127.0.0.1:18800" if urls else None
        return None if k.startswith("mt5-") else "https://hc-ping.com/abc" if k == "deadman-url" else "s3cr3t"
    return make_ctx(tmp_path, get_secret=get_secret, bridge_probe=probe or (lambda url: "connection refused"),
                    accounts=[AccountRef(account_id="icm-demo"), AccountRef(account_id=B, live=live)])


def test_a_reclaimed_account_needs_no_broker_secret(tmp_path):
    """Rebuild drill 2026-12-30: a bridge token exists only on its box and on the brain. With both lost no valid value
    exists, so `secrets` failed for good, and paged, on a rebuilt brain. The accounts are named, not dropped."""
    ctx = _no_box_keys(tmp_path)
    assert health.check_secrets(ctx).status == "fail"                      # not marked: still missing
    reclaim.mark(tmp_path, B, "provider-stopped", now=NOW)
    one = health.check_secrets(_no_box_keys(tmp_path))
    assert one.status == "fail" and "mt5-icm-demo" in one.reason and f"mt5-{B}" not in one.reason
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped", now=NOW)
    both = health.check_secrets(_no_box_keys(tmp_path))
    assert both.status == "ok" and "reclaimed" in both.reason and B in both.reason and "icm-demo" in both.reason


def test_a_marker_hides_no_missing_secret_of_a_live_account_or_a_box_that_answers(tmp_path):
    for a in ("icm-demo", B):
        reclaim.mark(tmp_path, a, "provider-stopped", now=NOW)
    real = health.check_secrets(_no_box_keys(tmp_path, live=True))
    assert real.status == "fail" and f"mt5-{B}" in real.reason and "mt5-icm-demo" not in real.reason
    answers = health.check_secrets(_no_box_keys(tmp_path, probe=lambda url: None, urls=True))
    assert answers.status == "fail" and f"mt5-{B}" in answers.reason


def test_static_secrets_reads_the_marker_only(tmp_path):
    """Review of 77d9e99e: `health --static` runs mid-update; it asks no bridge and writes to no database."""
    asked: list[str] = []

    def probe(url: str) -> str | None:
        asked.append(url)
        return "connection refused"
    for a in ("icm-demo", B):
        reclaim.mark(tmp_path, a, "provider-stopped", now=NOW)
    db = tmp_path / reclaim.RECLAIM_FILE
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE bridge_outage (account TEXT PRIMARY KEY)")
    con.execute("INSERT INTO bridge_outage VALUES (?)", (B,))
    con.commit()
    con.close()
    before = db.read_bytes()

    def secrets(live: bool) -> health.Check:
        r = health.run_checks(_no_box_keys(tmp_path, probe=probe, urls=True, live=live), static_only=True)
        return next(c for c in r.checks if c.name == "secrets")
    assert secrets(False).status == "ok" and B in secrets(False).reason
    real = secrets(True)                                         # a real-money account is never excused by a marker
    assert real.status == "fail" and f"mt5-{B}" in real.reason
    assert asked == [] and db.read_bytes() == before
