"""research_pass.py end to end on synthetic bars laid out like the data-v1 release: report, per-year table and
a registry row whose trial counter grows run over run."""
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.data.quality import check_bars
from goldbot.data.resample import ticks_to_1m
from goldbot.data.synthetic import synthetic_ticks

pytestmark = pytest.mark.integration

_spec = importlib.util.spec_from_file_location("research_pass", Path(__file__).resolve().parents[1] / "scripts" / "research_pass.py")
assert _spec is not None and _spec.loader is not None
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)


@pytest.fixture(autouse=True)
def _no_retired_families(monkeypatch):
    """These tests drive the runner's mechanics with session_open and intraday_momentum, which are retired (R-02, R-05):
    with the settings' list, the retired families' one shared exploration trial a quarter (BACKLOG 91) would refuse
    their second run. The guard itself is tested in tests/test_retired_family_trial_guard.py. The E-5 cap of a listed
    quarter is off for the same reason: these runs are charged to today's quarter, and from 2027Q1 each would need a
    rule reference (tested in tests/test_director.py)."""
    settings = rp.load_settings()
    patched = settings.model_copy(update={"research": settings.research.model_copy(update={"retired_families": [],
                                                                                        "open_budget_preregistered_only": []})})
    monkeypatch.setattr(rp, "load_settings", lambda: patched)


@pytest.fixture(scope="module")
def release_dir(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("release")
    b1, _ = check_bars(ticks_to_1m(synthetic_ticks("2022-10-01", "2025-10-01", ticks_per_minute=1, seed=11)))
    b1["source"] = "synthetic"
    years = pd.DatetimeIndex(b1["ts_utc"]).year
    for y in sorted(set(years)):
        b1[years == y].to_parquet(d / f"xauusd_1m_dukascopy_{y}.parquet", index=False)
    return d


def test_research_pass_reports_and_records_trials(release_dir, tmp_path, monkeypatch, capsys):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report),
            "--skip-screen"]
    monkeypatch.setattr(sys, "argv", argv)
    assert rp.main() == 0
    text = report.read_text()
    assert "session_open walk-forward on real bars (2022-2025)" in text
    assert "| all_candidates |" in text and "### Per year" in text
    rows = [json.loads(line) for line in registry.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["family"] == "session_open"
    assert rows[0]["results"]["n_folds"] >= 1
    assert rows[0]["results"]["lookahead"]["lookahead_columns"] == []     # every feature is as-of

    # a second run on a narrower window is a new trial; the counter feeds the deflated Sharpe
    monkeypatch.setattr(sys, "argv", argv + ["--from-year", "2023"])
    assert rp.main() == 0
    assert [json.loads(line)["trial"] for line in registry.read_text().splitlines()] == [1, 2]


def test_a_capped_quarter_refuses_a_run_without_a_rule_reference(release_dir, tmp_path, monkeypatch):
    """The E-5 cap through the script itself, whatever quarter it is today: refused, and nothing is recorded."""
    from goldbot.research.registry import quarter_of
    _research_settings(monkeypatch, open_budget_preregistered_only=[quarter_of()])
    registry = tmp_path / "registry.jsonl"
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(tmp_path / "report.md"), "--skip-screen"])
    with pytest.raises(SystemExit, match="E-5 cap"):
        rp.main()
    assert not registry.exists() or not registry.read_text().strip()


def test_missing_files_fail_clearly(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(tmp_path)])
    with pytest.raises(SystemExit, match="no xauusd_1m_dukascopy"):
        rp.main()


def test_variants_are_separate_trials_and_typos_fail(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    variants = '[{}, {"asia_range_max_atr_d": 1.2}]'
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--variants", variants, "--skip-screen"])
    assert rp.main() == 0
    rows = [json.loads(line) for line in registry.read_text().splitlines()]
    assert [r["trial"] for r in rows] == [1, 2] and rows[1]["config"]["asia_range_max_atr_d"] == 1.2
    assert "overrides" in rows[1]["rationale"] and "overrides" not in rows[0]["rationale"]
    text = report.read_text()
    assert "## session_open: 2 variants" in text and '`{"asia_range_max_atr_d": 1.2}`' in text
    with pytest.raises(SystemExit, match="unknown session_open settings"):
        rp.parse_variants("session_open", '[{"asia_range_max": 1.2}]')
    with pytest.raises(SystemExit, match="does not run on"):
        rp.parse_variants("trend", '[{"timeframe": "4h"}]')


def test_reports_carry_gates_rule_only_and_the_cost_line(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--extra-cost-usd", "0.3", "--skip-screen"])
    assert rp.main() == 0
    text = report.read_text()
    assert "### Design gates: **FAIL**" in text and "FAIL candidates" in text      # 3 synthetic years: far too few
    assert "### The rule alone" in text and "gross (mid prices, no costs)" in text
    assert "0.30 $/oz round trip" in text and "holdout 2025-10-01 .. 2026-10-01 excluded" in text
    assert "long-only (side == 1)" in text and "short-only (side == -1)" in text and "positive net years" in text
    row = json.loads(registry.read_text().splitlines()[0])
    assert row["results"]["gates"]["passed"] is False and row["results"]["evaluation"] == "cross-fitted"
    split, net = row["results"]["rule_only_split"], row["results"]["rule_only"]["net"]
    assert split["long"]["n"] + split["short"]["n"] == net["n"]                    # every candidate, split by side
    assert sum(e["n"] for e in split["years"].values()) == net["n"]
    assert row["budget_quarter"] and row["status"] == "evaluated"


def test_holdout_needs_passed_gates_is_charged_and_scored_once_and_the_budget_refuses(release_dir, tmp_path, monkeypatch):
    from goldbot.features import feature_version
    from goldbot.research.pipeline import DEFAULT_FEATURE_NAMES
    from goldbot.research.registry import TrialRegistry, quarter_of
    from goldbot.specialists import SPECIALISTS
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report)]
    monkeypatch.setattr(sys, "argv", argv + ["--score-holdout"])
    with pytest.raises(SystemExit, match="no research trial on feature version"):
        rp.main()                                                        # only a passing configuration is scored
    reg = TrialRegistry(registry)
    config = SPECIALISTS["session_open"]().config
    reg.record(agent_id="x", family="session_open", config=config, feature_version="f",
               rationale="a passing walk-forward", results={"gates": {"passed": True, "checks": []}})
    with pytest.raises(SystemExit, match="no research trial on feature version"):
        rp.main()                                                        # a pass on another feature version is not one
    fv = feature_version(DEFAULT_FEATURE_NAMES)
    reg.record(agent_id="x", family="session_open", config=config, feature_version=fv,
               rationale="a pass from before swap was charged", results={"gates": {"passed": True, "checks": []}})
    with pytest.raises(SystemExit, match="swap charged"):
        rp.main()                                                        # a no-swap pass is not this config's pass
    swap = {"long_usd_per_lot": -60.0, "short_usd_per_lot": 20.0}
    reg.record(agent_id="x", family="session_open", config=config, feature_version=fv,
               rationale="a passing walk-forward", results={"gates": {"passed": True, "checks": []}, "swap": swap,
                                                             "cost_source": "PRIORS ONLY: test"})
    assert rp.main() == 0
    last = json.loads(registry.read_text().splitlines()[-1])
    assert last["status"] == "holdout" and last["results"]["holdout"]["scored"] is True
    assert last["budget_quarter"] == quarter_of() and reg.budget_used(quarter_of()) == 4     # charged like any trial
    assert "gates" not in last["results"] and "holdout_verdict" in last["results"]           # judged by its own rule
    assert "### Held-out year:" in report.read_text() and "**holdout scoring**" in report.read_text()
    with pytest.raises(SystemExit, match="already scored on the holdout"):
        rp.main()
    for _ in range(16):                                                 # this quarter's budget is now spent
        reg.record(agent_id="x", family="trend", config={}, feature_version="f", rationale="r", results={})
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit, match="trial budget exceeded"):
        rp.main()


def test_research_stops_at_the_holdout_and_ignores_truncated_folds(release_dir):
    """Bars run past the holdout start: nothing that exits at or after it is labelled, and the truncated last test
    fold does not count against the 60-per-fold gate."""
    from goldbot.data.resample import resample_bars
    from goldbot.features.mtf import TF_LABEL, context_tfs
    from goldbot.research.pipeline import run_specialist
    from goldbot.specialists import SPECIALISTS
    b1 = rp.load_bars(release_dir, 2022, 2025)
    dec = resample_bars(b1, "15m")
    context = {TF_LABEL[x]: resample_bars(b1, x) for x in context_tfs("15m")}
    start = pd.Timestamp("2025-04-01", tz="UTC")
    res = run_specialist(SPECIALISTS["session_open"](asia_range_max_atr_d=1.2), dec, context=context, extra_cost_usd=0.3,
                         holdout=(start, pd.Timestamp("2025-07-01", tz="UTC")))
    assert pd.to_datetime(res.oof["ts_exit"], utc=True).max() < start   # data runs to 2025-10: none of it is used
    m = res.metrics
    assert len(m["complete_fold_test_sizes"]) == len(m["fold_test_sizes"]) - 1   # the last fold is truncated
    per_fold = next(c for c in m["gates"]["checks"] if c["name"] == "per_fold")
    assert f"{len(m['complete_fold_test_sizes'])} test folds" in per_fold["detail"]


def _rows(registry: Path) -> list[dict]:
    return [json.loads(line) for line in registry.read_text().splitlines()]


def test_a_rule_that_fails_the_screen_gets_no_model_but_is_a_recorded_trial(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report),
            "--specialist", "intraday_momentum", "--variants", '[{}, {"session": "london"}]']
    monkeypatch.setattr(sys, "argv", argv)
    # a floor the synthetic events meet, so the screen is decided on sign and t (below the floor it is inconclusive)
    _research_settings(monkeypatch, screen_min_events=1)
    assert rp.main() == 0                    # synthetic random walks: no significant gross edge, so both fail
    rows = _rows(registry)
    assert [r["status"] for r in rows] == ["screened", "screened"] and [r["trial"] for r in rows] == [1, 2]
    scr = rows[0]["results"]["screen"]
    assert scr["passed"] is False and scr["n"] == rows[0]["results"]["n_candidates"] > 0
    assert {c["name"] for c in scr["checks"]} == {"events", "gross_mean_r", "gross_t"}
    assert "gates" not in rows[0]["results"] and "oof_auc" not in rows[0]["results"]
    assert rows[0]["results"]["lookahead"]["lookahead_columns"] == []
    assert rows[0]["budget_quarter"] and rows[1]["config"]["session"] == "london"
    text = report.read_text()
    assert "screen failed, no model fitted" in text and "| all_candidates |" not in text
    assert rows[0]["results"]["swap"]["server_tz"] == "Europe/Athens" and "- swap: long -60.00" in text
    assert "intraday_momentum: 2 variants" in text and "**fail**" in text

    # --skip-screen fits the model anyway and says so; the screen is still recorded
    monkeypatch.setattr(sys, "argv", argv[:-2] + ["--skip-screen"])
    assert rp.main() == 0
    last = _rows(registry)[-1]
    assert last["status"] == "evaluated" and last["results"]["screen_skipped"] is True
    assert last["results"]["screen"]["passed"] is False and "gates" in last["results"]
    assert "(skipped with --skip-screen)" in report.read_text()


def test_a_measured_cost_table_replaces_the_priors(release_dir, tmp_path, monkeypatch):
    # the asset research.yml downloads from release costs-v1 (the VPS's publish_costs output)
    from goldbot.execution.costs import CostTable, PublishedCostTable, SlippageStat
    registry, report, costs = tmp_path / "registry.jsonl", tmp_path / "report.md", tmp_path / "costs_measured.json"
    table = CostTable(account_id="icm-demo", built_utc=pd.Timestamp("2027-01-04", tz="UTC"), spread={},
                      slippage={"london:market": SlippageStat(mean=0.05, n=80, from_prior=False)},
                      commission_per_lot_side_usd=3.0, slippage_prior_usd=0.15, swap_long_usd_per_lot=-48.0,
                      swap_short_usd_per_lot=9.0, swap_triple_weekday=4, commission_measured=True, n_fills=80)
    costs.write_text(PublishedCostTable.from_table(table, "icm").model_dump_json())
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report),
            "--specialist", "intraday_momentum", "--cost-table", str(costs)]
    monkeypatch.setattr(sys, "argv", argv)
    assert rp.main() == 0
    row = _rows(registry)[0]
    assert row["results"]["swap"]["long_usd_per_lot"] == -48.0 and row["results"]["swap"]["triple_weekday"] == 4
    assert "cost table icm (published) built 2027-01-04" in row["results"]["cost_source"]
    text = report.read_text()
    assert "- swap: long -48.00" in text and "commission measured, swap measured" in text
    monkeypatch.setattr(sys, "argv", argv[:-1] + [str(tmp_path / "missing.json")])
    with pytest.raises(SystemExit, match="not found"):
        rp.main()


def _research_settings(monkeypatch, **research) -> None:
    settings = rp.load_settings()
    patched = settings.model_copy(update={"research": settings.research.model_copy(update=research)})
    monkeypatch.setattr(rp, "load_settings", lambda: patched)


def _lenient_screen(monkeypatch, expect_floor: int) -> None:
    """Synthetic random walks have no edge: accept any sign and t, and check the floor research_pass passed."""
    from goldbot.research import screen as screen_mod
    real = screen_mod.screen_verdict
    monkeypatch.setattr(screen_mod, "MIN_T", -1e9)

    def lenient(rule, min_events=screen_mod.MIN_EVENTS, pass_min_events=None):
        assert min_events == expect_floor                 # the settings floor reaches the screen
        out = real({**rule, "gross": {**rule["gross"], "mean_r": abs(rule["gross"].get("mean_r", 0.0)) + 1e-9}},
                   min_events, pass_min_events)
        return {**out, "rule_only": rule}
    monkeypatch.setattr(screen_mod, "screen_verdict", lenient)


def test_a_daily_rule_over_the_retire_only_floor_but_under_the_general_floor_is_screened_never_modelled(
        release_dir, tmp_path, monkeypatch):
    """Owner ruling A, strict: the daily floor lets a screen fail and retire, never pass; a good edge on fewer events
    than research.screen_min_events reads inconclusive and no model is fitted."""
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    _research_settings(monkeypatch, screen_min_events=100_000, screen_min_events_daily=1)
    _lenient_screen(monkeypatch, expect_floor=1)

    def no_model(*a, **k):
        raise AssertionError("a retire-only floor must not open the model stage")
    monkeypatch.setattr(rp, "evaluate", no_model)
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "tsmom", "--variants", '["slow"]'])
    assert rp.main() == 0
    row = _rows(registry)[0]
    scr = row["results"]["screen"]
    assert row["status"] == "screened" and scr["verdict"] == "inconclusive (event floor)" and scr["passed"] is False
    assert scr["min_events"] == 1 and scr["pass_min_events"] == 100_000 and scr["n"] >= 1
    assert "retire-only" in report.read_text()


def test_a_screen_short_only_of_the_daily_signal_floor_is_an_inconclusive_recorded_trial(release_dir, tmp_path,
                                                                                         monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    # the daily-signal override applies to the slow preset (1d signal on 4h bars), not to the 4h default
    _research_settings(monkeypatch, screen_min_events=1, screen_min_events_daily=100_000)
    _lenient_screen(monkeypatch, expect_floor=100_000)
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "tsmom", "--variants", '["slow"]'])
    assert rp.main() == 0
    row = _rows(registry)[0]
    scr = row["results"]["screen"]
    assert row["status"] == "screened" and row["trial"] == 1 and row["budget_quarter"]      # charged like any trial
    assert scr["passed"] is False and scr["verdict"] == "inconclusive (event floor)" and scr["min_events"] == 100_000
    assert "gates" not in row["results"]                                                   # no model fitted
    text = report.read_text()
    assert "**INCONCLUSIVE (event floor)**" in text and "cannot retire the hypothesis" in text
    assert "The rule is retired" not in text
    assert "long-only (side == 1)" in text and "positive net years" in text                # screened reports too
    assert "rule_only_split" in row["results"]


def test_a_screening_family_that_passes_its_screen_is_recorded_and_never_fits_a_model(release_dir, tmp_path,
                                                                                    monkeypatch):
    """asia_drift (H-04) is a rule-only screen: its no-target labels make target_hit 0, so a meta-model would fit
    y = 0 (quant review M2). A pass records the screen row (status screened, swap charged); evaluate never runs."""
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    _research_settings(monkeypatch, screen_min_events=1)
    _lenient_screen(monkeypatch, expect_floor=1)

    def no_model(*a, **k):
        raise AssertionError("a screening family must not reach the model stage")
    monkeypatch.setattr(rp, "evaluate", no_model)
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "asia_drift"])
    assert rp.main() == 0
    row = _rows(registry)[0]
    assert row["status"] == "screened" and row["family"] == "asia_drift" and row["trial"] == 1 and row["budget_quarter"]
    assert row["results"]["screen"]["passed"] is True and "gates" not in row["results"]
    assert row["results"]["swap"]["server_tz"] == "Europe/Athens"           # the run passes a SwapSpec (M3)
    text = report.read_text()
    assert "### Primary-signal screen: **PASS**" in text and "rule-only screen: no model was fitted" in text
    # --skip-screen does not open the model stage for it either
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "asia_drift", "--skip-screen"])
    assert rp.main() == 0 and _rows(registry)[-1]["status"] == "screened"


def test_a_rule_that_passes_the_screen_goes_on_to_the_walk_forward(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    _research_settings(monkeypatch, screen_min_events=1)
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "tsmom"])
    _lenient_screen(monkeypatch, expect_floor=1)
    assert rp.main() == 0
    row = _rows(registry)[0]
    assert row["status"] == "evaluated" and row["family"] == "tsmom" and row["results"]["screen"]["passed"] is True
    assert row["results"]["screen_skipped"] is False and "gates" in row["results"]
    assert row["results"]["walkforward"]["train_months"] == 36
    assert "### Primary-signal screen: **PASS**" in report.read_text()
    # swap from the settings prior is charged in the net labels and stated in the report
    sw = row["results"]["swap"]
    assert sw["long_usd_per_lot"] == -60.0 and sw["triple_weekday"] == 2 and sw["mean_nights"] > 0
    assert "- swap: long -60.00 / short +0.00 USD per lot per night, x3 on Wed" in report.read_text()
    # no cost table passed (no costs-v1 asset): the report says the priors are charged
    assert "- cost source: PRIORS ONLY: no measured cost table (release costs-v1" in report.read_text()
    # the same gates on the rule alone, next to the model's, labelled as informational
    rg = row["results"]["rule_only_gates"]
    assert [c["name"] for c in rg["checks"]] == ["candidates", "per_fold", "positive_years", "dsr"]
    assert "### Design gates, rule-only (informational; promotion still requires the model path):" in report.read_text()


def test_pooled_meta_model_is_one_trial_over_every_family_on_the_timeframe(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report),
            "--pooled", "15m"]
    monkeypatch.setattr(sys, "argv", argv)
    assert rp.main() == 0                                                  # the union fails the screen too
    rows = _rows(registry)
    assert len(rows) == 1 and rows[0]["family"] == "pooled_15m" and rows[0]["status"] == "screened"
    assert set(rows[0]["results"]["screen"]["members"]) == {"intraday_momentum", "mean_reversion", "session_open"}

    monkeypatch.setattr(sys, "argv", argv + ["--skip-screen"])
    assert rp.main() == 0
    row = _rows(registry)[-1]
    res = row["results"]
    assert row["family"] == "pooled_15m" and row["status"] == "evaluated" and row["agent_id"].startswith("pooled_15m-")
    assert set(row["config"]["families"]) == {"intraday_momentum", "mean_reversion", "session_open"}
    assert res["families"] == ["intraday_momentum", "mean_reversion", "session_open"] and "gates" in res
    assert res["n_candidates"] == sum(b["n_candidates"] for b in res["by_family"].values())
    assert any("logloss" in b for b in res["by_family"].values())          # the pooled-vs-local comparison ran
    text = report.read_text()
    assert "## pooled_15m walk-forward" in text and "### Pooled model by family" in text

    monkeypatch.setattr(sys, "argv", argv + ["--variants", '[{"band_z": 1.5}]'])
    with pytest.raises(SystemExit, match="--variants does not apply"):
        rp.main()


def test_tsmom_daily_variant_is_screened_on_daily_bars(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "tsmom",
                                      "--variants", '[{"timeframe": "1d"}]'])
    assert rp.main() == 0
    row = _rows(registry)[0]
    assert row["config"]["timeframe"] == "1d" and row["config"]["max_bars"] == 10 and row["config"]["lb_slow_h"] == 2880
    # three years of daily bars give a few dozen events: the screen's 1,000-event floor fails it, no model is fitted
    events = {c["name"]: c for c in row["results"]["screen"]["checks"]}["events"]
    assert row["status"] == "screened" and not events["passed"]
    assert row["results"]["lookahead"]["lookahead_columns"] == []
    text = report.read_text()
    assert "1d decision bars" in text and "- swap: long -60.00" in text


def test_slow_tsmom_preset_runs_as_one_h01_trial_on_4h_bars(release_dir, tmp_path, monkeypatch):
    from goldbot.specialists import SPECIALISTS
    preset = SPECIALISTS["tsmom"].presets["slow"]
    assert rp.parse_variants("tsmom", '["slow"]') == [preset]
    assert rp.parse_variants("tsmom", json.dumps([preset])) == [preset]       # spelled out, the same configuration
    with pytest.raises(SystemExit, match="unknown tsmom preset"):
        rp.parse_variants("tsmom", '["fast"]')
    with pytest.raises(SystemExit, match="context timeframe"):
        rp.parse_variants("tsmom", '[{"timeframe": "4h", "signal_tf": "1h"}]')
    with pytest.raises(SystemExit, match="unknown trend settings"):
        rp.parse_variants("trend", '[{"signal_tf": "1d"}]')                    # optional settings are per family
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "tsmom", "--variants", '["slow"]'])
    assert rp.main() == 0
    rows = _rows(registry)
    assert len(rows) == 1                                                       # one preset, one trial
    row = rows[0]
    cfg = row["config"]
    assert (cfg["timeframe"], cfg["signal_tf"], cfg["atr_tf"], cfg["max_bars"]) == ("4h", "1d", "1d", 124)
    assert row["results"]["screen"]["n"] > 0 and row["results"]["lookahead"]["lookahead_columns"] == []
    assert "4h decision bars" in report.read_text()


def test_macro_release_adds_point_in_time_features_and_a_missing_one_degrades_clearly(release_dir, tmp_path, monkeypatch,
                                                                                       capsys):
    """--macro with the release: the macro columns are in the frame, the leakage check (macro truncated at the cut
    too) is clean, and the trial records it. Without the release the pass runs as before and says why."""
    from goldbot.data.macro import US_BDAY, fred_frame
    days = pd.date_range("2021-01-04", "2025-10-01", freq=US_BDAY)
    rng = np.random.default_rng(5)
    series = (("DFII10", 1.5), ("DTWEXBGS", 120.0), ("GVZCLS", 16.0), ("T10YIE", 2.3), ("DGS2", 4.0))
    rel = pd.concat([fred_frame(sid, pd.DataFrame({"value_date": days,
                                                   "value": base + rng.normal(0, 0.05, len(days)).cumsum()}),
                                pd.Timestamp("2025-10-02")) for sid, base in series], ignore_index=True)
    mdir = tmp_path / "macro"
    mdir.mkdir()
    rel.to_parquet(mdir / "macro_fred.parquet", index=False)
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    argv = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report),
            "--skip-screen", "--variants", '[{"feature_seed": 3}]']
    monkeypatch.setattr(sys, "argv", argv + ["--macro", str(mdir)])
    assert rp.main() == 0
    row = _rows(registry)[0]
    assert row["results"]["macro"]["used"] is True and "gold_vix" in row["results"]["macro"]["series"]
    assert row["results"]["lookahead"]["lookahead_columns"] == []
    assert "- macro features: on: " in report.read_text()

    monkeypatch.setattr(sys, "argv", argv + ["--macro", str(tmp_path / "nothing-here")])
    assert rp.main() == 0
    out = capsys.readouterr().out
    assert "no macro release at" in out and "ran without macro features" in out
    second = _rows(registry)[1]
    assert second["results"]["macro"]["used"] is False
    assert second["feature_version"] != row["feature_version"]          # the macro columns are part of the version


def test_discover_is_one_preregistered_trial_and_later_trials_count_the_features_screened(release_dir, tmp_path, monkeypatch):
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "session_open", "--discover",
                                      "--families", "--discover-config", '{"n_subsamples": 4, "top_k": 5}'])
    assert rp.main() == 0
    rows = _rows(registry)
    assert [r["status"] for r in rows] == ["preregistered", "discovery"]       # written before the result
    pre, res = rows
    assert pre["trial"] == res["trial"] == 1 and pre["config_hash"] == res["config_hash"]
    assert pre["reading_rule"].startswith("continue if") and pre["results"] == {}
    assert res["preregistration"]["ts"] == pre["ts"] and res["family"] == "discovery_session_open"
    d = res["results"]["discovery"]
    assert d["group_mode"] == "family" and 0 < d["n_groups_screened"] < d["n_features_screened"]
    assert len(d["selected"]) <= 39 and len(d["folds"]) == res["results"]["n_folds"] >= 1
    assert "gates" in res["results"] and d["reading_verdict"]["decision"] in ("continue", "inconclusive", "stop")
    text = report.read_text()
    assert "## Feature discovery on session_open" in text and "### Stability by group" in text
    assert "### Reading rule (pre-registered)" in text and "### Design gates:" in text

    from goldbot.research.registry import TrialRegistry, quarter_of
    reg = TrialRegistry(registry)
    assert reg.n_trials == 1 and reg.budget_used(quarter_of()) == 1           # one trial, one budget slot
    assert d["survivor_unit"] == "feature" and d["k_eff"] == d["n_features_screened"]   # feature survivors
    assert reg.n_trials_effective == 1 + d["n_features_screened"]


def _set_gates(registry: Path, passed: dict[int, bool]) -> None:
    """Stamp the gate verdict of walk-forward trials (synthetic bars rarely pass them on their own)."""
    rows = [json.loads(x) for x in registry.read_text().splitlines() if x.strip()]
    for r in rows:
        if r.get("trial") in passed and r.get("status") == "evaluated":
            r.setdefault("results", {}).setdefault("gates", {})["passed"] = passed[r["trial"]]
    registry.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_cpcv_reevaluates_registered_trials_as_evidence_with_pbo_and_takes_no_budget(release_dir, tmp_path, monkeypatch):
    from goldbot.research.registry import TrialRegistry
    registry, report = tmp_path / "registry.jsonl", tmp_path / "cpcv.md"
    base = ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry), "--report", str(report)]
    variants = '[{"asia_range_max_atr_d": 1.2}, {"asia_range_max_atr_d": 1.5}]'
    monkeypatch.setattr(sys, "argv", base + ["--variants", variants, "--skip-screen"])
    assert rp.main() == 0
    _set_gates(registry, {1: True, 2: False})
    reg = TrialRegistry(registry)
    reg.record(agent_id="x", family="trend", config={}, feature_version="f", rationale="r", results={},
               status="screened")                                       # trial 3: a screen, no model
    reg.record(agent_id="y", family="session_open", config={"asia_range_max_atr_d": 0.9}, feature_version="f",
               rationale="r", results={}, status="screened")            # trial 4: in the selection set, not re-runnable
    for _ in range(16):                                                  # the quarter's budget is spent ...
        reg.record(agent_id="x", family="trend", config={}, feature_version="f", rationale="r", results={})
    n = reg.n_trials
    # ADR 0003: trial 2 failed the gates, so CPCV refuses it (it can only veto a passed config, never rescue one)
    monkeypatch.setattr(sys, "argv", base + ["--cpcv", "1", "2"])
    with pytest.raises(SystemExit, match=r"trial\(s\) 2 failed the gates.*--diagnostic"):
        rp.main()
    assert not reg.evidence(kind="cpcv")
    monkeypatch.setattr(sys, "argv", base + ["--cpcv", "1", "2", "--diagnostic"])
    assert rp.main() == 0                                                # ... and CPCV still runs: it is not a trial
    assert reg.n_trials == n
    ev = {e["trial"]: e["payload"] for e in reg.evidence(kind="cpcv")}
    assert set(ev) == {1}                                                # nothing attached to the failed trial
    assert ev[1]["n_splits"] == 15 and ev[1]["n_paths"] == 5 and "fragile" in ev[1]["verdict"]
    pbo = ev[1]["pbo"]
    assert pbo["trials"] == [1, 2] and pbo["n_combinations"] == 20 and pbo["groups"] == [1, 2, 3, 4, 5]
    assert pbo["selection_set"] == 3 and pbo["lower_bound"] is True      # trials 1, 2 and the screened 4
    text = report.read_text()
    assert "Combinatorial purged CV: trials 1, 2" in text and "PBO across trials [1, 2]" in text and "not a trial" in text
    assert "(diagnostic, not evidence)" in text and "lower bound: 2 of the 3 configurations" in text
    assert "can only veto" in text
    monkeypatch.setattr(sys, "argv", base + ["--cpcv", "99"])
    with pytest.raises(SystemExit, match="no trial #99"):
        rp.main()
    monkeypatch.setattr(sys, "argv", base + ["--cpcv", "3"])
    with pytest.raises(SystemExit, match="walk-forward trials only"):
        rp.main()


def test_an_ad_hoc_run_cannot_spend_the_reserved_trials_and_a_preregistered_run_uses_them_up(release_dir, tmp_path,
                                                                                               monkeypatch, queued_prereg):
    from goldbot.research.director import reserved_trials
    from goldbot.research.registry import TrialRegistry, quarter_of
    from goldbot.specialists import SPECIALISTS
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    _research_settings(monkeypatch, trial_budget_quarter=2, reserved_trials_quarter={quarter_of(): 1})
    reg = TrialRegistry(registry)
    reg.record(agent_id="x", family="trend", config={}, feature_version="f", rationale="r", results={})
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--skip-screen"])
    with pytest.raises(SystemExit, match="held for the pre-registered queue"):
        rp.main()                                        # 2 - 1 used - 1 reserved: nothing left for an ad-hoc run
    assert reg.n_trials == 1
    cfg = SPECIALISTS["session_open"]().config
    pre = queued_prereg(reg, agent_id="x", family="session_open", config=cfg, feature_version="f", rationale="planned",
                          reading_rule="continue if ...")
    assert rp.main() == 0                                # the pre-registered configuration uses the reserved trial
    last = _rows(registry)[-1]
    assert last["status"] == "evaluated" and last["preregistration"]["ts"] == pre["ts"]
    assert reserved_trials(_rows(registry), quarter_of(), 1).reserved == 0


def test_discovery_honours_the_reservation_like_any_run(release_dir, tmp_path, monkeypatch, queued_prereg):
    from goldbot.research.director import reserved_trials
    from goldbot.research.registry import TrialRegistry, quarter_of
    registry, report = tmp_path / "registry.jsonl", tmp_path / "report.md"
    _research_settings(monkeypatch, trial_budget_quarter=2, reserved_trials_quarter={quarter_of(): 1},
                       retired_families=[])
    # session_open is retired: its second discovery in a quarter is refused by the shared retired-family trial first
    # (BACKLOG 91, tests/test_retired_family_trial_guard.py); here the reservation alone is under test, so the guard
    # reads the same settings with no retired family
    monkeypatch.setattr("goldbot.config.load_settings", rp.load_settings)
    monkeypatch.setattr(sys, "argv", ["research_pass.py", "--bars", str(release_dir), "--registry", str(registry),
                                      "--report", str(report), "--specialist", "session_open", "--discover",
                                      "--discover-config", '{"n_subsamples": 4, "top_k": 5}'])
    assert rp.main() == 0                                # ad hoc: 0 used + 1 fits in 2 - 1 reserved
    pre, res = _rows(registry)
    assert pre["queue"] is False and res["preregistration"]["ts"] == pre["ts"]
    assert reserved_trials(_rows(registry), quarter_of(), 1).reserved == 1    # its own row does not use the reservation
    with pytest.raises(SystemExit, match="held for the pre-registered queue"):
        rp.main()                                        # a second ad-hoc discovery would spend the reserved trial
    assert len(_rows(registry)) == 2                     # refused before any row is written
    # a queued row pins the research window's data-v1 digests (BACKLOG 50); one without them is refused (fail closed)
    from goldbot.config import load_settings
    from goldbot.data.release import bar_file_digests
    holdout_from = load_settings().research.holdout_from
    assert holdout_from is not None
    queued = queued_prereg(TrialRegistry(registry), agent_id=res["agent_id"], family=res["family"], config=res["config"],
                           feature_version="f", rationale="H-02", reading_rule=pre["reading_rule"],
                           plan={"data_digests": bar_file_digests(release_dir, to_year=holdout_from.year)})
    assert rp.main() == 0                                # the queued pre-registration may use it
    rows = _rows(registry)
    assert [r["status"] for r in rows[2:]] == ["preregistered", "discovery"]   # no second, self-written row
    assert rows[-1]["preregistration"]["ts"] == queued["ts"]
    assert reserved_trials(rows, quarter_of(), 1).reserved == 0
