"""The torch-free numpy forward of `seq1-emb-v2` (ADR 0113 C2; card §4 C2, §5 code-parity oracle): parity with the
torch forward at atol 2e-6 on every position's code, the PCA on top, and a missing or sha-mismatched artifact that
switches DP off (None) without raising. The aarch64 run on the brain is the serving PR's PRC; this is the Mac half."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_np as N
from tests.research.test_seq1_emb_v2 import FAST, _corpus, needs_torch

ROOT = Path(__file__).resolve().parents[2]
ATOL = 2e-6


def test_seq1_np_imports_without_torch():
    code = ("import sys; sys.modules['torch'] = None\n"
            "import goldbot.research.seq1_np as N\n"
            "assert 'torch' not in [m for m in sys.modules if sys.modules[m] is not None]\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def _random_art(seed: int = 3) -> V.E.EmbedArtifact:
    return V.random_artifact(FAST, seed=seed)


@needs_torch
@pytest.mark.parametrize("fitted", [False, True])
def test_numpy_codes_match_torch_at_every_position(fitted):
    c = _corpus()
    art = V.fit(c, seed=5, spec=FAST) if fitted else _random_art()
    X = c.inputs(np.arange(len(c)))
    enc = N.NpEncoder.from_artifact(art)
    with V.S.TorchState(1) as torch:
        net = V.E._net_of(art)
        with torch.no_grad():
            want = net.codes(torch.from_numpy(X)).numpy()
    got = enc.codes(X)
    assert got.shape == want.shape
    assert float(np.abs(got - want).max()) <= ATOL
    np.testing.assert_allclose(enc.embed(X), V.E.embed(art, X), rtol=0, atol=ATOL)
    np.testing.assert_allclose(enc.embed(X[3]), enc.embed(X[3:4])[0], rtol=0, atol=0)   # one row = the batch row


@needs_torch
def test_numpy_views_and_pcs_match_the_research_path():
    c = _corpus()
    art = V.fit(c, seed=5, spec=FAST)
    Xv = c.inputs(np.arange(60)).reshape(20, 3, 12, 64)
    z_t = V.embed_views(art, Xv)
    pca = V.fit_pca(np.random.default_rng(1).normal(0, 1, (500, 24)), encoder_sha256=art.sha256)
    enc = N.NpEncoder.from_artifact(art, pca=pca)
    np.testing.assert_allclose(enc.embed_views(Xv), z_t, rtol=0, atol=ATOL)
    np.testing.assert_allclose(enc.pcs(Xv), V.pca_transform(pca, z_t), rtol=0, atol=1e-4)


def test_a_missing_or_bad_artifact_turns_dp_off_without_raising(tmp_path):
    art = _random_art()
    pca = V.fit_pca(np.random.default_rng(1).normal(0, 1, (300, 24)), encoder_sha256=art.sha256)
    a, p = tmp_path / "enc.json", tmp_path / "pca.json"
    a.write_text(art.model_dump_json())
    p.write_text(pca.model_dump_json())
    ok, why = N.load_or_off(a, p, encoder_sha256=art.sha256, pca_sha256=pca.sha256)
    assert ok is not None and why == "ok"
    assert N.load_or_off(tmp_path / "nope.json", p, encoder_sha256=art.sha256, pca_sha256=pca.sha256)[0] is None
    assert N.load_or_off(a, p, encoder_sha256="0" * 64, pca_sha256=pca.sha256)[0] is None
    bad = json.loads(a.read_text())
    bad["seed"] += 1
    a.write_text(json.dumps(bad))
    off, why = N.load_or_off(a, p, encoder_sha256=art.sha256, pca_sha256=pca.sha256)
    assert off is None and "sha" in why
    other = V.fit_pca(np.random.default_rng(2).normal(0, 1, (300, 24)), encoder_sha256="f" * 64)
    a.write_text(art.model_dump_json())
    p.write_text(other.model_dump_json())
    off, why = N.load_or_off(a, p, encoder_sha256=art.sha256, pca_sha256=other.sha256)
    assert off is None and "encoder" in why                         # a PCA fit on another encoder's codes


FIXTURE = ROOT / "tests" / "research" / "fixtures" / "seq1_np"
FIXTURE_SHA = "f9302d889c46b4cbe7e38f21529d3d372811ff639185ba482c657934391b1784"


def test_numpy_codes_match_the_committed_torch_fixture():
    """CI-safe parity (no torch; code review follow-up on #556): the production-spec artifact, fixed windows and
    torch's codes written once by scripts/research/make_seq1_np_fixture.py; NpEncoder must match at atol 2e-6."""
    from goldbot.research import seq1_embed as E
    art = E.load((FIXTURE / "artifact.json").read_text())
    assert art.sha256 == FIXTURE_SHA and art.spec == V.SPEC
    X, want = np.load(FIXTURE / "inputs.npy"), np.load(FIXTURE / "codes.npy")
    got = N.NpEncoder.from_artifact(art).codes(X)
    assert got.shape == want.shape == (14, 64, 8)
    assert float(np.abs(got - want).max()) <= V.PARITY_ATOL
