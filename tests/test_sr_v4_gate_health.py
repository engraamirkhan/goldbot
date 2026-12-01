"""Health `sr_v4_gate` (goldbot/ops/checks/sr_v4_gate.py, trading-safety M1 on the Phase B branch): one test per rule.

FAIL: an active or shadow sr-v4 v0 of a bound arm without its serving params or ceiling baseline (the gate refuses
every entry). WARN: a suspension of a bound pair (reason and trigger); no live decision on the last trading day; a
bound account with model_gate off.

Health `sr_v4_gate_rates:<account>` (BACKLOG 288 (2), notifying): the rate rules, each judged only from MIN_DECISIONS
(20) in its denominator: stale refusals above half of the pair's decisions on the last trading day; today's late or
dropped builds, generic fail-opens or failed score writes above 5 %; the scorer worker not alive; an unreadable
shadow_scoring block."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.engine import sr_v4_inputs as V
from goldbot.ops.checks import sr_v4_gate as G

NOW = pd.Timestamp("2026-12-03 12:00", tz="UTC")      # Thursday session day 12-03; the last trading day 12-02
V0 = "sr-v4-v0-icm-RBR15-abc"
SHA = "a" * 64


def _accounts(model_gate: bool = True, enabled: bool = True) -> dict[str, Any]:
    return {"icm-probe": SimpleNamespace(account_id="icm-probe", broker="icm", enabled=enabled, model_gate=model_gate),
            "icm-demo": SimpleNamespace(account_id="icm-demo", broker="icm", enabled=True, model_gate=True)}


def _db(tmp_path: Path, *, status: str = "shadow", params: bool = True, baseline: bool = True) -> Any:
    db = exploration.ledger_db(str(tmp_path))
    V.ensure_schema(db)
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                     "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                     "recorded_ns, status_ns) VALUES (?, 'sr-v4-v0', 'icm', 'RBR15', 'sr-v4', ?, 'A', 0, 0, 1, 1, 1, "
                     "2, '{}', '{}', 0, 0)", (V0, status))
        if params:
            conn.execute("INSERT INTO sr_v4_serving_params VALUES (?, 0.5, ?, ?, ?, 0)", (V0, SHA, SHA, SHA))
        if baseline:
            conn.execute("INSERT INTO sr_v4_ceiling_baseline VALUES (?, 0.0, ?, 0)", (V0, SHA))
    return db


def _decide(db: Any, day: str, outcomes: list[str]) -> None:
    t0 = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=8)
    for i, o in enumerate(outcomes):
        V.record(db, V.Decision(candidate_id=f"{day}-{i}", account="icm-probe", arm="RBR15", model_version=V0,
                                decision_ns=int((t0 + pd.Timedelta(minutes=15 * i)).value), outcome=o,  # type: ignore[arg-type]
                                keep=o == "kept", propensity=1.0 if o == "kept" else 0.1 if o != "stale" else 0.0))


def _check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accounts: dict[str, Any] | None = None) -> Any:
    from goldbot.ops import accounts as ACC
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: accounts if accounts is not None else _accounts())
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    return G.check_sr_v4_gate(ctx)


def _rates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accounts: dict[str, Any] | None = None) -> Any:
    """The single `sr_v4_gate_rates:icm-probe` line."""
    from goldbot.ops import accounts as ACC
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: accounts if accounts is not None else _accounts())
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    out = G.check_sr_v4_gate_rates(ctx)
    assert out is not None and [c.name for c in out] == ["sr_v4_gate_rates:icm-probe"], out
    return out[0]


def test_ok_with_serving_params_baseline_and_a_live_day(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["rejected", "kept", "stale"])
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok", c


@pytest.mark.parametrize(("status", "params", "baseline", "missing"),
                         [("shadow", False, True, "serving_params"), ("active", True, False, "ceiling_baseline")])
def test_fail_when_a_served_v0_of_a_bound_arm_lacks_serving_params_or_its_ceiling_baseline(
        tmp_path, monkeypatch, status, params, baseline, missing):
    db = _db(tmp_path, status=status, params=params, baseline=baseline)
    _decide(db, "2026-12-02", ["rejected"])
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "fail" and missing in c.reason and V0 in c.reason


def test_a_demoted_v0_needs_no_serving_params(tmp_path, monkeypatch):
    db = _db(tmp_path, status="demoted", params=False, baseline=False)
    _decide(db, "2026-12-02", ["rejected"])
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok"


def test_warn_while_a_bound_pair_is_suspended_with_reason_and_trigger(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["stale"] * 1 + ["rejected"] * 3)
    V.suspend(db, account="icm-probe", arm="RBR15", model_version=V0, reason="keep_rate_ceiling",
              trigger="K5: kept 0.2 of the last 50")
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn"
    assert "suspended" in c.reason and "keep_rate_ceiling" in c.reason and "K5: kept 0.2" in c.reason


@pytest.mark.parametrize(("outcomes", "warns"), [(["stale"] * 10 + ["rejected"] * 10, False),
                                                 (["stale"] * 11 + ["rejected"] * 9, True),
                                                 (["stale"] * 4 + ["rejected"] * 1, False)])   # 5 < 20: not judged
def test_rates_warn_when_stale_refusals_are_over_half_of_the_last_trading_days_decisions(tmp_path, monkeypatch,
                                                                                         outcomes, warns):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", outcomes)
    c = _rates(tmp_path, monkeypatch)
    assert (c.status == "warn") is warns and ("stale refusals" in c.reason) is warns, c
    gate = _check(tmp_path, monkeypatch)
    assert gate is not None and "stale refusals" not in gate.reason      # moved: told once, on its own line


def test_warn_when_the_last_trading_day_had_no_live_decision(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-01", ["rejected"])                     # the gate is live; nothing on Wednesday 12-02
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "no live decision" in c.reason and "2026-12-02" in c.reason


def test_the_last_trading_day_skips_the_weekend(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-04", ["kept"])                         # Friday
    from goldbot.ops import accounts as ACC
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: _accounts())
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp("2026-12-07 12:00", tz="UTC"))   # Monday
    c = G.check_sr_v4_gate(ctx)
    assert c is not None and c.status == "ok", c


def test_no_day_rule_before_the_gate_ever_decided(tmp_path, monkeypatch):
    _db(tmp_path)
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok" and "no decision yet" in c.reason


@pytest.mark.parametrize("accounts", [_accounts(model_gate=False), {"icm-demo": _accounts()["icm-demo"]}])
def test_warn_when_a_bound_account_has_model_gate_off_or_is_not_configured(tmp_path, monkeypatch, accounts):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    c = _check(tmp_path, monkeypatch, accounts)
    assert c is not None and c.status == "warn" and "icm-probe" in c.reason and "model_gate" in c.reason


def _engine_state(tmp_path: Path, account: str = "icm-probe", **body: Any) -> None:
    import json
    block = {"submitted": 9, "worker_alive": True, **body}
    (tmp_path / f"engine_{account}.json").write_text(json.dumps({"shadow_scoring": block}), encoding="utf-8")


TODAY = "2026-12-03"                                    # NOW's UTC day


@pytest.mark.parametrize(("today", "words"), [
    ({"gate_kept": 20, "gate_build_late": 2}, "late or dropped gate builds 2/20"),
    ({"gate_kept": 18, "gate_stale": 2, "gate_build_dropped": 2}, "late or dropped gate builds 2/20"),
    ({"gate_refused": 18, "gate_fail_open": 2}, "generic gate fail-opens 2/20"),
    ({"scored": 18, "write_failed": 2}, "failed score writes 2/20")])
def test_warn_when_todays_late_dropped_fail_open_or_failed_write_share_is_over_five_percent(tmp_path, monkeypatch,
                                                                                            today, words):
    """Trading-safety C2 on d6ebf2cf (quant F4.2): rates of the engine's counts for today's UTC day, so a burst
    clears the next day instead of warning until a restart."""
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    _engine_state(tmp_path, today={"day": TODAY, **today})
    c = _rates(tmp_path, monkeypatch)
    assert c.status == "warn" and words in c.reason and "icm-probe" in c.reason, c
    gate = _check(tmp_path, monkeypatch)
    assert gate is not None and gate.status == "ok", gate                 # moved to the notifying line


@pytest.mark.parametrize("today", [
    {"gate_build_late": 1, "gate_fail_open": 1},                    # 1/1 = 100 % at 00:05 UTC (the flap this stops)
    {"gate_fail_open": 19},                                         # 19/19: still under 20 decisions
    {"scored": 1, "write_failed": 18}])                             # 18/19 writes
def test_a_rate_rule_waits_for_twenty_in_its_denominator(tmp_path, monkeypatch, today):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    _engine_state(tmp_path, today={"day": TODAY, **today})
    c = _rates(tmp_path, monkeypatch)
    assert c.status == "ok" and "under 20" in c.reason, c


def test_the_rate_line_notifies_and_the_gate_line_does_not():
    """SRE decision (BACKLOG 288 (2)): a long-lived WARN (a suspension waits for a recorded config change) on the same
    line would hold it at warn, and the owner is told only on a change of status, so a new scorer failure would never
    reach Telegram. The rates get their own notifying line per account; the slow states stay on sr_v4_gate."""
    from goldbot.ops import health
    assert health._alerting("sr_v4_gate_rates:icm-probe", "warn")
    assert not health._alerting("sr_v4_gate", "warn")
    assert health._alerting("sr_v4_gate", "fail")


def test_a_suspended_pair_does_not_hide_a_new_rate_warning(tmp_path, monkeypatch):
    from goldbot.ops import health
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    V.suspend(db, account="icm-probe", arm="RBR15", model_version=V0, reason="keep_rate_ceiling", trigger="K5")
    gate = _check(tmp_path, monkeypatch)
    assert gate is not None and gate.status == "warn"
    prev: dict[str, Any] = {"sr_v4_gate": "warn", "sr_v4_gate_rates:icm-probe": "ok"}
    _engine_state(tmp_path, today={"day": TODAY, "gate_kept": 20, "gate_build_dropped": 5})
    rates = _rates(tmp_path, monkeypatch)
    new, _ = health._changes(prev, health.HealthReport(ts=NOW, status="warn", checks=[gate, rates]))
    assert [c.name for c in new] == ["sr_v4_gate_rates:icm-probe"]


@pytest.mark.parametrize("body", [
    {"today": {"day": TODAY, "gate_kept": 40, "gate_build_late": 2}},              # 2/40 = 5 %: not over
    {"gate_build_late": 50, "write_failed": 7, "gate_fail_open": 3},                # since the start only
    {"gate_build_late": 50, "today": {"day": "2026-12-02", "gate_kept": 2, "gate_build_late": 2}}])   # yesterday
def test_counts_since_the_start_or_from_another_day_or_at_five_percent_leave_the_check_ok(tmp_path, monkeypatch,
                                                                                          body):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    _engine_state(tmp_path, **body)
    c = _rates(tmp_path, monkeypatch)
    assert c.status == "ok", c


def test_warn_when_the_scoring_worker_is_not_alive(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    _engine_state(tmp_path, worker_alive=False)
    c = _rates(tmp_path, monkeypatch)
    assert c.status == "warn" and "shadow scoring worker is not alive" in c.reason


def test_warn_when_the_engine_could_not_build_its_shadow_scoring_block(tmp_path, monkeypatch):
    """Trading-safety C2 on d6ebf2cf: a block of {"error": <type>} (`published` failed) was silently skipped."""
    import json
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    (tmp_path / "engine_icm-probe.json").write_text(json.dumps({"shadow_scoring": {"error": "KeyError"}}),
                                                    encoding="utf-8")
    c = _rates(tmp_path, monkeypatch)
    assert c.status == "warn" and "shadow_scoring block unreadable" in c.reason
    assert "KeyError" in c.reason


def test_no_engine_state_leaves_the_check_ok(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _decide(db, "2026-12-02", ["kept"])
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok", c
    assert _rates(tmp_path, monkeypatch).status == "ok"


def test_absent_without_an_aux_db(tmp_path):
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    assert not G._brain(ctx)


def test_the_check_is_registered():
    from goldbot.ops import health
    assert "check_sr_v4_gate" in health.__all__ and "check_sr_v4_gate_rates" in health.__all__
