"""dp-v1 E1 / S1 heads trainer (goldbot/research/dp_v1_train.py; card docs/research/prereg-2026-11-29-deep-policy.md
rev 2 §2.2, §2.3, §3, §5, §10, §11). Synthetic rows and PCs, a torch-free random encoder and the committed
tests/research/fixtures/seq1_np only: no market data and no history-replay label is read here."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data import holdout_guard as HG
from goldbot.research import dp_v1_train as DP
from goldbot.research import objective as O
from goldbot.research import run_manifest as RM
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_emb_v3 as V3
from goldbot.research import sr_v4 as V4
from goldbot.research.seq1_np import NpEncoder
from goldbot.risk import sizing
from tests.research.test_seq1_emb_v2 import _minutes
from tests.research.test_sr_v4 import DC, TWO, synth
from tests.test_run_manifest import git_repo

ROOT = Path(__file__).parents[2]
CFG = V4.CARD
ARMS = ("RBR15", "Z5P")
ORDERS = {a: TWO for a in ARMS}
DV = "hr-rows:" + "a" * 64


# ---------------------------------------------------------------------------------------------- fixtures
def _rows() -> dict[str, pd.DataFrame]:
    return {a: synth(a, per_day=1, seed=11 + i) for i, a in enumerate(ARMS)}


def _pcs(rows: dict[str, pd.DataFrame], *, drop: int = 5, seed: int = 3) -> dict[str, pd.DataFrame]:
    """PC1..PC4 ~ N(0, 1) per candidate; the first `drop` candidates of each arm have no full views."""
    rng = np.random.default_rng(seed)
    out = {}
    for a, r in rows.items():
        ids = r["candidate_id"].astype(str).to_numpy()[drop:]
        out[a] = pd.DataFrame(rng.normal(size=(len(ids), 4)), columns=list(DP.PCS),
                              index=pd.Index(ids, name="candidate_id"))
    return out


@pytest.fixture(scope="module")
def rows() -> dict[str, pd.DataFrame]:
    return _rows()


@pytest.fixture(scope="module")
def pcs(rows) -> dict[str, pd.DataFrame]:
    return _pcs(rows)


def _row(status: str = "evaluated", *, head: str = "E1", trial: int | None = 7, rule_ref: str = DP.PREREG,
         family: str = DP.REGISTRY_FAMILY, quarter: str | None = "2026Q4") -> dict[str, Any]:
    cfg = DP.K_CONFIG[head]
    row = {"trial": trial, "ts": f"2026-12-03T10:0{trial or 0}:00+00:00", "config": dict(cfg),
           "config_hash": f"hash-{head}-{trial}", "status": status, "rule_ref": rule_ref, "family": family}
    if quarter is not None:
        row["budget_quarter"] = quarter
    return row


BOOKED = {"E1": _row(head="E1", trial=7), "S1": _row(head="S1", trial=8)}
REFS = f"{BOOKED['E1']['ts']},{BOOKED['S1']['config_hash']}"
REG = {"path": "registry.jsonl", "sha256": "r" * 64, "rows": 2, "max_ts": BOOKED["S1"]["ts"]}
K_ROWS = DP.k_refs(BOOKED)
V4REC = {"orders": {a: list(o) for a, o in ORDERS.items()}, "report_sha256": "b" * 64}


_STABLE = object()


def _stability(fold: str, seeds: list[int], shas: list[str]) -> dict[str, Any]:
    """A seq1-emb-v3 stability record of identical seeds' codes on the frozen sample: every bar passes."""
    z = np.random.default_rng(4).normal(size=(500, V3.N_Z)) * np.arange(V3.N_Z, 0, -1)
    rec = V3.stability([z] * len(seeds), embs_stride=[z[::5]] * len(seeds), gold=np.arange(500) < 100,
                       val_losses=[0.85] * len(seeds), baselines={"fit_mean": 1.0, "trailing_range": 1.1},
                       seeds=seeds, shas=shas, fold=fold, n_views=V3.PCA_VIEWS, sample_sha256=V3.STAB_SAMPLE_V0,
                       stride_sha256="t" * 64,
                       code_sha="c" * 40, code_dirty=False)
    return dict(json.loads(rec.model_dump_json()))


FIXTURE_V2 = ROOT / "tests/research/fixtures/seq1_emb_v2_v0_summary.json"


def _fit_dir(tmp: Path, fold: str, *, cutoff: pd.Timestamp | None = None, embargo: str | None = None,
             stability: Any = _STABLE, spec: Any = None, per_seed: Any = _STABLE) -> Path:
    """A fit dir laid out as scripts/research/train_seq1_emb_v2.py writes it, with a torch-free untrained encoder at
    the card's first seed, a PCA fit on its codes of random windows and a passing stability record over the fold's
    seeds (v0 five, a fold three; the other seeds' shas are placeholders). `stability=None` leaves the record out."""
    seeds = V3.fold_seeds(fold)
    art = V.random_artifact(spec or V3.SPEC, seed=seeds[0]).model_copy(update={"val_loss": 0.85})
    rng = np.random.default_rng(1)
    X = rng.normal(0, 1, (40, 3, V.S.n_inputs(V.SPEC.base), V.SPEC.base.window)).astype(np.float32)
    X[:, :, 4, :] = 1.0
    pca = V.fit_pca(NpEncoder.from_artifact(art).embed_views(X), encoder_sha256=art.sha256)
    d = tmp / f"fold-{fold}"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"encoder-seed{seeds[0]}.json").write_text(art.model_dump_json())
    (d / "pca.json").write_text(pca.model_dump_json())
    cut = cutoff if cutoff is not None else V.fold_cutoff(None if fold == "v0" else int(fold))
    shas = [art.sha256, *(f"{i}" * 64 for i in range(1, len(seeds)))]
    summary: dict[str, Any] = {"fold": fold, "cutoff": str(cut), "embargo": embargo or str(V.fold_embargo()),
                               "seeds": seeds, "artifact_sha256": shas, "pca": {"sha256": pca.sha256},
                               "loss_in_sample_validation_per_seed": [0.85] * len(seeds)}
    if per_seed is not _STABLE:
        summary["loss_in_sample_validation_per_seed"] = per_seed
    if stability is _STABLE:
        summary["stability"] = _stability(fold, seeds, shas)
    elif stability is not None:
        summary["stability"] = stability
    (d / "summary.json").write_text(json.dumps(summary))
    (d / "stability-sample.json").write_text(json.dumps({"sample_sha256": V3.STAB_SAMPLE_V0,
                                                         "stride_sha256": "t" * 64}))
    (d / "manifest.json").write_text(json.dumps({"seeds": seeds, "artifact_sha256": shas,
                                                 "pca_sha256": pca.sha256, "labels_read": 0, "k_booked": 0}))
    return tmp


# ---------------------------------------------------------------------------------------------- the five named tests
def test_s1_residual_uses_cross_fitted_v4_never_e1(rows, pcs, monkeypatch):
    d = DP.head_design(rows, ORDERS, pcs, fold=2015, dc=DC)
    # the training offsets are cross-fitted: block b's rows come from a v4 fit on the purged rest, never in sample
    arm = "RBR15"
    train, _ = DP.fold_rows(rows[arm], arm, 2015)
    block = DP.inner_blocks(train)
    assert sorted(set(block)) == list(range(DP.INNER_FOLDS))
    got = d.train.set_index("candidate_id")["g_v4"]
    full = V4.fit(train, TWO, CFG, "15m").predict_gross(V4.design(train, TWO))
    for b in range(DP.INNER_FOLDS):
        m = DP.inner_train_mask(train, block, b, CFG.embargo_days[arm])
        want = V4.fit(train[m], TWO, CFG, "15m").predict_gross(V4.design(train[block == b], TWO))
        ids = train.loc[block == b, "candidate_id"].astype(str)
        keep = ids.isin(got.index).to_numpy()
        np.testing.assert_allclose(got.reindex(ids[keep]).to_numpy(), want[keep], rtol=0, atol=1e-12)
    in_sample = pd.Series(full, index=train["candidate_id"].astype(str)).reindex(got.index[got.index.str.startswith(arm)])
    assert np.abs(got[in_sample.index].to_numpy() - in_sample.to_numpy()).max() > 1e-6
    # S1's label is the v4 residual in clipped template-0 R
    e = O.clip_r(d.train["gross"].to_numpy()) - d.train["g_v4"].to_numpy()
    np.testing.assert_array_equal(DP.s1_target(d.train), np.log(e * e + DP.S1_EPS))
    # and never E1's output: S1 is identical whatever E1 fits
    k = K_ROWS
    base = DP.fit_heads(d.train, fold="2015", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                        k_rows=k)
    wild = DP.LinearHead(head="E1", columns=DP.COLS_E1, center=(0.0,) * 4, scale=(1.0,) * 4, coef=(9.0,) * 4,
                         intercept=5.0)
    monkeypatch.setattr(DP, "fit_e1", lambda *a, **kw: wild)
    other = DP.fit_heads(d.train, fold="2015", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                         k_rows=k)
    assert other.e1 == wild and other.e1 != base.e1
    assert other.s1 == base.s1 and other.sigma_ref == base.sigma_ref


def test_fold_purge_and_97_6d_embargo(rows, tmp_path):
    assert DP.FOLD_EMBARGO == V.fold_embargo() == pd.Timedelta("97 days 14:24:00")
    assert round(DP.FOLD_EMBARGO / pd.Timedelta(days=1), 1) == 97.6
    for arm, r in rows.items():
        emb = pd.Timedelta(days=CFG.embargo_days[arm])
        for y in DP.OOF_YEARS:
            train, test = DP.fold_rows(r, arm, y)
            first = test["decision_utc"].min()
            assert (train["decision_utc"] < pd.Timestamp(f"{y}-01-01", tz="UTC")).all()
            assert (train["horizon_end_utc"] < first - emb).all()        # purged on horizon end, arm embargo
            assert (pd.DatetimeIndex(test["decision_utc"]).year == y).all()
            block = DP.inner_blocks(train)
            for b in range(DP.INNER_FOLDS):
                m = DP.inner_train_mask(train, block, b, CFG.embargo_days[arm])
                lo = train.loc[block == b, "decision_utc"].min()
                hi = train.loc[block == b, "horizon_end_utc"].max()
                fit = train[m]
                assert not (block[m] == b).any()
                assert ((fit["horizon_end_utc"] < lo - emb) | (fit["decision_utc"] >= hi + emb)).all()
    # a fold's PCs come only from an encoder whose corpus stopped 97.6 d before the fold
    enc = DP.load_fold(_fit_dir(tmp_path / "ok", "2014"), "2014")
    assert enc.pca is not None and enc.pca.n_components == V3.N_Z
    assert DP.load_fold(_fit_dir(tmp_path / "v0", "v0"), "v0").sha256 == enc.sha256
    late = V.fold_cutoff(2014) + pd.Timedelta(days=30)
    with pytest.raises(DP.EncoderRefused, match="cutoff"):
        DP.load_fold(_fit_dir(tmp_path / "late", "2014", cutoff=late), "2014")
    with pytest.raises(DP.EncoderRefused, match="embargo"):
        DP.load_fold(_fit_dir(tmp_path / "short", "2014", embargo="30 days"), "2014")
    with pytest.raises(DP.EncoderRefused, match="cutoff"):        # v0 must have seen the whole learn corpus only
        DP.load_fold(_fit_dir(tmp_path / "v0late", "v0", cutoff=pd.Timestamp("2018-06-01", tz="UTC")), "v0")
    with pytest.raises(DP.EncoderRefused, match="summary"):
        DP.load_fold(tmp_path / "missing", "2015")


def test_load_fold_refuses_without_stability(tmp_path):
    seeds = V3.fold_seeds("2015")
    fit = _fit_dir(tmp_path / "ok", "2015")
    assert DP.load_fold(fit, "2015").pca is not None
    shas = json.loads((fit / "fold-2015" / "summary.json").read_text())["artifact_sha256"]
    with pytest.raises(DP.EncoderRefused, match="missing"):                  # no record: refused
        DP.load_fold(_fit_dir(tmp_path / "none", "2015", stability=None), "2015")
    failed = _stability("2015", seeds, shas)
    failed["values"]["cka_mean"] = 0.69                                       # seq1-emb-v2's mean, flags untouched
    with pytest.raises(DP.EncoderRefused, match="cka_mean"):
        DP.load_fold(_fit_dir(tmp_path / "cka", "2015", stability=failed), "2015")
    loose = _stability("2015", seeds, shas)
    loose["bars"]["cka_mean"] = [">=", 0.6]                                   # a bar other than the frozen one
    with pytest.raises(DP.EncoderRefused, match="bars"):
        DP.load_fold(_fit_dir(tmp_path / "loose", "2015", stability=loose), "2015")
    v0_bars = _stability("v0", V3.fold_seeds("v0"), [*shas, "4" * 64, "5" * 64])
    with pytest.raises(DP.EncoderRefused, match="bars"):                     # v0's information leg on a fold
        DP.load_fold(_fit_dir(tmp_path / "v0bars", "2015", stability=v0_bars), "2015")
    one = _stability("2015", seeds[:2], shas[:2])                             # fewer seeds than the fold's three
    with pytest.raises(DP.EncoderRefused, match="seeds"):
        DP.load_fold(_fit_dir(tmp_path / "two", "2015", stability=one), "2015")
    weak = _stability("2015", seeds, shas)                                   # a seed no better than trailing range
    weak["val_losses"][1] = 1.2
    weak["values"].update({"val_over_trailing_range_max": 1.2 / 1.1, "val_over_fit_mean_max": 1.2})
    with pytest.raises(DP.EncoderRefused, match="val_over_trailing_range_max"):
        DP.load_fold(_fit_dir(tmp_path / "weak", "2015", stability=weak), "2015")
    hidden = _stability("2015", seeds, shas)                                 # a loss the values do not follow
    hidden["val_losses"][2] = 2.0
    with pytest.raises(DP.EncoderRefused, match="follow"):
        DP.load_fold(_fit_dir(tmp_path / "hidden", "2015", stability=hidden), "2015")
    other = _stability("v0", V3.fold_seeds("v0"), ["a" * 64] * 5)
    other["sample_sha256"] = "f" * 64                                         # v0 read on another sample
    d = _fit_dir(tmp_path / "v0s", "v0", stability=other)
    s = json.loads((d / "fold-v0" / "summary.json").read_text())
    s["stability"]["artifact_sha256"] = s["artifact_sha256"]
    (d / "fold-v0" / "summary.json").write_text(json.dumps(s))
    with pytest.raises(DP.EncoderRefused, match="STAB_SAMPLE_V0"):
        DP.load_fold(d, "v0")
    v2rec = _stability("2015", seeds, shas)
    v2rec["spec_id"] = "seq1-emb-v2"                                          # a record of another spec
    with pytest.raises(DP.EncoderRefused, match="seq1-emb-v3"):
        DP.load_fold(_fit_dir(tmp_path / "v2rec", "2015", stability=v2rec), "2015")


def test_load_fold_binds_the_spec_the_losses_and_the_kill_rule(tmp_path):
    with pytest.raises(DP.EncoderRefused, match="spec"):                     # a seq1-emb-v2 encoder (dim 8)
        DP.load_fold(_fit_dir(tmp_path / "v2", "2015", spec=V.SPEC), "2015")
    assert DP.ENCODER_SPEC == V3.SPEC_ID
    with pytest.raises(DP.EncoderRefused, match="per seed"):                 # record and summary disagree
        DP.load_fold(_fit_dir(tmp_path / "ps", "2015", per_seed=[0.85, 0.80, 0.85]), "2015")
    fit = _fit_dir(tmp_path / "served", "2015")                                # the served artifact's own loss
    f = next((fit / "fold-2015").glob("encoder-seed*.json"))
    art = json.loads(f.read_text())
    art["val_loss"] = 0.87
    f.write_text(json.dumps(art))
    with pytest.raises(DP.EncoderRefused, match="val_loss"):
        DP.load_fold(fit, "2015")
    for name, sample in (("nosample", None), ("othersample", {"sample_sha256": "e" * 64, "stride_sha256": "t" * 64})):
        fit = _fit_dir(tmp_path / name, "2015")                               # amendment A5: the sample sha binds
        sfile = fit / "fold-2015" / "stability-sample.json"
        if sample is None:
            sfile.unlink()
        else:
            sfile.write_text(json.dumps(sample))
        with pytest.raises(DP.EncoderRefused, match="stability-sample"):
            DP.load_fold(fit, "2015")
    ok = _fit_dir(tmp_path / "kill", "2015")
    assert DP.load_fold(ok, "2015").pca is not None
    (ok / "fold-v0").mkdir()
    (ok / "fold-v0" / "stability-failed.json").write_text("{}")             # any failed gate closes the route
    with pytest.raises(DP.EncoderRefused, match="stability-failed"):
        DP.load_fold(ok, "2015")


def test_load_fold_refuses_seq1_emb_v2_v0(tmp_path):
    """The recorded seq1-emb-v2 v0 (5-seed mean CKA 0.690; only its load_fold fields are in the fixture) passes the
    cutoff, embargo and seed checks and is refused on stability: as recorded (no record), and with a record built
    from its own CKA numbers."""
    rec = json.loads(FIXTURE_V2.read_text())["summary"]
    assert rec["cka"]["mean"] == pytest.approx(0.69, abs=0.001) and len(rec["cka"]["pairwise"]) == 10
    d = tmp_path / "fold-v0"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps(rec))
    (d / "manifest.json").write_text(json.dumps({"seeds": rec["seeds"], "artifact_sha256": rec["artifact_sha256"],
                                                 "pca_sha256": rec["pca"]["sha256"], "labels_read": 0}))
    with pytest.raises(DP.EncoderRefused, match="stability record is missing"):
        DP.load_fold(tmp_path, "v0")
    own = _stability("v0", rec["seeds"], rec["artifact_sha256"])
    own["pairwise_cka"] = rec["cka"]["pairwise"]
    own["values"].update({"cka_mean": rec["cka"]["mean"], "cka_pair_min": min(rec["cka"]["pairwise"])})
    (d / "summary.json").write_text(json.dumps({**rec, "stability": own}))
    with pytest.raises(DP.EncoderRefused, match="cka_mean 0.6899") as e:
        DP.load_fold(tmp_path, "v0")
    assert "cka_pair_min" in str(e.value)


def test_refuses_before_k_booked(rows, pcs, tmp_path):
    with pytest.raises(DP.KNotBooked, match="--k-booked"):
        DP.require_k_booked(None, [BOOKED["E1"], BOOKED["S1"]])
    with pytest.raises(DP.KNotBooked, match="S1"):
        DP.require_k_booked(REFS, [BOOKED["E1"]])
    with pytest.raises(DP.KNotBooked, match="S1"):            # a pre-registration is written before the look: no K
        DP.require_k_booked(REFS, [BOOKED["E1"], _row("preregistered", head="S1", trial=8)])
    with pytest.raises(DP.KNotBooked, match="S1"):            # a row citing another card is not this card's K
        DP.require_k_booked(REFS, [BOOKED["E1"], _row(head="S1", trial=8, rule_ref="docs/research/other.md")])
    with pytest.raises(DP.KNotBooked, match="E1"):            # booked but not named by --k-booked
        DP.require_k_booked("hash-S1-8", [BOOKED["E1"], BOOKED["S1"]])
    got = DP.require_k_booked(f"hash-E1-7, {BOOKED['S1']['ts']}", [BOOKED["E1"], BOOKED["S1"]])
    assert set(got) == {"E1", "S1"}
    # the library refuses too: nothing is written without both rows
    d = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC)
    with pytest.raises(DP.KNotBooked, match="S1"):
        DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked={"E1": BOOKED["E1"]}, registry=REG, v4=V4REC,
                        data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf")
    assert not (tmp_path / "data").exists() and not (tmp_path / "mf").exists()
    # and the driver refuses before any input is opened (the rows, fit and raw dirs below do not exist)
    reg = tmp_path / "registry.jsonl"
    reg.write_text(json.dumps(BOOKED["E1"]) + "\n")
    got_p = subprocess.run([sys.executable, str(ROOT / "scripts" / "research" / "dp_v1_train.py"), "fit",
                            "--k-booked", REFS, "--registry", str(reg), "--fit-dir", str(tmp_path / "nofit"),
                            "--rows-dir", str(tmp_path / "norows"), "--expected-sha", "a" * 64,
                            "--volmatch", str(tmp_path / "novm.json"), "--tiers", str(tmp_path / "no.csv"),
                            "--raw", str(tmp_path / "noraw"), "--out", str(tmp_path / "out")],
                           capture_output=True, text=True, cwd=ROOT)
    assert got_p.returncode != 0
    assert "KNotBooked" in got_p.stderr and "S1" in got_p.stderr
    assert "FileNotFoundError" not in got_p.stderr and "EncoderRefused" not in got_p.stderr
    assert not (tmp_path / "out").exists()


def test_artifact_rebuilds_byte_exact(rows, pcs, tmp_path):
    repo = git_repo(tmp_path / "repo")
    d = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC)
    art, m = DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                             data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf", repo=repo)
    assert m.builder == DP.BUILDER and m.model == DP.MODEL and m.spec_id == DP.SPEC_VERSION
    assert m.fold_keys == ["2016"] and m.seeds == RM.expected_seeds(DP.SPEC_VERSION, DP.manifest_key("2016"), 1,
                                                                    fold=True)
    assert m.artifact_sha256 == RM.sha256_bytes(art.model_dump_json().encode())
    assert art.sha256 == art.compute_sha256() and DP.load_artifact(art.model_dump_json()) == art
    assert art.k_rows == (f"E1:{BOOKED['E1']['ts']}:hash-E1-7", f"S1:{BOOKED['S1']['ts']}:hash-S1-8")
    assert art.fold == "2016" and m.results["registry"] == REG and "clip_audit" in m.results
    assert (art.spec_id, art.encoder_spec, art.prereg) == (DP.SPEC_VERSION, DP.ENCODER_SPEC, DP.PREREG)
    assert art.design_sha256 == next(iter(m.data_files.values()))
    assert m.train_end < pd.Timestamp("2016-01-01", tz="UTC") and m.label_end_max < pd.Timestamp("2016-01-01", tz="UTC")
    assert RM.rebuild(m, repo=repo, data_root=tmp_path / "data") == m.artifact_sha256
    # a second record of the same design gives the same bytes
    art2, m2 = DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                               data_root=tmp_path / "data2", data_version=DV, root=tmp_path / "mf2", repo=repo)
    assert m2.artifact_sha256 == m.artifact_sha256 and art2 == art
    # an edited artifact or a changed frozen constant is refused
    bad = art.model_copy(update={"sigma_ref": art.sigma_ref * 2})
    with pytest.raises(ValueError, match="sha mismatch"):
        DP.load_artifact(bad.model_dump_json())
    spec = RM.BuildSpec(data_files={k: str(tmp_path / "data" / k) for k in m.data_files},
                        settings={**m.settings, "frozen": {**m.settings["frozen"], "lambda_rows": 486.0}},
                        seeds=m.seeds, train_end=m.train_end, scaler_fit_end=m.scaler_fit_end)
    with pytest.raises(ValueError, match="frozen constants"):
        DP.build(spec)


@pytest.mark.parametrize(("decision", "horizon_end", "window"), [
    ("2018-03-01 10:00", "2018-03-01 12:00", "confirm"),
    ("2017-12-29 15:00", "2018-01-02 01:00", "confirm"),           # card §5: decided in learn, horizon in confirm
    ("2021-06-01 10:00", "2021-06-01 12:00", "confirm"),
    ("2025-11-03 10:00", "2025-11-03 12:00", "holdout"),
    ("2026-09-15 10:00", "2026-09-15 12:00", "holdout"),
    ("2009-12-15 10:00", "2009-12-15 12:00", "before learn"),
])
def test_2018_to_2026_09_raises(rows, pcs, decision, horizon_end, window):
    bad = rows["RBR15"].iloc[[-1]].copy()
    bad["candidate_id"] = "RBR15:planted"
    bad["decision_utc"] = pd.Timestamp(decision, tz="UTC")
    bad["horizon_end_utc"] = pd.Timestamp(horizon_end, tz="UTC")
    bad["label_exit_utc"] = pd.Timestamp(horizon_end, tz="UTC")
    with pytest.raises(DP.DpWindowBreach, match=window):
        DP.assert_learn(bad)
    planted = {**rows, "RBR15": pd.concat([rows["RBR15"], bad], ignore_index=True)}
    with pytest.raises(DP.DpWindowBreach):
        DP.head_design(planted, ORDERS, pcs, fold=2014, dc=DC)
    assert issubclass(DP.DpWindowBreach, V4.HR.WindowBreach)
    DP.assert_learn(rows["RBR15"])                                 # the learn rows pass


def test_a_design_file_edited_to_reach_2018_is_refused_at_rebuild(rows, pcs, tmp_path):
    d = DP.head_design(rows, ORDERS, pcs, fold=2014, dc=DC)
    t = d.train.copy()
    t.loc[t.index[-1], "horizon_end_utc"] = pd.Timestamp("2019-02-01", tz="UTC")
    f = tmp_path / "design.parquet"
    t.to_parquet(f, index=False)
    spec = RM.BuildSpec(data_files={"design.parquet": str(f)},
                        settings=json.loads(json.dumps(DP._settings("2014", "e" * 64, "p" * 64, ["E1:7:x", "S1:8:y"], 3))),
                        seeds=[1], train_end=pd.Timestamp("2013-12-31", tz="UTC"),
                        scaler_fit_end=pd.Timestamp("2013-12-31", tz="UTC"))
    with pytest.raises(DP.DpWindowBreach, match="confirm"):
        DP.build(spec)
    t.loc[t.index[-1], "horizon_end_utc"] = HG.HOLDOUT_START + pd.Timedelta(days=3)
    t.to_parquet(f, index=False)
    with pytest.raises(DP.DpWindowBreach, match="holdout"):
        DP.build(spec)


# ---------------------------------------------------------------------------------------------- the frozen card
def test_each_head_has_five_columns_with_the_intercept_and_the_card_constants():
    assert len(DP.COLS_E1) + 1 == len(DP.COLS_S1) + 1 == 5                # the frozen orders, card §3
    assert DP.FROZEN["head_columns"] == DP.COLUMNS_RULE and "per fold" in DP.COLUMNS_RULE   # erratum F1c
    assert DP.MAX_COLUMNS == 5
    assert DP.COLS_E1 == ("pc1", "side_pc1", "pc2", "side_pc2") and DP.COLS_S1 == ("pc1", "pc2", "pc3", "pc4")
    assert (DP.LAMBDA_ROWS, DP.RILEY_PER_PARAM, DP.RHO, DP.SIGMA_REF_Q, DP.S1_EPS) == (540.0, 430, 0.268, 0.25, 0.01)
    assert DP.F_MIN == sizing.SIZE_SCALE_MIN == 0.25
    assert DP.OOF_YEARS == V4.CARD.oof_years
    assert int(DP.riley_columns(2387)) == 5                         # card §3: fold 2010-13 n_eff 2,387 -> 5


def test_the_ridge_is_fit_offsets_algebra_with_an_offset():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(800, 4))
    y = X @ np.array([0.3, -0.2, 0.0, 0.1]) + rng.normal(size=800)
    w = rng.uniform(0.2, 1.0, 800)
    ref = O.fit_offset(pd.DataFrame(X, columns=list("abcd")), y, w, lam0=540.0, design_effect=1.7)
    c, s, b, a = DP.fit_ridge(X, O.clip_r(y), w, design_effect=1.7)
    np.testing.assert_allclose(b, ref.coef, atol=1e-12)
    assert a == pytest.approx(ref.intercept, abs=1e-12)
    off = rng.normal(size=800)
    c2, s2, b2, a2 = DP.fit_ridge(X, y + off, w, offset=off, design_effect=1.7)
    np.testing.assert_allclose(b2, b, atol=1e-10)


def test_s1_learns_dispersion_and_f_is_clamped_between_f_min_and_one(rows):
    rng = np.random.default_rng(5)
    r = {a: x.copy() for a, x in rows.items()}
    p = _pcs(r, drop=0, seed=9)
    for a in r:
        pc1 = p[a].reindex(r[a]["candidate_id"].astype(str))["pc1"].to_numpy()
        r[a]["label_mid_r"] = rng.normal(0, 1, len(pc1)) * np.exp(0.5 * pc1)
    d = DP.head_design(r, ORDERS, p, fold=2017, dc=DC)
    art = DP.fit_heads(d.train, fold="2017", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                       k_rows=K_ROWS)
    assert art.s1.coef[0] > 0.3                                    # σ̂ rises with PC1
    f = art.size_scale(d.test)
    assert ((f >= DP.F_MIN) & (f <= 1.0)).all() and (f == 1.0).any() and (f < 1.0).any()
    hi = d.test["pc1"] > 1.5
    assert f[hi.to_numpy()].mean() < f[(d.test["pc1"] < -1.5).to_numpy()].mean()
    nan = d.test.iloc[:3].copy()
    nan["pc1"] = np.nan
    assert (art.size_scale(nan) == 1.0).all()                      # a non-finite f is the S1 fallback, f = 1


def test_oof_scores_carry_no_label_and_rows_without_full_views_are_counted(rows, pcs):
    d = DP.head_design(rows, ORDERS, pcs, fold=2014, dc=DC)
    assert d.fold == "2014" and set(d.no_views) == set(ARMS)
    # each arm's first 5 candidates (early January 2010, training rows) have no views
    assert d.no_views == {a: {"train": 5, "test": 0, "pre_2010_04": 5} for a in ARMS}
    art = DP.fit_heads(d.train, fold="2014", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                       k_rows=K_ROWS)
    out = DP.score(art, d.test)
    assert {"gross", "net", "label_mid_r", "label_sim_r"}.isdisjoint(out.columns)
    assert len(out) == len(d.test) and (out["year"] == 2014).all()
    np.testing.assert_array_equal(out["keep_dp"], (out["g_dp"] - out["cost_x"]) > 0)


def test_pcs_come_only_from_views_of_64_valid_bars():
    m = _minutes("2011-01-03", 130)
    prep = {tf: V.prepare(V.segment_bars(m, tf)) for tf in ("15m", "1h", "1d")}
    vis = pd.Series(V.segment_bars(m, "15m")["visible_at"])
    dec = pd.Series(pd.to_datetime([vis.iloc[200], vis.iloc[-10]], utc=True))
    X, full = DP.views(prep, "15m", dec)
    assert full.tolist() == [False, True]                          # day ~3 has no 64-day 1d view; day ~130 has
    art = V.random_artifact(seed=RM.CARD_SEEDS[V.SPEC_ID][0])
    rng = np.random.default_rng(2)
    Z = NpEncoder.from_artifact(art).embed_views(rng.normal(0, 1, (40, *X.shape[1:])).astype(np.float32))
    enc = NpEncoder.from_artifact(art, V.fit_pca(Z, encoder_sha256=art.sha256))
    f = DP.pcs_frame(enc, X, full, ["a", "b"])
    assert list(f.index) == ["b"] and list(f.columns) == list(DP.PCS) and np.isfinite(f.to_numpy()).all()
    np.testing.assert_array_equal(f.to_numpy()[0], enc.pcs(X[1:2])[0, :4])


# ---------------------------------------------------------------------------------------------- quant review on H1
def test_capacity_refused_below_riley_on_fold_2014(tmp_path):
    small = {"Z5P": synth("Z5P", end="2011-06-30", per_day=1, seed=4)}          # ~1.5 years of one arm
    d = DP.head_design(small, {"Z5P": TWO}, _pcs(small), fold=2014, dc=DC)
    _, ne, _ = DP.weights(d.train)
    assert DP.riley_columns(ne) < 1                                   # c_f < 1: the fold is refused
    with pytest.raises(DP.CapacityRefused, match="2014"):
        DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                        data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf")
    assert not (tmp_path / "data").exists() and not (tmp_path / "mf").exists()
    with pytest.raises(DP.CapacityRefused):
        DP.fit_heads(d.train, fold="2014", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                     k_rows=K_ROWS)
    with pytest.raises(DP.CapacityRefused):
        DP.columns_for(600.0)                                         # Riley 0.75
    with pytest.raises(DP.CapacityRefused):
        DP.columns_for(400.0)                                         # below 430: negative


def test_inner_block_seed_0_is_contiguous_and_every_seed_keeps_the_purge(rows, pcs, tmp_path):
    arm = "Z5P"
    train, _ = DP.fold_rows(rows[arm], arm, 2016)
    b0 = DP.inner_blocks(train, seed=0)
    days = train["session_day"].astype(str).to_numpy()
    uniq = np.unique(days)
    want = {d: i for i, part in enumerate(np.array_split(uniq, 5)) for d in part}
    np.testing.assert_array_equal(b0, [want[x] for x in days])        # seed 0: the 5 contiguous blocks
    emb = pd.Timedelta(days=CFG.embargo_days[arm])
    dec = pd.DatetimeIndex(train["decision_utc"])
    end = pd.DatetimeIndex(train["horizon_end_utc"])
    for s in range(5):
        b = DP.inner_blocks(train, seed=s)
        assert sorted(set(b)) == [0, 1, 2, 3, 4]
        if s:
            assert not np.array_equal(b, b0)
            for run in np.array_split(uniq, 20):                       # 20 contiguous runs, each whole in one block
                assert len(set(b[np.isin(days, run)])) == 1
        for k in range(5):
            m = DP.inner_train_mask(train, b, k, CFG.embargo_days[arm])
            assert not (m & (b == k)).any()
            # no fit row's [decision, horizon end] comes within the embargo of any row of the block
            for i in (int(j) for j in np.flatnonzero(b == k)):
                assert not np.any(m & (end >= dec[i] - emb) & (dec < end[i] + emb))
    d1 = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC, seed=1)
    d0 = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC)
    assert d1.seed == 1 and d0.seed == 0 and not np.allclose(d1.train["g_v4"], d0.train["g_v4"])
    np.testing.assert_array_equal(d1.test["g_v4"], d0.test["g_v4"])   # test rows: the full-training fit either way
    with pytest.raises(ValueError, match="seed"):                     # robustness refits are never recorded
        DP.record_heads(d1, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                        data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf")
    a = DP.fit_heads(d0.train, fold="2016", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                     k_rows=K_ROWS)
    b_ = DP.fit_heads(d0.train, fold="2016", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                      k_rows=K_ROWS, lam0=DP.LAMBDA_ROWS * 1.1)       # the ±10 % λ sensitivity hook
    assert b_.lambda_rows == pytest.approx(594.0) and b_.e1.coef != a.e1.coef


def test_k_rows_named_by_ts_hash_family_not_withdrawn():
    rows_ = [BOOKED["E1"], BOOKED["S1"]]
    with pytest.raises(DP.KNotBooked):                               # a trial number alone names nothing
        DP.require_k_booked("7,8", rows_)
    got = DP.require_k_booked(REFS, rows_)
    assert DP.k_refs(got) == [f"E1:{BOOKED['E1']['ts']}:hash-E1-7", f"S1:{BOOKED['S1']['ts']}:hash-S1-8"]
    with pytest.raises(DP.KNotBooked, match="S1"):                   # another family's row
        DP.require_k_booked(REFS, [BOOKED["E1"], _row(head="S1", trial=8, family="self_retrain_v4_filter")])
    with pytest.raises(DP.KNotBooked, match="S1"):                   # no budget quarter
        DP.require_k_booked(REFS, [BOOKED["E1"], _row(head="S1", trial=8, quarter=None)])
    withdrawal = {"trial": None, "ts": "2026-12-03T11:00:00+00:00", "status": "withdrawn", "config": {},
                  "config_hash": "w", "withdraws": {"ts": BOOKED["S1"]["ts"],
                                                    "config_hash": BOOKED["S1"]["config_hash"], "trial": 8}}
    with pytest.raises(DP.KNotBooked, match="withdrawn"):
        DP.require_k_booked(REFS, [*rows_, withdrawal])
    with pytest.raises(DP.KNotBooked, match="E1"):
        DP.k_refs({"E1": {**BOOKED["E1"], "family": "other"}, "S1": BOOKED["S1"]})


def test_registry_record_carries_sha_rows_and_max_ts(tmp_path):
    reg = tmp_path / "registry.jsonl"
    reg.write_text(json.dumps(BOOKED["E1"]) + "\n\n" + json.dumps(BOOKED["S1"]) + "\n")
    rec, rows_ = DP.read_registry(reg)
    assert rec == {"path": str(reg), "sha256": RM.file_sha256(reg), "rows": 2, "max_ts": BOOKED["S1"]["ts"]}
    assert rows_ == [BOOKED["E1"], BOOKED["S1"]]
    with pytest.raises(DP.KNotBooked, match="not found"):
        DP.read_registry(tmp_path / "missing.jsonl")


def test_keep_v4_equals_sr_v4_walk_forward_oof_keep(rows, pcs):
    for arm in ARMS:
        ref = V4.walk_forward(rows[arm], arm, TWO, CFG, DC).oof.set_index("candidate_id")
        for y in DP.OOF_YEARS:
            d = DP.head_design(rows, ORDERS, pcs, fold=y, dc=DC)
            art = DP.fit_heads(d.train, fold=str(y), encoder_sha256="e" * 64, pca_sha256="p" * 64,
                               design_sha256="d" * 64, k_rows=K_ROWS)
            out = DP.score(art, d.test)
            out = out[out["arm"] == arm].set_index("candidate_id")
            assert len(out) > 100
            r = ref.loc[out.index]
            np.testing.assert_allclose(out["g_v4"], r["g_hat"], rtol=0, atol=1e-12)
            np.testing.assert_allclose(out["cost_x"], r["cost_x"], rtol=0, atol=1e-12)
            np.testing.assert_array_equal(out["keep_v4"].to_numpy(), r["keep"].to_numpy())


def test_test_rows_without_views_are_v4_fallback_counted_and_label_free(rows):
    p = {}
    n_mar = {}
    for a, r in rows.items():
        dec = pd.DatetimeIndex(r["decision_utc"])
        march = np.asarray(dec.month == 3)                           # no full views in any March
        ids = r["candidate_id"].astype(str).to_numpy()
        p[a] = _pcs({a: r}, drop=0)[a].drop(index=ids[march])
        n_mar[a] = int((march & np.asarray(dec.year == 2015)).sum())
        assert n_mar[a] > 0
    d = DP.head_design(rows, ORDERS, p, fold=2015, dc=DC)
    for a in ARMS:
        assert d.no_views[a]["test"] == n_mar[a]
        dec = pd.DatetimeIndex(rows[a]["decision_utc"])
        assert d.no_views[a]["pre_2010_04"] == int(((dec.year == 2010) & (dec.month == 3)).sum()) > 0
    fb = d.fallback
    assert len(fb) == sum(n_mar.values()) and (fb["year"] == 2015).all()
    assert {"gross", "label_mid_r", "label_sim_r", "net"}.isdisjoint(fb.columns)
    np.testing.assert_array_equal(fb["keep_v4"], (fb["g_v4"] - fb["cost_x"]) > 0)


def test_capacity_is_label_free_and_gives_c_f_per_fold(rows):
    free = {a: DP.label_free(r) for a, r in rows.items()}
    assert all(not [c for c in f.columns if c.startswith("label") or c == "gross"] for f in free.values())
    full = {a: np.ones(len(r), dtype=bool) for a, r in rows.items()}
    full["RBR15"][:30] = False                                       # the first 30 (2010) candidates: no views
    rep = DP.capacity(free, full)
    assert set(rep["folds"]) == {"2014", "2015", "2016", "2017", "v0"}
    f14 = rep["folds"]["2014"]
    assert f14["n_train"] == sum(len(DP.fold_rows(r, a, 2014)[0]) for a, r in rows.items()) - 30
    assert f14["riley_floor"] == int(DP.riley_columns(f14["n_eff"]))
    assert "branch" not in rep
    for v in rep["folds"].values():
        assert v["c_f"] == min(5, v["riley_floor"])
    oof = rep["oof_test"]
    assert oof["n_test"] > 0 and oof["n_eff"] > 0
    z = 2.486                                                         # z_0.95 + z_0.80, card §6 power
    assert oof["mde_e1"] == pytest.approx(z * 1.2 * np.sqrt(0.2) / np.sqrt(oof["n_eff"]), rel=1e-3)
    assert oof["mde_s1"] == pytest.approx(z * 0.42 / np.sqrt(oof["n_eff"]), rel=1e-3)
    with pytest.raises(ValueError, match="label"):
        DP.capacity(dict(rows), full)                                 # a frame still holding labels is refused


def test_capacity_subcommand_reads_no_label_column(rows, tmp_path):
    f = tmp_path / "rows.parquet"
    pd.concat([r.rename(columns={"arm_id": "arm"}) for r in rows.values()], ignore_index=True).to_parquet(f)
    got = subprocess.run([sys.executable, str(ROOT / "scripts" / "research" / "dp_v1_train.py"), "capacity",
                          "--rows", str(f), "--no-views", "--arms", ",".join(ARMS)],
                         capture_output=True, text=True, cwd=ROOT, check=True)
    rep = json.loads(got.stdout)
    assert not [c for c in rep["columns_read"] if c.startswith("label") or c == "gross"]
    assert "oof_test" in rep and set(rep["folds"]) == {"2014", "2015", "2016", "2017", "v0"}
    free = {a: DP.label_free(r) for a, r in rows.items()}
    want = DP.capacity(free, {a: np.ones(len(r), dtype=bool) for a, r in rows.items()})
    assert rep["folds"]["2014"]["n_eff"] == pytest.approx(want["folds"]["2014"]["n_eff"], rel=1e-12)


# ---------------------------------------------------------------------------------------------- erratum F1c per fold
def test_columns_follow_riley_per_fold_including_v0(rows, pcs, tmp_path):
    assert DP.columns_for(759.5) == 1 and DP.columns_for(1037.8) == 2 and DP.columns_for(1388.4) == 3
    assert DP.columns_for(1712.8) == 3 and DP.columns_for(2181.5) == 5 and DP.columns_for(1e6) == 5
    assert DP.columns_for(1e6, cap=7) == 7                            # C' learning versions: capped at 7
    seen = set()
    for fold in (2014, 2016, None):
        d = DP.head_design(rows, ORDERS, pcs, fold=fold, dc=DC)
        _, ne, _ = DP.weights(d.train)
        c = DP.columns_for(ne)
        seen.add(c)
        art = DP.fit_heads(d.train, fold=DP.fold_name(fold), encoder_sha256="e" * 64, pca_sha256="p" * 64,
                           design_sha256="d" * 64, k_rows=K_ROWS)
        assert art.head_columns == c
        assert art.e1.columns == DP.COLS_E1[:c - 1] and art.s1.columns == DP.COLS_S1[:c - 1]
        assert len(art.e1.coef) == len(art.s1.coef) == c - 1
    assert len(seen) > 1                                              # the synthetic folds differ in capacity
    repo = git_repo(tmp_path / "repo")
    d0 = DP.head_design(rows, ORDERS, pcs, fold=None, dc=DC)        # v0 is counted too, never skipped
    art0, m0 = DP.record_heads(d0, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                               data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf", repo=repo)
    assert m0.settings["head_columns"] == art0.head_columns == DP.columns_for(DP.weights(d0.train)[1])
    assert m0.results["c_f"] == art0.head_columns
    assert RM.rebuild(m0, repo=repo, data_root=tmp_path / "data") == m0.artifact_sha256


def test_one_column_heads_e1_is_offset_plus_intercept_and_s1_gives_f_1(rows, pcs):
    rng = np.random.default_rng(3)
    X0 = np.zeros((50, 0))
    y = rng.normal(size=50)
    c, s_, b, a = DP.fit_ridge(X0, y, np.ones(50))
    assert c.shape == s_.shape == b.shape == (0,) and a == pytest.approx(y.mean())
    head = DP.LinearHead(head="E1", columns=(), center=(), scale=(), coef=(), intercept=0.7)
    np.testing.assert_array_equal(head.predict(rng.normal(size=(9, 4))), np.full(9, 0.7))
    d = DP.head_design(rows, ORDERS, pcs, fold=2015, dc=DC)
    art = DP.fit_heads(d.train, fold="2015", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                       k_rows=K_ROWS, columns=1)                      # forced: the c_f = 1 case of fold 2014
    assert art.head_columns == 1 and art.e1.columns == () and art.s1.columns == ()
    np.testing.assert_allclose(art.gross(d.test), d.test["g_v4"].to_numpy() + art.e1.intercept, rtol=0, atol=0)
    assert (art.size_scale(d.test) == 1.0).all()                      # S1 constant, so f = 1 exactly
    with pytest.raises(DP.CapacityRefused):                           # more columns than the design allows
        DP.fit_heads(d.train, fold="2015", encoder_sha256="e" * 64, pca_sha256="p" * 64, design_sha256="d" * 64,
                     k_rows=K_ROWS, columns=DP.columns_for(DP.weights(d.train)[1]) + 1)


def test_build_refuses_a_column_count_its_design_does_not_allow(rows, pcs, tmp_path):
    repo = git_repo(tmp_path / "repo")
    d = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC)
    art, m = DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                             data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf", repo=repo)
    files = {k: str(tmp_path / "data" / k) for k in m.data_files}
    for c in {1, 2, 3, 4, 5} - {art.head_columns}:
        spec = RM.BuildSpec(data_files=files, settings={**m.settings, "head_columns": c}, seeds=m.seeds,
                            train_end=m.train_end, scaler_fit_end=m.scaler_fit_end)
        with pytest.raises(DP.CapacityRefused, match="head_columns"):
            DP.build(spec)
    t = pd.read_parquet(next(iter(files.values())))                  # a design cut down after recording
    small = tmp_path / "small.parquet"
    t.iloc[: len(t) // 3].to_parquet(small, index=False)
    spec = RM.BuildSpec(data_files={"small.parquet": str(small)}, settings=m.settings, seeds=m.seeds,
                        train_end=m.train_end, scaler_fit_end=m.scaler_fit_end)
    with pytest.raises(DP.CapacityRefused):
        DP.build(spec)


def test_manifest_records_v4_orders_and_report_sha(rows, pcs, tmp_path):
    repo = git_repo(tmp_path / "repo")
    d = DP.head_design(rows, ORDERS, pcs, fold=2016, dc=DC)
    art, m = DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG, v4=V4REC,
                             data_root=tmp_path / "data", data_version=DV, root=tmp_path / "mf", repo=repo)
    assert m.results["v4_orders"] == V4REC["orders"] and m.results["v4_report_sha256"] == "b" * 64
    assert "v4_orders" not in m.settings                              # audit only: the rebuild is unaffected
    assert RM.rebuild(m, repo=repo, data_root=tmp_path / "data") == m.artifact_sha256
    with pytest.raises(ValueError, match="RBR15"):                    # every fitted arm's order is recorded
        DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG,
                        v4={"orders": {"Z5P": list(TWO)}, "report_sha256": "b" * 64},
                        data_root=tmp_path / "d2", data_version=DV, root=tmp_path / "m2", repo=repo)
    with pytest.raises(ValueError, match="sha256"):
        DP.record_heads(d, encoder_sha256="e" * 64, pca_sha256="p" * 64, booked=BOOKED, registry=REG,
                        v4={**V4REC, "report_sha256": "not-a-sha"},
                        data_root=tmp_path / "d3", data_version=DV, root=tmp_path / "m3", repo=repo)
    assert not (tmp_path / "d2").exists() and not (tmp_path / "d3").exists()
