"""The recorded Dukascopy vs broker feature parity report (quant C5 on #533, Q2 on #534, sr-v4 card rev 3 R2/R4):
history rows count toward a live cell only per (tf, column) that passed at both brokers, and parity[arm] needs every
column of the arm's final order. This test re-derives every verdict in the committed report from its own statistics
and the pre-declared rules, so a hand-edited pass, a loosened rule or a stale spec fails CI."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr

ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "docs" / "research" / "history-replay" / "parity-2026-11-29.json"
RECORDED_FAILS: set[str] = set()       # card arms failing the vol-match gate on the committed record (set below)


@pytest.fixture(scope="module")
def report() -> dict:
    return json.loads(RECORD.read_text())


def test_record_is_the_current_spec_with_the_declared_rules(report):
    assert report["spec"] == HR.PARITY_SPEC
    r = report["rules"]
    assert r["min_n"] == HR.PARITY_MIN_N and r["mask_agree"] == HR.PARITY_MASK_AGREE
    assert r["min_rank_corr"] == HR.PARITY_MIN_RANK and r["max_mean_diff_broker_sd"] == HR.PARITY_MAX_MEAN_SD
    assert tuple(r["sd_ratio_dukascopy_over_broker"]) == HR.PARITY_SD_RATIO
    assert tuple(r["both_brokers"]) == HR.PARITY_BROKERS == tuple(report["brokers"])


def _verdict(s: dict) -> bool:
    if s["n"] < HR.PARITY_MIN_N or s["mask_agree"] < HR.PARITY_MASK_AGREE or s["n_finite"] < HR.PARITY_MIN_N:
        return False
    if "sd_ratio" not in s:                         # a constant column: equal on both feeds or it fails
        return bool(s["rank_corr"] == 1.0)
    lo, hi = HR.PARITY_SD_RATIO
    return bool(s["rank_corr"] >= HR.PARITY_MIN_RANK and s["mean_diff_sd"] <= HR.PARITY_MAX_MEAN_SD
                and lo <= s["sd_ratio"] <= hi)


def test_derived_statistics_match_the_raw_ones_and_the_sample(report):
    """Code review LOW 1 on #542: a derived figure that disagrees with its raw statistics (an edited mean_diff_sd or
    sd_ratio) fails, and every cell holds the declared sample (or the recorded shorter one: fewer common closes)."""
    short = report.get("short_sample", {})
    for broker, cells in report["brokers"].items():
        for tf, cols in cells.items():
            want = short.get(broker, {}).get(tf, report["sample_per_tf"])
            assert want <= report["sample_per_tf"]
            for c, s in cols.items():
                assert s["n"] == want, (broker, tf, c)
                if "sd_ratio" in s:
                    assert s["mean_diff_sd"] == pytest.approx(abs(s["mean_diff"]) / s["sd_broker"], rel=1e-12)
                    assert s["sd_ratio"] == pytest.approx(s["sd_dukascopy"] / s["sd_broker"], rel=1e-12)


def test_every_column_verdict_follows_from_its_statistics(report):
    for broker, cells in report["brokers"].items():
        for tf, cols in cells.items():
            assert set(cols) == set(sr.FEATURES), (broker, tf)
            for c, s in cols.items():
                assert s["pass"] is _verdict(s), (broker, tf, c, s)


def test_structural_pair_never_passes(report):
    for cells in report["brokers"].values():
        for cols in cells.values():
            for c in HR.STRUCTURAL_NAN:
                assert cols[c]["pass"] is False


def test_parity_per_arm_is_the_cards_final_order_at_both_brokers(report):
    assert set(report["parity"]) == set(HR.CARD_C)
    for arm, v in report["arms"].items():
        again = HR.arm_order(report, arm, v["tf"])
        assert v == again, arm
        assert report["parity"][arm] is v["pass"]
        assert v["card_inputs"] == HR.CARD_C[arm] + 1 >= 1
        for broker in HR.PARITY_BROKERS:
            if v["pass"]:
                assert HR.arm_parity(report, broker, v["tf"], v["order"])


def test_code_oracle_record_passes_on_2000_decisions_per_native_timeframe():
    """sr-v4 card section 2: the stored history features equal the engine snapshot function (max abs diff <= 1e-9,
    same NaN mask) on >= 2,000 decisions per arm timeframe (scripts/research/history_replay_rows.py oracle)."""
    rec = json.loads((RECORD.parent / "oracle-2026-11-29.json").read_text())
    # quant on #555: register_v0 refuses an oracle record without the rows file's sha and the feature version
    # one contract with #555 check_oracle (quant F2 on #542): rows_sha256, rows_feature_version (the rows' subset),
    # feature_version (the ENGINE's serving version), the per-tf pass under timeframes[tf]
    assert rec["rows_file"] == "rows_native.parquet" and len(rec["rows_sha256"]) == 64
    assert rec["rows_feature_version"] == HR.engine_feature_version()
    assert rec["feature_version"] == HR.serving_feature_version() != rec["rows_feature_version"]
    report = json.loads(RECORD.read_text())
    assert rec["rows_feature_version"] == report["feature_version"]
    tfs = rec["timeframes"]
    native = {"1m", "5m", "15m"}
    assert native <= set(tfs)
    for tf in native:
        assert tfs[tf]["n"] >= 2000 and tfs[tf]["max_abs_diff"] <= 1e-9 and tfs[tf]["mask_differs"] == 0, tf
        assert tfs[tf]["pass"] is True
    assert rec["pass"] is True


def test_vol_matched_history_stop_is_in_live_atr_units():
    """Quant H1 on #542: per card arm, |median(stop / ATR14) in the vol-matched history rows - the median on the
    live broker candidates| / live <= 0.25 (RBR15 too, ruling 2: its band and costs x k, its structural stop not).
    Decision-time quantities only (scripts/research/history_replay_rows.py volcheck); the recorded medians are
    re-checked here, and the record's L_REF is the frozen one. An arm that fails is recorded `pass: false` and the
    loader refuses it (fail closed, never loosened). Z1P (0.257 on the first record) is dropped at 0 K (ruling 1)."""
    rec = json.loads((RECORD.parent / "volmatch-2026-11-29.json").read_text())
    assert rec["l_ref"] == HR.L_REF and rec["max_rel_diff"] == HR.VOLMATCH_MAX == 0.25
    # ruling 1: Z1P stays on record (pass false, not a card arm; the loader never returns it)
    assert set(rec["arms"]) == set(HR.CARD_C) | {"Z1P"} and len(HR.CARD_C) == 8 and "Z1P" not in HR.CARD_C
    z1p = rec["arms"]["Z1P"]
    assert z1p["pass"] is False and z1p["card_arm"] is False and z1p["rel_diff"] > 0.25
    assert rec["arms"]["RBR15"]["pass"] is True and rec["arms"]["RBR15"]["atr_stop"] is True
    for arm, c in rec["arms"].items():
        assert c["history_n"] > 0 and c["live_n"] > 0, arm
        rel = abs(c["history_median"] - c["live_median"]) / c["live_median"]
        assert rel == pytest.approx(c["rel_diff"], rel=1e-12)
        assert c["pass"] is (rel <= 0.25), (arm, c)
    assert {a for a, c in rec["arms"].items() if not c["pass"] and a in HR.CARD_C} == RECORDED_FAILS


def test_candidate_bar_parity_is_recorded_for_every_card_arm(report):
    """Quant L2 on #542 (descriptive, not a gate): the order columns' statistics on the bars each arm fires on."""
    cb = report["candidate_bars"]
    assert cb["descriptive"] is True
    for broker in HR.PARITY_BROKERS:
        assert set(cb["brokers"][broker]) == set(HR.CARD_C)
        for arm, cell in cb["brokers"][broker].items():
            order = [c for c in report["arms"][arm]["order"] if c != "side"]
            assert set(cell["columns"]) == set(order), (broker, arm)


@pytest.mark.parametrize("name", ["parity-2026-11-29.json", "oracle-2026-11-29.json", "volmatch-2026-11-29.json"])
def test_every_record_names_a_clean_committed_head(name):
    """Quant on #542: a record is reproducible from its git_head only when it was built from a clean tree (the script
    refuses a dirty one); the 11-29 records were not."""
    rec = json.loads((RECORD.parent / name).read_text())
    assert len(rec["git_head"]) == 40 and rec["git_dirty"] is False
