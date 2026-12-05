"""dp-v1 trunk + PCA serving (`goldbot/engine/dp_serve.py`; card docs/research/prereg-2026-11-29-deep-policy.md rev 2
§2.1, §7, ADR 0113 C2; rl-v1 card §3): live views bit for bit the research `view_inputs`, a 1h or 1d bar entering only
at its `available_utc`, the loader serving only a pair that is approved in the yaml, pinned in models/dp-v1/pin.json
and PRC-passed on this host (security review F1), failing closed to DP off otherwise, and the `pcs(arm_id, s)`
contract rl-v1 consumes. Synthetic minutes only (never real market data in the repo)."""
from __future__ import annotations

import json
import platform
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
from goldbot.ops import dp_artifacts as A
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_np as N
from tests.research.test_seq1_emb_v2 import _minutes
from tests.test_dp_artifacts import Brain, _fit_dir, _install
from tests.test_dp_artifacts import _prc as _install_prc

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


def _prc(models: Path, sha: str, **over: object) -> None:
    doc = {"encoder_sha256": sha, "ok": True, "machine": platform.machine(), "numpy": np.__version__,
           "fixture_parity": {"ok": True, "max_abs": 1e-7}} | over
    (models / A.SPEC_DIR / sha / A.PRC).write_text(json.dumps(doc))


def _repin(models: Path) -> None:
    """Bind pin.json to the current prc.json (`prc_sha256`), as `dp_artifacts pin` does (security review F5)."""
    f = models / A.SPEC_DIR / A.PIN
    doc = json.loads(f.read_text())
    prc = models / A.SPEC_DIR / doc["encoder_sha256"] / A.PRC
    doc["prc_sha256"] = A.file_sha256(prc) if prc.exists() else None
    f.write_text(json.dumps(doc))


def _pin(tmp_path: Path, *, pca: N.PcaArtifact | None = None, approve: bool = True, pinned: bool = True,
         prc: bool = True, spec_id: str = "seq1-emb-v2") -> Path:
    """The brain layout for the fixture encoder: models/dp-v1/<sha>/{encoder,pca,prc}.json, models/dp-v1/pin.json,
    and the manifest approving the pair. Returns the manifest (models dir: tmp_path/models)."""
    art = _art()
    p = pca if pca is not None else _pca(art.sha256)
    models = tmp_path / "models"
    d = models / A.SPEC_DIR / art.sha256
    d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE, d / "encoder.json")
    (d / "pca.json").write_text(p.model_dump_json())
    if prc:
        _prc(models, art.sha256)
    if pinned:
        (models / A.SPEC_DIR / A.PIN).write_text(json.dumps({"encoder_sha256": art.sha256, "pca_sha256": p.sha256,
                                                             "pinned_utc": "2026-12-01T00:00:00+00:00",
                                                             "history": []}))
        _repin(models)
    pair = {"encoder_sha256": art.sha256, "pca_sha256": p.sha256}
    f = tmp_path / "dp_v1_served.yaml"
    f.write_text(yaml.safe_dump({"spec_id": spec_id, "approved": [pair] if approve else []}))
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
def test_an_approved_pinned_sha_with_a_passing_prc_serves(bars, tmp_path):
    man = _pin(tmp_path)
    s = _serve(tmp_path, man, {tf: _engine_shape(b) for tf, b in bars.items()})
    assert s.on and s.reason == "ok"
    assert (s.encoder_sha256, s.pca_sha256) == (_art().sha256, _pca(_art().sha256).sha256)
    t = _decisions(bars["15m"], 1, np.random.default_rng(2)).iloc[0]
    assert s.pcs("RBR15DP", _pending(t)) is not None


def test_an_approved_sha_without_a_passing_prc_stays_dp_off(bars, tmp_path):
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(4)).iloc[0]
    sha = _art().sha256
    man = _pin(tmp_path, prc=False)
    models = tmp_path / "models"
    cases: dict[str, tuple[dict[str, object], str]] = {"missing": ({}, "parity unmeasured"), "failed": ({"ok": False}, "parity failed"),
             "other machine": ({"machine": "sparc64"}, "re-run the PRC"),
             "other numpy": ({"numpy": "0.0.1"}, "re-run the PRC"),
             "other encoder": ({"encoder_sha256": "e" * 64}, "parity record is for encoder")}
    for name, (over, why) in cases.items():
        if name != "missing":
            _prc(models, sha, **over)
        s = _serve(tmp_path, man, bb)
        assert not s.on and why in s.reason, (name, s.reason)
        assert s.pcs("RBR15DP", _pending(t)) is None, name
    _prc(models, sha)
    _repin(models)                                                      # the PRC passes and the pin accepts it
    assert _serve(tmp_path, man, bb).on                                 # the same files with a passing PRC serve


def test_a_prc_json_changed_after_the_pin_is_dp_off(bars, tmp_path):
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    man = _pin(tmp_path)
    models = tmp_path / "models"
    assert _serve(tmp_path, man, bb).on
    # a passing, this-host PRC written after the pin (another run, or an edit): not the record the pin accepted
    _prc(models, _art().sha256, fixture_parity={"ok": True, "max_abs": 2e-7})
    s = _serve(tmp_path, man, bb)
    assert not s.on and "changed since the pin" in s.reason
    t = _decisions(bars["15m"], 1, np.random.default_rng(10)).iloc[0]
    assert s.pcs("RBR15DP", _pending(t)) is None
    _repin(models)                                                      # pinning again accepts the new record
    assert _serve(tmp_path, man, bb).on


def test_a_pin_not_in_the_approved_list_is_dp_off(bars, tmp_path):
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(6)).iloc[0]
    man = _pin(tmp_path)
    doc = yaml.safe_load(man.read_text())
    other = {"encoder_sha256": "a" * 64, "pca_sha256": doc["approved"][0]["pca_sha256"]}
    man.write_text(yaml.safe_dump({**doc, "approved": [other]}))        # another pair approved, not the pinned one
    s = _serve(tmp_path, man, bb)
    assert not s.on and "not in the approved list" in s.reason
    assert s.pcs("RBR15DP", _pending(t)) is None
    swapped = {"encoder_sha256": doc["approved"][0]["encoder_sha256"], "pca_sha256": "b" * 64}
    man.write_text(yaml.safe_dump({**doc, "approved": [swapped]}))      # the encoder approved with another PCA
    assert "not in the approved list" in _serve(tmp_path, man, bb).reason
    man.write_text(yaml.safe_dump({**doc, "approved": []}))             # the committed state: nothing approved
    assert "no approved sha" in _serve(tmp_path, man, bb).reason


def test_rollback_to_the_previous_pin_is_picked_up_on_reload(bars, tmp_path):
    a, b = _art(), V.random_artifact(V.SPEC, seed=7)
    brain = Brain(tmp_path / "brain")
    models = brain.root / "models"
    pairs = []
    for art, name in ((a, "fold-a"), (b, "fold-b")):
        res = _install(tmp_path, _fit_dir(tmp_path, art, name), art.sha256, brain)
        _install_prc(models, art.sha256)
        pairs.append({"encoder_sha256": art.sha256, "pca_sha256": res["pca_sha256"]})
    man = tmp_path / "dp_v1_served.yaml"
    man.write_text(yaml.safe_dump({"spec_id": "seq1-emb-v2", "approved": pairs}))
    bb = {tf: _engine_shape(x) for tf, x in bars.items()}

    def reload() -> D.DpServe:
        return D.load(models, man, bars=lambda arm_id, tf: bb.get(tf), native_of=lambda arm_id: "15m")
    A.pin(models, a.sha256)
    A.pin(models, b.sha256)
    assert reload().encoder_sha256 == b.sha256
    A.rollback(models)
    back = reload()
    assert back.on and (back.encoder_sha256, back.pca_sha256) == (a.sha256, pairs[0]["pca_sha256"])
    t = _decisions(bars["15m"], 1, np.random.default_rng(8)).iloc[0]
    assert back.pcs("RBR15DP", _pending(t)) is not None
    A.rollback(models)                                                  # nothing before it: unpinned, DP off
    off = reload()
    assert not off.on and "no pin" in off.reason


def test_missing_or_sha_mismatched_artifact_is_dp_off_engine_continues(bars, tmp_path, caplog):
    bb = {tf: _engine_shape(b) for tf, b in bars.items()}
    t = _decisions(bars["15m"], 1, np.random.default_rng(5)).iloc[0]
    sha = _art().sha256
    cases: dict[str, tuple[Path, str]] = {}
    cases["nothing approved"] = (_pin(tmp_path / "a", approve=False), "no approved sha")
    cases["no pin"] = (_pin(tmp_path / "b", pinned=False), "no pin")
    m = _pin(tmp_path / "c")
    (tmp_path / "c" / "models" / A.SPEC_DIR / A.PIN).write_text("{not json")
    cases["pin unreadable"] = (m, "pin unreadable")
    m = _pin(tmp_path / "d")
    (tmp_path / "d" / "models" / A.SPEC_DIR / sha / "pca.json").unlink()
    cases["pca missing"] = (m, "missing in")
    m = _pin(tmp_path / "e")
    (tmp_path / "e" / "models" / A.SPEC_DIR / sha / "encoder.json").write_text("{not json")
    cases["encoder corrupt"] = (m, "bad artifact")
    m = _pin(tmp_path / "g")                                            # other bytes under the pinned sha's name
    (tmp_path / "g" / "models" / A.SPEC_DIR / sha / "encoder.json").write_text(
        V.random_artifact(V.SPEC, seed=4).model_dump_json())
    cases["encoder swapped"] = (m, "not the manifest's")
    cases["manifest missing"] = (tmp_path / "nowhere.yaml", "manifest")
    bad = tmp_path / "bad.yaml"
    bad.write_text("spec_id: [unclosed")
    cases["manifest bad"] = (bad, "manifest")
    cases["other spec"] = (_pin(tmp_path / "f", spec_id="seq1-emb-v1"), "manifest")
    for name, (man, why) in cases.items():
        root = man.parent if name not in ("manifest missing", "manifest bad") else tmp_path / "a"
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
    pin = json.loads((tmp_path / "models" / A.SPEC_DIR / A.PIN).read_text())
    assert (a.encoder_sha256, a.pca_sha256) == (pin["encoder_sha256"], pin["pca_sha256"])
    pa, pb = a.pcs("RBR15DP", _pending(t)), b.pcs("RBR15DP", _pending(t))
    assert pa is not None and pb is not None
    np.testing.assert_array_equal(pa, pb)
    # a different artifact swapped in on disk while pin and approval are unchanged: the restart is DP off
    other = V.random_artifact(V.SPEC, seed=4)
    (tmp_path / "models" / A.SPEC_DIR / _art().sha256 / "encoder.json").write_text(other.model_dump_json())
    c = _serve(tmp_path, man, bb)
    assert not c.on and "not the manifest's" in c.reason


def test_a_manifest_a_newer_release_wrote_with_an_extra_field_still_loads(bars, tmp_path):
    man = _pin(tmp_path)
    doc = yaml.safe_load(man.read_text())
    newer = {**doc, "e1_approved": [{"sha256": "a" * 64}],                 # say the heads' approvals, added later
             "approved": [{**doc["approved"][0], "note": "recorded fit 2026-12"}]}
    man.write_text(yaml.safe_dump(newer))
    s = _serve(tmp_path, man, {tf: _engine_shape(b) for tf, b in bars.items()})
    assert s.on, s.reason
    man.write_text(yaml.safe_dump({**doc, "approved": [{"encoder_sha256": "a" * 64}]}))   # a pair without its PCA
    assert "manifest" in _serve(tmp_path, man, {}).reason


def test_a_v3_manifest_serves_and_a_v2_manifest_stays_readable(tmp_path):
    """The seq1-emb-v3 amendment: the manifest may name v3 (the refit) or v2 (any v2 pair already approved stays
    readable); any other spec is DP off."""
    for spec in ("seq1-emb-v3", "seq1-emb-v2"):
        s = _serve(tmp_path / spec, _pin(tmp_path / spec, spec_id=spec), {})
        assert s.on, (spec, s.reason)
    assert not _serve(tmp_path / "x", _pin(tmp_path / "x", spec_id="seq1-emb-v4"), {}).on


def test_the_committed_manifest_approves_nothing_and_dp_is_off(tmp_path):
    m = D.load_manifest(D.MANIFEST_PATH)
    assert m.spec_id == "seq1-emb-v3" and D.SERVED_SPECS == frozenset({"seq1-emb-v2", "seq1-emb-v3"})
    s = D.load(tmp_path, bars=lambda arm_id, tf: None, native_of=lambda arm_id: "15m")
    if not m.approved:
        assert not s.on and "no approved sha" in s.reason
    for pair in m.approved:                                             # an approved sha is a real sha256
        assert A.check_sha(pair.encoder_sha256) and A.check_sha(pair.pca_sha256)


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
