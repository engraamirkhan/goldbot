"""scripts/research/train_seq1_emb_v2.py: the ADR 0113 C1 guards (threads, ci_local, --record, the disk floor),
sealed years refused before anything runs, and the seq1-emb-v3 stability gate (seed counts, the bars checked before
pca.json, stability-failed.json on a failure, folds only after a passing v0)."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.research import dp_v1_train as DP
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_emb_v3 as V3
from goldbot.research import seq1_embed as E
from goldbot.research.seq1_np import NpEncoder

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("train_seq1_emb_v2", ROOT / "scripts/research/train_seq1_emb_v2.py")
assert _spec is not None and _spec.loader is not None
R = importlib.util.module_from_spec(_spec)
sys.modules["train_seq1_emb_v2"] = R
_spec.loader.exec_module(R)


@pytest.fixture(autouse=True)
def _restore_thread_env(monkeypatch):
    for v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):          # main() sets them; restored after each test
        monkeypatch.setenv(v, "1")


def test_ci_local_is_detected_as_a_program_not_as_a_mention():
    assert R.ci_local_running(["bash scripts/ci_local.sh --full", "python x.py"])
    assert R.ci_local_running(["/Users/x/goldbot/scripts/ci_local.sh"])
    for wrapped in ("bash -e scripts/ci_local.sh", "/usr/bin/env bash scripts/ci_local.sh",
                    "caffeinate -i bash scripts/ci_local.sh", "nice -n 5 /bin/sh ./scripts/ci_local.sh --flake-rerun"):
        assert R.ci_local_running([wrapped]), wrapped                     # code review LOW 2 on #556
    assert not R.ci_local_running(["claude -p never alongside a full ci_local.sh run", "pgrep -f ci_local.sh",
                                   "grep ci_local.sh notes.md"])


@pytest.mark.parametrize("argv, msg", [
    (["--threads", "12", "--record"], "8 threads"),
    (["--years", "2008-2009", "--record"], "test_old"),
    (["--years", "2018", "--record"], "confirm"),
])
def test_refusals_before_any_work(argv, msg):
    with pytest.raises((SystemExit, PermissionError), match=msg):
        R.main(argv)


def test_the_recorded_fits_need_record_and_the_disk_floor(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "ci_local_running", lambda: False)
    monkeypatch.setattr(R, "caffeinate", lambda: None)
    with pytest.raises(SystemExit, match="--record"):
        R.main(["--out", str(tmp_path)])
    with pytest.raises(SystemExit, match="15"):
        R.main(["--record", "--min-free-gib", "5", "--out", str(tmp_path)])


# ---------------------------------------------------------------------------------------------- the stability gate
# run_fold with the corpus and the fit stubbed (no market data, no torch): the seq1-emb-v3 stability bars are checked
# on the frozen 20k view sample before pca.json is written; a failure leaves stability-failed.json only.
SEEDS = list(V3.SPEC.base.seeds)
OUTPUTS = ("pca.json", "manifest.json", "summary.json")


def _corpus(n: int = 400) -> V.Corpus:
    rng = np.random.default_rng(2)
    X5 = rng.normal(0, 1, (n, 5, V3.SPEC.base.window)).astype(np.float32)
    X5[:, 4] = 1.0
    dec = pd.Timestamp("2011-03-01", tz="UTC").value + np.arange(n, dtype=np.int64) * pd.Timedelta(hours=6).value
    return V.Corpus(X5, np.full(n, 4, np.int8), np.full(n, "XAUUSD:1h", dtype=object), dec,
                    dec - pd.Timedelta(days=4).value)


def _views(m: int = 60) -> tuple[np.ndarray, np.ndarray]:
    """m decisions' three views (random valid windows, the 1h channel) and their corpus cells: 20 gold, the rest FX."""
    rng = np.random.default_rng(3)
    X = rng.normal(0, 1, (m, 3, V.S.n_inputs(V3.SPEC.base), V3.SPEC.base.window)).astype(np.float32)
    X[:, :, 4, :] = 1.0
    X[:, :, 5:, :] = 0.0
    X[:, :, 5 + V.ENC_TFS.index("1h"), :] = 1.0
    cells = np.array(["XAUUSD:1h"] * 20 + ["EURUSD:1h"] * (m - 20), dtype=object)
    return X, cells


class _Disk:
    paused_s = 0.0


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """build_corpus and fit stubbed; every seed returns the same untrained weights (identical codes, every bar
    passes) unless a test patches linear_cka. Torch is stubbed for the manifest's version string."""
    calls: dict[str, Any] = {"build_corpus": 0, "fit": 0, "val_loss": {}}
    X, cells = _views()
    monkeypatch.setattr(V3, "STAB_SAMPLE_V0", V3.views_sha256(X[:V3.STABILITY_N]))   # the stub draw is "frozen"

    def build_corpus(*a, **kw):
        calls["build_corpus"] += 1
        c = _corpus()
        return c, {"counts": {"XAUUSD:1h": len(c)}, "corpus_sha256": c.sha256(), "n": len(c)}, \
            {"views": X, "views_cell": cells}

    def fit(corpus, *, seed, spec, **kw):
        calls["fit"] += 1
        kw["stats"]["epoch_s"] = [0.1]
        art = V.random_artifact(spec, seed=SEEDS[0])
        return art.model_copy(update={"val_loss": calls["val_loss"].get(seed, 0.85), "n_train": 300,
                                      "n_val": 80, "best_epoch": 3})

    monkeypatch.setattr(V, "build_corpus", build_corpus)
    monkeypatch.setattr(V, "fit", fit)
    monkeypatch.setattr(V, "embed_views", lambda art, Xv: NpEncoder.from_artifact(art).embed_views(Xv))
    monkeypatch.setattr(V, "pretext_loss", lambda *a, **kw: 0.9)
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(__version__="stub"))
    a = argparse.Namespace(out=str(tmp_path / "fits"), raw=str(tmp_path / "raw"), corpus_n=400, pca_n=60, oof_n=100)
    return a, calls


def _run(fold: str, a: argparse.Namespace, spec=V3.SPEC) -> dict:
    return R.run_fold(fold, a, ["XAUUSD"], [2011], spec, {}, _Disk())


def test_stability_gate_writes_failed_only(stubbed, monkeypatch):
    a, _ = stubbed
    monkeypatch.setattr(E, "linear_cka", lambda x, y: 0.5)
    with pytest.raises(SystemExit, match="stability"):
        _run("v0", a)
    d = Path(a.out) / "fold-v0"
    rec = json.loads((d / "stability-failed.json").read_text())
    assert not any((d / f).exists() for f in OUTPUTS)
    assert rec["values"]["cka_mean"] == 0.5 and rec["passed"]["cka_mean"] is False and rec["all_pass"] is False
    assert rec["bars"] == json.loads(json.dumps(V3.bars_for("v0"))) and rec["seeds"] == SEEDS
    assert len(rec["artifact_sha256"]) == 5 and len(rec["code_sha"]) == 40 and rec["n_rows"] == 60
    assert rec["n_gold"] == 20 and rec["sample_sha256"] == V3.STAB_SAMPLE_V0 and len(rec["stride_sha256"]) == 64
    assert rec["n_views"] == 60 and rec["spec_id"] == V3.SPEC_ID


def test_information_leg_gates_every_seed(stubbed):
    """Only a non-served seed (the fourth) is above VAL_LOSS_MAX_V0: the gate fails and writes stability-failed.json
    with every seed's loss in seed order."""
    a, calls = stubbed
    calls["val_loss"] = {SEEDS[3]: 0.8945}
    with pytest.raises(SystemExit, match="val_loss_max"):
        _run("v0", a)
    d = Path(a.out) / "fold-v0"
    rec = json.loads((d / "stability-failed.json").read_text())
    assert rec["val_losses"] == [0.85, 0.85, 0.85, 0.8945, 0.85] and rec["passed"]["val_loss_max"] is False
    assert rec["passed"]["cka_mean"] is True and not any((d / f).exists() for f in OUTPUTS)


def test_non_finite_codes_write_a_failed_record(stubbed, monkeypatch):
    a, _ = stubbed

    def nan_codes(art, Xv):
        z = NpEncoder.from_artifact(art).embed_views(Xv)
        z[0, 0] = np.nan
        return z

    monkeypatch.setattr(V, "embed_views", nan_codes)
    with pytest.raises(SystemExit, match="stability"):
        _run("v0", a)
    rec = json.loads((Path(a.out) / "fold-v0" / "stability-failed.json").read_text())
    assert rec["diagnostics"]["codes_finite"] is False and rec["all_pass"] is False


def test_a_stable_fit_writes_its_record_and_load_fold_accepts_it(stubbed):
    a, calls = stubbed
    calls["val_loss"] = {SEEDS[1]: 0.86}
    res = _run("v0", a)
    d = Path(a.out) / "fold-v0"
    assert all((d / f).exists() for f in OUTPUTS) and not (d / "stability-failed.json").exists()
    assert res["stability"]["all_pass"] is True and "cka" not in res
    summary = json.loads((d / "summary.json").read_text())
    assert summary["stability"]["artifact_sha256"] == summary["artifact_sha256"]
    assert summary["loss_in_sample_validation_per_seed"] == [0.85, 0.86, 0.85, 0.85, 0.85]   # seeds order
    assert summary["loss_in_sample_validation"] == 0.85                                    # the served seed
    sample = json.loads((d / "stability-sample.json").read_text())
    assert sample["sample_sha256"] == summary["stability"]["sample_sha256"] == V3.STAB_SAMPLE_V0
    assert sample["stride_sha256"] == summary["stability"]["stride_sha256"]
    X, _ = _views()
    assert sample["sample_sha256_raw_bytes"] == hashlib.sha256(X[:V3.STABILITY_N].tobytes()).hexdigest()
    enc = DP.load_fold(Path(a.out), "v0")
    assert enc.pca is not None and enc.pca.n_components == V3.N_Z


def test_v0_refuses_a_draw_that_is_not_the_frozen_sample(stubbed, monkeypatch):
    a, calls = stubbed
    monkeypatch.setattr(V3, "STAB_SAMPLE_V0", "0" * 64)
    with pytest.raises(SystemExit, match="frozen"):
        _run("v0", a)
    assert calls["build_corpus"] == 1 and calls["fit"] == 0
    assert not (Path(a.out) / "fold-v0" / "stability-sample.json").exists()


def test_a_recorded_sample_with_other_shas_is_never_overwritten(stubbed):
    a, calls = stubbed
    d = Path(a.out) / "fold-v0"
    d.mkdir(parents=True)
    (d / "stability-sample.json").write_text(json.dumps({"sample_sha256": "a" * 64, "stride_sha256": "b" * 64}))
    with pytest.raises(SystemExit, match="stability-sample.json"):
        _run("v0", a)
    assert calls["fit"] == 0 and json.loads((d / "stability-sample.json").read_text())["sample_sha256"] == "a" * 64


def test_a_reused_encoder_of_another_spec_is_refused(stubbed):
    a, calls = stubbed
    d = Path(a.out) / "fold-v0"
    d.mkdir(parents=True)
    v2 = V.random_artifact(V.SPEC, seed=SEEDS[0])                     # a seq1-emb-v2 file left in the fold dir
    (d / f"encoder-seed{SEEDS[0]}.json").write_text(v2.model_dump_json())
    with pytest.raises(SystemExit, match="spec"):
        _run("v0", a)
    assert calls["fit"] == 0


def test_v0_refuses_fewer_than_card_seeds(stubbed):
    a, calls = stubbed
    three = V3.SPEC.model_copy(update={"base": V3.SPEC.base.model_copy(update={"seeds": tuple(SEEDS[:3])})})
    with pytest.raises(SystemExit, match="5 seeds"):
        _run("v0", a, three)
    assert (calls["build_corpus"], calls["fit"]) == (0, 0)


def test_folds_refuse_without_passing_v0(stubbed, monkeypatch):
    a, calls = stubbed
    with pytest.raises(SystemExit, match="v0"):                       # no v0 yet
        _run("2014", a)
    assert (calls["build_corpus"], calls["fit"]) == (0, 0)
    v0 = Path(a.out) / "fold-v0"                                      # a v0 summary without a record (as v2's)
    v0.mkdir(parents=True)
    (v0 / "summary.json").write_text(json.dumps({"fold": "v0", "seeds": SEEDS}))
    with pytest.raises(SystemExit, match="v0"):
        _run("2014", a)
    assert (calls["build_corpus"], calls["fit"]) == (0, 0)
    (v0 / "summary.json").unlink()
    _run("v0", a)                                                     # a passing v0
    n = calls["fit"]

    def started(*a_, **kw):
        raise RuntimeError("fold started")

    monkeypatch.setattr(V, "build_corpus", started)
    with pytest.raises(RuntimeError, match="fold started"):           # the fold passes the gate and starts
        _run("2014", a)
    assert calls["fit"] == n


def test_a_failed_gate_is_terminal(stubbed, monkeypatch):
    """Kill rule (amendment §4): after any failed gate, a v0 re-run and every fold are refused before any work, the
    failed record is never removed, and load_fold refuses the fit dir."""
    a, calls = stubbed
    with monkeypatch.context() as m:
        m.setattr(E, "linear_cka", lambda x, y: 0.5)
        with pytest.raises(SystemExit, match="stability"):
            _run("v0", a)
    failed = Path(a.out) / "fold-v0" / "stability-failed.json"
    before = failed.read_bytes()
    n = (calls["build_corpus"], calls["fit"])
    for fold in ("v0", "2014"):
        with pytest.raises(SystemExit, match="kill rule"):
            _run(fold, a)
    assert (calls["build_corpus"], calls["fit"]) == n and failed.read_bytes() == before
    v0 = Path(a.out) / "fold-v0"                                      # even a planted passing summary stays refused
    (v0 / "summary.json").write_text(json.dumps({"fold": "v0"}))
    with pytest.raises(SystemExit, match="kill rule"):
        _run("v0", a)
    with pytest.raises(DP.EncoderRefused, match="stability-failed"):
        DP.load_fold(Path(a.out), "v0")
    assert failed.exists()


def test_record_runs_pin_the_draw_and_the_epochs(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "ci_local_running", lambda: False)
    monkeypatch.setattr(R, "caffeinate", lambda: None)
    with pytest.raises(SystemExit, match="100000"):
        R.main(["--record", "--pca-n", "50000", "--out", str(tmp_path), "--raw", str(tmp_path)])
    with pytest.raises(SystemExit, match="--max-epochs"):
        R.main(["--record", "--max-epochs", "3", "--out", str(tmp_path), "--raw", str(tmp_path)])


def test_the_folds_run_after_v0():
    assert R.fold_order(["2014", "2015", "v0"]) == ["v0", "2014", "2015"]
    assert R.fold_order(["2016"]) == ["2016"]
    assert R.parser().get_default("folds").split(",")[0] == "v0"
