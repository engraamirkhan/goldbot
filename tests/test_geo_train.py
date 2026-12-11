"""geo-v1 S4 research wiring (goldbot/research/geo_train.py): S2's loop driven by S1's model through `V1Trainer`, the
design an artifact needs to be served again inside its sha, and the K / history-gate reads. Synthetic rows only; no
K is booked and no real row is read."""
from __future__ import annotations

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research import geo_labels as GL
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_train as GT
from goldbot.research import geo_v1 as G
from goldbot.research import windows as WN
from goldbot.research.registry import VERDICT
from tests.research.test_geo_v1 import BOOKED, FAST, _rows

NOW = pd.Timestamp("2026-12-11 23:50", tz="UTC")


def _trainer(rows: pd.DataFrame) -> GT.V1Trainer:
    return GT.V1Trainer(market=G.market_columns(rows), k_refs="901", registry_rows=BOOKED, spec=FAST)


def _history() -> pd.DataFrame:
    """History rows in the loop's shape (`geo_jobs.history_frame` adds family and decided_ns the same way)."""
    rows = _rows(60, years=range(2012, 2018), seed=4)
    return rows.assign(family="scalp", decided_ns=epoch_ns(pd.DatetimeIndex(rows["decision_utc"])))


def _demo(n: int = 400) -> pd.DataFrame:
    """Demo rows in the shape the loader gives the loop (decided 2026-11-16 .. 12-10, closed an hour later)."""
    rows = _rows(n, years=range(2026, 2027), seed=5)
    dec = pd.DatetimeIndex(np.linspace(pd.Timestamp("2026-11-16 08:00", tz="UTC").value,
                                       pd.Timestamp("2026-12-10 18:00", tz="UTC").value, len(rows)).astype("int64"),
                           tz="UTC")
    rows["decision_utc"] = dec
    rows["horizon_end_utc"] = dec + pd.Timedelta(seconds=3660)
    rows["decided_ns"] = epoch_ns(dec)
    rows["closed_ns"] = rows["decided_ns"] + 3_600_000_000_000
    rows["read_rule"] = "engine_read-2"
    rows["family"] = "scalp"
    rows["arm_id"] = rows["arm"]
    rows["taken"] = np.arange(len(rows)) % 3 == 0
    return rows


def _artifact(db: Database, t: GT.V1Trainer, rows: pd.DataFrame, heads: dict[str, str]) -> gs.GeoModel:
    m = gs.build(heads=heads, columns=t.columns, parent_sha=None, kind="refit", spec_version=t.spec_version,
                 feature_version=t.feature_version, data_cutoff_ns=1, rows_sha=gs.rows_sha(rows), seed=FAST.seed,
                 code_sha="c" * 40, report={})
    gs.put(db, m, now=NOW)
    return gs.load(db, m.model_sha)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


def test_a_refit_records_its_vocabularies_inside_the_artifacts_sha(db: Database) -> None:
    hist = _history()
    t = _trainer(hist)
    heads = t.fit(hist, np.ones(len(hist)), init=None, params=None, seed=1)
    assert {"mean", "q20", "q80"} <= set(heads)
    loaded = _artifact(db, t, hist, heads)
    meta = GT.decode_meta(loaded.feature_version)
    assert meta.arms == ("Z3D", "Z9D") and meta.tfs == ("5m",) and meta.sigma_ref > 0
    again = GT.V1Trainer.from_model(loaded, k_refs="901", registry_rows=BOOKED, spec=FAST)
    assert again.columns == t.columns and again.market_columns == t.market_columns and len(t.columns) == 40
    # the vocabulary is inside sha256(body): changing it changes the sha, so load can never serve another's design
    other = gs.build(heads=heads, columns=t.columns, parent_sha=None, kind="refit", spec_version=t.spec_version,
                     feature_version=GT.encode_meta(meta.model_copy(update={"arms": ("Z9D", "Z3D")})),
                     data_cutoff_ns=1, rows_sha=loaded.rows_sha, seed=FAST.seed, code_sha="c" * 40, report={})
    assert other.model_sha != loaded.model_sha


def test_a_fine_tune_appends_the_specs_trees_on_the_parents_design(db: Database) -> None:
    hist = _history()
    t = _trainer(hist)
    parent = _artifact(db, t, hist, t.fit(hist, np.ones(len(hist)), init=None, params=None, seed=1))
    ft = GT.V1Trainer.from_model(parent, k_refs="901", registry_rows=BOOKED, spec=FAST)
    demo = _demo()
    child = ft.fit(demo, np.ones(len(demo)), init=parent.heads(), params=gl.FINETUNE, seed=2)
    for h, s in parent.heads().items():
        assert lgb.Booster(model_str=child[h]).current_iteration() == \
            lgb.Booster(model_str=s).current_iteration() + FAST.ft_trees
    assert ft.feature_version == parent.feature_version                  # the parent's vocabularies and sigma_ref


def test_fine_tune_params_other_than_the_specs_are_refused(db: Database) -> None:
    hist = _history()
    t = _trainer(hist)
    parent = _artifact(db, t, hist, t.fit(hist, np.ones(len(hist)), init=None, params=None, seed=1))
    ft = GT.V1Trainer.from_model(parent, k_refs="901", registry_rows=BOOKED, spec=FAST)
    wider = gl.FINETUNE.model_copy(update={"num_boost_round": 60})
    with pytest.raises(ValueError, match="FINETUNE"):
        ft.fit(_demo(), np.ones(400), init=parent.heads(), params=wider, seed=2)


def test_value_is_the_chosen_templates_net_r_at_f_1_and_zero_for_a_skip() -> None:
    hist = _history()
    t = _trainer(hist)
    heads = t.fit(hist, np.ones(len(hist)), init=None, params=None, seed=1)
    d = t.predict(heads, hist)
    v = t.value(heads, hist)
    net = hist[GL.NET_COLS].to_numpy(dtype=float)
    i = np.arange(len(hist))
    want = np.where(d["skip"], 0.0, net[i, d["tpl"].to_numpy()])
    assert np.allclose(v, want) and (d["skip"].any() or (v != 0).all())


def test_the_weekly_refit_runs_s1s_model_through_s2s_loop_and_holds_without_the_history_pass(
        db: Database, tmp_path: Path) -> None:
    """End to end on synthetic rows: refit writes one artifact from geo_v1's heads; with no PASS completion row the
    challenger is held (geo:gate_not_pass) and nothing is served."""
    hist = _history()
    t = _trainer(hist)
    run = gl.refit(db, demo=_demo(), history=hist, probe=hist.iloc[:50], trainer=t, now=NOW, seed=3,
                   code_sha="c" * 40, registry_rows=BOOKED, history_trial=BOOKED[0], prequential=None,
                   booked_loop_sha=gl.loop_sha(), read_ledger=tmp_path / "window_reads.jsonl",
                   booked_read_key="k" * 64, booked_spec_sha=G.spec_sha(FAST))
    assert run.status == "WARN" and run.challenger_sha is not None and run.published == 0
    assert "geo:gate_not_pass" in run.warnings and gs.serving(db) is None
    assert run.rows_in > 0 and run.challenger_weights_changed > 0
    m = gs.load(db, run.challenger_sha)
    assert GT.decode_meta(m.feature_version).sigma_ref > 0


def _k(config: dict) -> list[dict]:
    return [{"trial": 950, "ts": "2026-12-12T00:00:00Z", "config_hash": "kk", "status": "booked", "config": config}]


def test_k_is_booked_only_by_a_geo_v1_trial_row_carrying_both_shas(tmp_path: Path) -> None:
    ledger = tmp_path / "window_reads.jsonl"
    assert GT.booked(_k({"spec": "geo-v1", "spec_sha": "s" * 64}), ledger) is None           # no loop_sha
    assert GT.booked(_k({"spec": "sr-v4", "spec_sha": "s", "loop_sha": "l"}), ledger) is None
    k = GT.booked(_k({"spec": "geo-v1", "spec_sha": "s" * 64, "loop_sha": "l" * 64}), ledger)
    assert k is not None and k.read_key is None and k.k_refs == "950" and k.loop_sha == "l" * 64
    WN.record_read_once(ledger, G.FAMILY, "learn", ref={"read_key": "r" * 64})
    k2 = GT.booked(_k({"spec": "geo-v1", "spec_sha": "s" * 64, "loop_sha": "l" * 64}), ledger)
    assert k2 is not None and k2.read_key == "r" * 64


def test_the_history_gate_needs_the_pass_completion_row_and_the_continue_verdict(tmp_path: Path) -> None:
    ledger = tmp_path / "window_reads.jsonl"
    rows = _k({"spec": "geo-v1", "spec_sha": "s" * 64, "loop_sha": "l" * 64})
    WN.record_read_once(ledger, G.FAMILY, "learn", ref={"read_key": "r" * 64})
    k = GT.booked(rows, ledger)
    assert GT.history_gate(rows, ledger, None) == (False, "history read: K not booked")
    assert not GT.history_gate(rows, ledger, k)[0]                                   # no completion row
    gs.record_history_read_done(ledger, gs.GeoReadDone(read_key="r" * 64, spec_sha="s" * 64, verdict="PASS",
                                                       gate_sha="g" * 64, written_ns=1))
    ok, why = GT.history_gate(rows, ledger, k)
    assert not ok and "continue" in why                                              # no evaluator verdict yet
    def verdict(decision: str) -> dict:
        return {"status": VERDICT, "ts": "2026-12-13T00:00:00Z", "decision": decision, "config_hash": "v",
                "verdict_of": {"ts": "2026-12-12T00:00:00Z", "config_hash": "kk"}}
    assert not GT.history_gate([*rows, verdict("stop")], ledger, k)[0]
    assert GT.history_gate([*rows, verdict(gl.HISTORY_PASS)], ledger, k) == (True, "history read PASS")


def test_a_design_meta_a_newer_release_wrote_with_an_extra_field_still_decodes() -> None:
    meta = GT.DesignMeta(arms=("Z9D",), tfs=("5m",), sigma_ref=0.4)
    newer = json.dumps({**meta.model_dump(mode="json"), "newer_field": [1]})
    assert GT.decode_meta(newer) == meta


def test_an_unknown_registry_file_reads_as_nothing_booked(tmp_path: Path) -> None:
    assert GT.read_registry(tmp_path / "missing.jsonl") == []
    p = tmp_path / "r.jsonl"
    p.write_text(json.dumps({"trial": 1}) + "\n")
    assert GT.read_registry(p) == [{"trial": 1}]
