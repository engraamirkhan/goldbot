"""dp-v1 trunk + PCA serving (`goldbot/engine/dp_serve.py`; card docs/research/prereg-2026-11-29-deep-policy.md rev 2
§2.1, §7, ADR 0113 C2; rl-v1 card §3): live views bit for bit the research `view_inputs`, a 1h or 1d bar entering only
at its `available_utc`, the sha-pinned loader failing closed to DP off, and the `pcs(arm_id, s)` contract rl-v1
consumes. Synthetic minutes only (never real market data in the repo)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from goldbot.engine import dp_serve as D
from goldbot.engine.exploration import Pending
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_np as N
from tests.research.test_seq1_emb_v2 import _minutes

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "research" / "fixtures" / "seq1_np" / "artifact.json"
TFS = ("1m", "15m", "1h", "4h", "1d")


@pytest.fixture(scope="module")
def bars() -> dict[str, pd.DataFrame]:
    m = _minutes("2011-01-03", 130)
    return {tf: V.segment_bars(m, tf) for tf in TFS}


def _engine_shape(b: pd.DataFrame) -> pd.DataFrame:
    """A bar frame as the engine's store holds it: its write time `available_utc` beside `visible_at`."""
    return b.assign(available_utc=b["visible_at"])


def _decisions(b: pd.DataFrame, n: int, rng: np.random.Generator) -> pd.Series:
    """`n` decisions after the 1d view's warm-up: half at a bar close, half between closes."""
    vis = pd.DatetimeIndex(b["visible_at"])
    pick = vis[rng.choice(np.flatnonzero(vis > vis[0] + pd.Timedelta(days=95)), n, replace=True)]
    off = np.where(np.arange(n) % 2 == 0, 0, rng.integers(1, 3600, n))
    return pd.Series(pick + pd.to_timedelta(off, unit="s"))


# ---------------------------------------------------------------------------------------------- artifacts
def _art() -> V.E.EmbedArtifact:
    return V.E.load(FIXTURE.read_text())


def _pca(encoder_sha256: str, seed: int = 1) -> N.PcaArtifact:
    return V.fit_pca(np.random.default_rng(seed).normal(0, 1, (500, V.N_Z)), encoder_sha256=encoder_sha256)


def _pin(tmp_path: Path, *, pca: N.PcaArtifact | None = None, encoder_sha256: str | None = "file",
         pca_sha256: str | None = "file", spec_id: str = "seq1-emb-v2") -> Path:
    """encoder.json + pca.json under tmp_path/models/dp_v1/v0 and a manifest pinning them ("file": their own sha)."""
    art = _art()
    p = pca if pca is not None else _pca(art.sha256)
    d = tmp_path / "models" / "dp_v1" / "v0"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE, d / "encoder.json")
    (d / "pca.json").write_text(p.model_dump_json())
    man = {"spec_id": spec_id, "encoder_path": "dp_v1/v0/encoder.json", "pca_path": "dp_v1/v0/pca.json",
           "encoder_sha256": art.sha256 if encoder_sha256 == "file" else encoder_sha256,
           "pca_sha256": p.sha256 if pca_sha256 == "file" else pca_sha256}
    f = tmp_path / "dp_v1_served.yaml"
    f.write_text(yaml.safe_dump(man))
    return f


def _serve(tmp_path: Path, manifest: Path, bb: Mapping[str, pd.DataFrame | None],
           native: str | None = "15m") -> D.DpServe:
    return D.load(tmp_path / "models", manifest, bars=lambda arm_id, tf: bb.get(tf),
                  native_of=lambda arm_id: native)


def _pending(t: pd.Timestamp) -> Pending:
    return Pending(arm_id="RBR15DP", side=1, bar_ts=t, stop_usd=5.0, target_usd=10.0, hold_bars=8)


# ---------------------------------------------------------------------------------------------- live views
def test_live_views_equal_research_view_inputs_on_2000_decisions(bars):
    rng = np.random.default_rng(20261201)
    prep = {tf: V.prepare(b) for tf, b in bars.items()}
    live = {tf: _engine_shape(b) for tf, b in bars.items()}
    n = 0
    for native in ("1m", "15m", "1h", "4h"):
        dec = _decisions(bars[native], 500, rng)
        want, ok_w = V.view_inputs(prep, native, dec)
        got, ok_g = D.live_views(live, native, dec)
        np.testing.assert_array_equal(got, want)            # bit for bit, all three views
        np.testing.assert_array_equal(ok_g, ok_w)
        assert ok_g.all()
        n += len(dec)
        one, ok1 = D.live_views(live, native, dec.iloc[7])  # one timestamp = that row of the batch
        np.testing.assert_array_equal(one[0], want[7])
        assert ok1.tolist() == [bool(ok_w[7])]
    assert n == 2000


def test_pcs_equal_the_research_encoder_on_the_research_views(bars, tmp_path):
    s = _serve(tmp_path, _pin(tmp_path), {tf: _engine_shape(b) for tf, b in bars.items()})
    assert s.on, s.reason
    t = _decisions(bars["15m"], 1, np.random.default_rng(3)).iloc[0]
    X, ok = V.view_inputs({tf: V.prepare(b) for tf, b in bars.items()}, "15m", [t])
    want = N.NpEncoder.from_artifact(_art(), _pca(_art().sha256)).pcs(X)[0]
    got = s.pcs("RBR15DP", _pending(t))
    assert got is not None and got.shape == (V.N_Z,) and got.dtype == np.float64
    np.testing.assert_array_equal(got, want)


@pytest.mark.parametrize("tf,late", [("1h", pd.Timedelta(minutes=45)), ("1d", pd.Timedelta(hours=6))])
def test_a_1h_or_1d_bar_enters_only_at_available_utc(bars, tf, late):
    k = ("15m", "1h", "1d").index(tf)
    on_time = {t: _engine_shape(b) for t, b in bars.items()}
    j = len(bars[tf]) - 3
    vis_j = pd.Timestamp(bars[tf]["visible_at"].iloc[j])
    written = on_time[tf].copy()
    written.loc[j, "available_utc"] = vis_j + late                      # a bar the store wrote late
    late_bb = {**on_time, tf: written}
    before = {**on_time, tf: on_time[tf].iloc[:j].reset_index(drop=True)}
    early = vis_j + late / 2                                             # closed, not yet available
    X_late, _ = D.live_views(late_bb, "15m", [early])
    X_before, _ = D.live_views(before, "15m", [early])
    X_on, _ = D.live_views(on_time, "15m", [early])
    np.testing.assert_array_equal(X_late[0, k], X_before[0, k])         # the view ends at the bar before
    assert not np.array_equal(X_late[0, k], X_on[0, k])
    X_at, _ = D.live_views(late_bb, "15m", [vis_j + late])              # it enters at its available_utc
    X_on_at, _ = D.live_views(on_time, "15m", [vis_j + late])
    np.testing.assert_array_equal(X_at[0, k], X_on_at[0, k])
    # a later bar never enters before an earlier one: bar j written late holds bar j + 1 back with it
    vis_j1 = pd.Timestamp(bars[tf]["visible_at"].iloc[j + 1])
    held = written.copy()
    held.loc[j, "available_utc"] = vis_j1 + late
    X_held, _ = D.live_views({**on_time, tf: held}, "15m", [vis_j1 + late / 2])
    X_before2, _ = D.live_views(before, "15m", [vis_j1 + late / 2])
    np.testing.assert_array_equal(X_held[0, k], X_before2[0, k])


# ---------------------------------------------------------------------------------------------- loader, DP off
def test_missing_or_sha_mismatched_artifact_is_dp_off_engine_continues(bars, tmp_path, caplog):
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(5)).iloc[0]
    cases: dict[str, tuple[Path, str]] = {}
    cases["unpinned"] = (_pin(tmp_path / "a", encoder_sha256=None, pca_sha256=None), "not pinned")
    cases["enc_sha"] = (_pin(tmp_path / "b", encoder_sha256="0" * 64), "not the manifest's")
    cases["pca_sha"] = (_pin(tmp_path / "c", pca_sha256="f" * 64), "not the manifest's")
    m = _pin(tmp_path / "d")
    (tmp_path / "d" / "models" / "dp_v1" / "v0" / "pca.json").unlink()
    cases["pca_missing"] = (m, "missing artifact")
    m = _pin(tmp_path / "e")
    (tmp_path / "e" / "models" / "dp_v1" / "v0" / "encoder.json").write_text("{not json")
    cases["enc_corrupt"] = (m, "bad artifact")
    cases["manifest_missing"] = (tmp_path / "nowhere.yaml", "manifest")
    bad = tmp_path / "bad.yaml"
    bad.write_text("spec_id: [unclosed")
    cases["manifest_bad"] = (bad, "manifest")
    cases["other_spec"] = (_pin(tmp_path / "f", spec_id="seq1-emb-v1"), "manifest")
    for name, (man, why) in cases.items():
        root = man.parent if name not in ("manifest_missing", "manifest_bad") else tmp_path / "a"
        s = _serve(root, man, bb)                                       # never raises: the engine continues
        assert not s.on and why in s.reason, (name, s.reason)
        assert s.pcs("RBR15DP", _pending(t)) is None, name
    assert any("DP off" in r.getMessage() for r in caplog.records)


def test_pca_of_another_encoder_is_refused(bars, tmp_path):
    other = V.random_artifact(V.SPEC, seed=9)
    assert other.sha256 != _art().sha256
    s = _serve(tmp_path, _pin(tmp_path, pca=_pca(other.sha256)), {tf: _engine_shape(b) for tf, b in bars.items()})
    assert not s.on and "another encoder" in s.reason
    t = _decisions(bars["15m"], 1, np.random.default_rng(7)).iloc[0]
    assert s.pcs("RBR15DP", _pending(t)) is None


def test_pcs_none_when_a_view_window_is_short(bars, tmp_path):
    man = _pin(tmp_path)
    full = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(9)).iloc[0]
    assert _serve(tmp_path, man, full).pcs("RBR15DP", _pending(t)) is not None
    d = full["1d"]
    upto = d[pd.DatetimeIndex(d["visible_at"]) <= t]
    # 40 daily bars: past the ATR warm-up (the research view is "ok", zero-padded) but short of 64 + its prior close
    short = {**full, "1d": upto.iloc[-40:].reset_index(drop=True)}
    X, ok = D.live_views(short, "15m", [t])
    assert ok[0] and not X[0, 2, 4].all()
    assert _serve(tmp_path, man, short).pcs("RBR15DP", _pending(t)) is None
    tiny = {**full, "1d": upto.iloc[-10:].reset_index(drop=True)}                       # inside the ATR warm-up
    assert not D.live_views(tiny, "15m", [t])[1][0]
    assert _serve(tmp_path, man, tiny).pcs("RBR15DP", _pending(t)) is None
    assert _serve(tmp_path, man, {**full, "1h": None}).pcs("RBR15DP", _pending(t)) is None   # no 1h bars
    assert _serve(tmp_path, man, full, native=None).pcs("RBR15DP", _pending(t)) is None      # an unknown arm
    assert _serve(tmp_path, man, full, native="1w").pcs("RBR15DP", _pending(t)) is None      # 1w is corpus-only


def test_restart_reloads_the_same_pinned_artifact(bars, tmp_path):
    man = _pin(tmp_path)
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(11)).iloc[0]
    a, b = _serve(tmp_path, man, bb), _serve(tmp_path, man, bb)
    assert a.on and b.on
    assert (a.encoder_sha256, a.pca_sha256) == (b.encoder_sha256, b.pca_sha256)
    pin = yaml.safe_load(man.read_text())
    assert (a.encoder_sha256, a.pca_sha256) == (pin["encoder_sha256"], pin["pca_sha256"])
    pa, pb = a.pcs("RBR15DP", _pending(t)), b.pcs("RBR15DP", _pending(t))
    assert pa is not None and pb is not None
    np.testing.assert_array_equal(pa, pb)
    # a different artifact swapped in on disk while the manifest is unchanged: the restart is DP off, never served
    other = V.random_artifact(V.SPEC, seed=4)
    (tmp_path / "models" / "dp_v1" / "v0" / "encoder.json").write_text(other.model_dump_json())
    c = _serve(tmp_path, man, bb)
    assert not c.on and "not the manifest's" in c.reason


def test_a_manifest_a_newer_release_wrote_with_an_extra_field_still_loads(bars, tmp_path):
    man = _pin(tmp_path)
    pin = yaml.safe_load(man.read_text())
    man.write_text(yaml.safe_dump({**pin, "e1_sha256": "a" * 64}))      # say the heads' pin, added later
    s = _serve(tmp_path, man, {tf: _engine_shape(b) for tf, b in bars.items()})
    assert s.on, s.reason
    man.write_text(yaml.safe_dump({k: v for k, v in pin.items() if k != "pca_path"}))   # a missing path: DP off
    assert not _serve(tmp_path, man, {}).on


def test_the_committed_manifest_is_unpinned_and_dp_is_off(tmp_path):
    pin = yaml.safe_load(D.MANIFEST_PATH.read_text())
    assert D.ServedManifest.model_validate(pin).spec_id == "seq1-emb-v2"
    s = D.load(tmp_path, bars=lambda arm_id, tf: None, native_of=lambda arm_id: "15m")
    if pin["encoder_sha256"] is None or pin["pca_sha256"] is None:
        assert not s.on and "not pinned" in s.reason


def test_dp_serve_loads_and_serves_without_torch(tmp_path):
    man = _pin(tmp_path)
    # a finder that refuses torch (the brain has none); not sys.modules['torch'] = None, which scipy's own
    # array-api probe trips over
    code = ("import sys\n"
            "class NoTorch:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'torch' or name.startswith('torch.'):\n"
            "            raise ImportError('no torch on the brain')\n"
            "sys.meta_path.insert(0, NoTorch())\n"
            "from pathlib import Path\n"
            "from goldbot.engine import dp_serve as D\n"
            f"s = D.load(Path({str(tmp_path / 'models')!r}), Path({str(man)!r}), bars=lambda a, t: None,\n"
            "           native_of=lambda a: '15m')\n"
            "assert s.on, s.reason\n"
            "assert not [m for m in sys.modules if m == 'torch' or m.startswith('torch.')]\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
