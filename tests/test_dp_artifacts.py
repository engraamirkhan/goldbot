"""dp-v1 serving R2: the recorded seq1-emb-v2 encoder/PCA installed on the brain (goldbot/ops/dp_artifacts.py), the
health check that says why DP is off (goldbot/ops/checks/dp_serving.py) and the aarch64 PRC (scripts/ops/dp_prc.py).

Network-free: the brain is a temporary directory and the transport is injected (tests/conftest.py blocks sockets),
so `install` runs the brain's `receive` and `promote` in-process exactly as `goldbot dp_artifacts ...` runs them over
ssh."""
from __future__ import annotations

import importlib.util
import json
import platform
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from goldbot.ops import dp_artifacts as D
from goldbot.ops.checks import dp_serving as H
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_embed as E

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "research" / "fixtures" / "seq1_np"


def _load_prc():
    spec = importlib.util.spec_from_file_location("dp_prc", ROOT / "scripts" / "ops" / "dp_prc.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dp_prc"] = mod
    spec.loader.exec_module(mod)
    return mod


def _fit_dir(tmp: Path, art: E.EmbedArtifact, name: str = "fold-v0", *, pca_on: str | None = None) -> Path:
    """A recorded fold as train_seq1_emb_v2.py --record writes it (encoder per seed, pca, summary, manifest)."""
    d = tmp / name
    d.mkdir(parents=True)
    other = V.random_artifact(V.SPEC, seed=99)
    (d / f"encoder-seed{art.seed}.json").write_text(art.model_dump_json())
    (d / f"encoder-seed{art.seed + 1}.json").write_text(other.model_dump_json())
    pca = V.fit_pca(np.random.default_rng(1).normal(0, 1, (300, 24)), encoder_sha256=pca_on or art.sha256)
    (d / "pca.json").write_text(pca.model_dump_json())
    (d / "summary.json").write_text(json.dumps({"fold": name, "parity_numpy_vs_torch_max_abs": 1e-7}))
    (d / "manifest.json").write_text(json.dumps({"seeds": [art.seed, art.seed + 1], "labels_read": 0,
                                                 "artifact_sha256": [art.sha256, other.sha256],
                                                 "pca_sha256": pca.sha256}, indent=1))
    return d


def _fixture_art() -> E.EmbedArtifact:
    return E.load((FIXTURE / "artifact.json").read_text())


class Brain:
    """A brain checkout in a directory; `copy` and `run` are the ssh transport's stand-ins."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.copies: list[tuple[str, str]] = []
        self.runs: list[list[str]] = []

    def copy(self, local: Path, sha: str, name: str) -> None:
        self.copies.append((sha, name))
        D.receive(self.root, sha, name, local.read_bytes())

    def run(self, argv: list[str]) -> str:
        self.runs.append(argv)
        assert argv[0] == "promote"
        return json.dumps(D.promote(self.root, argv[1]))


def _install(tmp: Path, fit: Path, sha: str, brain: Brain) -> dict:
    return D.install(fit, sha, copy=brain.copy, run=brain.run, work_dir=tmp / "work")


def _prc(models: Path, sha: str, **over) -> None:
    doc = {"encoder_sha256": sha, "ok": True, "machine": platform.machine(), "numpy": np.__version__,
           "fixture_parity": {"ok": True, "max_abs": 1e-7}, "installed_parity": {"ok": True, "max_abs": 0.0},
           "latency_ms": {"p50": 0.5, "p95": 0.9}} | over
    (models / D.SPEC_DIR / sha / D.PRC).write_text(json.dumps(doc))


# ------------------------------------------------------------------------------------------------- install
def test_install_refuses_a_sha_not_in_the_manifest(tmp_path):
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    with pytest.raises(D.Refused, match="not in the fit manifest"):
        _install(tmp_path, fit, "ab" * 32, brain)
    with pytest.raises(D.Refused, match="not a sha256"):
        _install(tmp_path, fit, "../../etc", brain)
    second = json.loads((fit / "manifest.json").read_text())["artifact_sha256"][1]
    with pytest.raises(D.Refused, match="PCA was fit on"):          # in the manifest, but no PCA of its own
        _install(tmp_path, fit, second, brain)
    assert brain.copies == [] and brain.runs == []                   # refused before anything left the Mac
    assert not (tmp_path / "brain").exists()


def test_install_refuses_a_bundle_whose_bytes_changed_in_transit(tmp_path):
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")

    def flip(local: Path, sha: str, name: str) -> None:
        data = bytearray(local.read_bytes())
        if name == "pca.json":
            data[-3] ^= 1
        D.receive(brain.root, sha, name, bytes(data))

    with pytest.raises(D.Refused, match="pca.json"):
        D.install(fit, art.sha256, copy=flip, run=brain.run, work_dir=tmp_path / "work")
    assert not (brain.root / "models" / D.SPEC_DIR / art.sha256).exists()     # nothing promoted


def test_receive_refuses_names_outside_the_bundle_and_bad_shas(tmp_path):
    with pytest.raises(D.Refused):
        D.receive(tmp_path, "a" * 64, "../x.json", b"{}")
    with pytest.raises(D.Refused):
        D.receive(tmp_path, "A" * 64, "pca.json", b"{}")
    with pytest.raises(D.Refused, match="larger"):
        D.receive(tmp_path, "a" * 64, "pca.json", b"x" * (D.MAX_FILE_BYTES + 1))


def test_install_is_idempotent_and_never_overwrites(tmp_path):
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    first = _install(tmp_path, fit, art.sha256, brain)
    dest = brain.root / "models" / D.SPEC_DIR / art.sha256
    assert set(first["placed"].values()) == {"new"}
    assert {p.name for p in dest.iterdir()} == {*D.FILES, D.BUNDLE}
    assert (brain.root / "models" / "manifests" / f"dp-v1-{art.sha256}.json").read_bytes() == \
        (fit / "manifest.json").read_bytes()
    assert (dest / "encoder.json").read_bytes() == (fit / f"encoder-seed{art.seed}.json").read_bytes()

    again = _install(tmp_path, fit, art.sha256, brain)                # a re-run: nothing written, nothing refused
    assert set(again["placed"].values()) == {"same"}

    pca = dest / "pca.json"
    before = pca.read_bytes()
    assert pca.stat().st_mode & 0o222 == 0                            # placed read-only
    pca.chmod(0o644)
    pca.write_bytes(before + b" ")                                    # a different file at the same path
    keep = (dest / "summary.json").read_bytes()
    with pytest.raises(D.Refused, match="different file"):
        _install(tmp_path, fit, art.sha256, brain)
    assert pca.read_bytes() == before + b" "                          # never overwritten
    assert (dest / "summary.json").read_bytes() == keep


def test_a_receive_racing_promote_cannot_place_unverified_bytes(tmp_path, monkeypatch):
    """F2 regression (security review of 7574eee0): a `receive` that lands after verification used to have its bytes
    placed and wedge every later install. Promote now verifies and places the same bytes, and clears the inbox."""
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    orig = D.verify

    def racing_verify(src, sha):
        doc = orig(src, sha)
        D.receive(brain.root, sha, "encoder.json", b'{"tampered": true}')   # lands after verification
        return doc

    monkeypatch.setattr(D, "verify", racing_verify)
    _install(tmp_path, fit, art.sha256, brain)
    monkeypatch.setattr(D, "verify", orig)
    placed = brain.root / "models" / D.SPEC_DIR / art.sha256 / "encoder.json"
    assert placed.read_bytes() == (fit / f"encoder-seed{art.seed}.json").read_bytes()
    again = _install(tmp_path, fit, art.sha256, brain)                # never wedged
    assert set(again["placed"].values()) == {"same"}
    assert not (brain.root / D.INBOX / art.sha256).exists()          # the inbox is cleared after a promote
    _prc(brain.root / "models", art.sha256)
    D.pin(brain.root / "models", art.sha256)


def test_a_receive_racing_the_inbox_read_is_refused_and_places_nothing(tmp_path, monkeypatch):
    """A tampered file read into staging fails verification: nothing is placed, no staging is left behind."""
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    orig = D._read_once

    def racing_read(path):
        if path.name == "encoder.json":         # pca.json is replaced before promote reads it
            D.receive(brain.root, path.parent.name, "pca.json", b'{"tampered": true}')
        return orig(path)

    monkeypatch.setattr(D, "_read_once", racing_read)
    with pytest.raises(D.Refused, match="pca.json"):
        _install(tmp_path, fit, art.sha256, brain)
    spec = brain.root / "models" / D.SPEC_DIR
    assert list(spec.iterdir()) == []                                 # no install, no .staging-*
    assert not (brain.root / "models" / "manifests" / f"dp-v1-{art.sha256}.json").exists()


def test_promote_refuses_a_symlinked_inbox_file(tmp_path):
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    D.install(fit, art.sha256, copy=brain.copy, run=lambda argv: "{}", work_dir=tmp_path / "work")   # inbox only
    inbox = brain.root / D.INBOX / art.sha256
    (inbox / "summary.json").unlink()
    (inbox / "summary.json").symlink_to(fit / "summary.json")
    with pytest.raises(D.Refused, match="symlink"):
        D.promote(brain.root, art.sha256)
    assert not (brain.root / "models" / D.SPEC_DIR / art.sha256).exists()


def test_a_write_failure_mid_promote_leaves_no_new_target(tmp_path, monkeypatch):
    """F3: all or nothing on a partial write failure (the rename into place fails after the manifest was written)."""
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")

    def boom(a, b):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(D.os, "rename", boom)
    with pytest.raises(OSError, match="No space"):
        _install(tmp_path, fit, art.sha256, brain)
    models = brain.root / "models"
    assert list((models / D.SPEC_DIR).iterdir()) == []                # no install dir, no staging
    assert not (models / "manifests" / f"dp-v1-{art.sha256}.json").exists()
    assert (brain.root / D.INBOX / art.sha256 / D.BUNDLE).exists()   # the inbox stays for a retry
    monkeypatch.undo()
    assert set(D.promote(brain.root, art.sha256)["placed"].values()) == {"new"}


def test_ssh_refuses_arguments_outside_the_safe_alphabet(monkeypatch):
    """F4: every word sent over ssh is [A-Za-z0-9._-]+ and none starts with '-'; nothing is run otherwise."""
    ran: list[list[str]] = []
    monkeypatch.setattr(D.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    for bad in (["promote", "a b"], ["promote", "$(id)"], ["promote", "-oProxyCommand=x"], ["promote", ""],
                ["receive", "a" * 64, "x;rm"]):
        with pytest.raises(ValueError):
            D._ssh(bad, host="goldbot-brain", ssh_config=Path("/nonexistent"))
    with pytest.raises(ValueError):
        D._ssh(["status"], host="bad host", ssh_config=Path("/nonexistent"))
    assert ran == []


def test_json_refuses_oversized_and_deeply_nested_files(tmp_path):
    """F7: a size check before parsing, and a nesting bomb is a refusal, not a crash."""
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 200_000 + "]" * 200_000)
    with pytest.raises(D.Refused):
        D._json(deep)
    big = tmp_path / "big.json"
    with open(big, "wb") as fh:
        fh.truncate(D.MAX_FILE_BYTES + 1)
    with pytest.raises(D.Refused, match="larger"):
        D._json(big)


def test_promote_checks_every_target_before_writing_any(tmp_path):
    art = _fixture_art()
    fit = _fit_dir(tmp_path, art)
    brain = Brain(tmp_path / "brain")
    man = brain.root / "models" / "manifests" / f"dp-v1-{art.sha256}.json"
    man.parent.mkdir(parents=True)
    man.write_text("{}")                                              # the last target conflicts
    with pytest.raises(D.Refused, match="different file"):
        _install(tmp_path, fit, art.sha256, brain)
    assert not (brain.root / "models" / D.SPEC_DIR / art.sha256).exists()


# ------------------------------------------------------------------------------------------------- pin and rollback
def test_pin_needs_the_installed_sha_and_its_parity_on_this_host(tmp_path):
    art = _fixture_art()
    brain = Brain(tmp_path / "brain")
    models = brain.root / "models"
    with pytest.raises(D.Refused, match="not installed"):
        D.pin(models, art.sha256)
    _install(tmp_path, _fit_dir(tmp_path, art), art.sha256, brain)
    with pytest.raises(D.Refused, match="parity unmeasured"):
        D.pin(models, art.sha256)
    _prc(models, art.sha256, machine="sparc")
    with pytest.raises(D.Refused, match="sparc"):
        D.pin(models, art.sha256)
    _prc(models, art.sha256)
    pinned = D.pin(models, art.sha256)
    assert pinned["encoder_sha256"] == art.sha256 and pinned["history"] == []
    assert D.current_pin(models) == pinned
    assert D.pin(models, art.sha256) == pinned                       # re-pinning the same sha: no history entry
    assert pinned["prc_sha256"] == D.file_sha256(models / D.SPEC_DIR / art.sha256 / D.PRC)


def test_rollback_repins_the_previous_sha_then_turns_dp_off(tmp_path):
    a, b = _fixture_art(), V.random_artifact(V.SPEC, seed=7)
    brain = Brain(tmp_path / "brain")
    models = brain.root / "models"
    for art, name in ((a, "fold-a"), (b, "fold-b")):
        _install(tmp_path, _fit_dir(tmp_path, art, name), art.sha256, brain)
        _prc(models, art.sha256)
    D.pin(models, a.sha256)
    D.pin(models, b.sha256)
    cur = D.current_pin(models)
    assert cur is not None and cur["history"][-1]["encoder_sha256"] == a.sha256
    back = D.rollback(models)
    assert back is not None and back["encoder_sha256"] == a.sha256 and back["history"] == []
    assert D.rollback(models) is None and D.current_pin(models) is None       # nothing before: DP off
    assert D.rollback(models) is None                                          # idempotent at the bottom
    assert (models / D.SPEC_DIR / b.sha256 / "encoder.json").exists()          # rollback never deletes artifacts


def test_rollback_verifies_the_previous_sha_and_its_parity(tmp_path):
    """F6: rollback re-verifies the files and the PRC of the sha it goes back to; refused, the pin is unchanged."""
    a, b = _fixture_art(), V.random_artifact(V.SPEC, seed=7)
    brain = Brain(tmp_path / "brain")
    models = brain.root / "models"
    for art, name in ((a, "fold-a"), (b, "fold-b")):
        _install(tmp_path, _fit_dir(tmp_path, art, name), art.sha256, brain)
        _prc(models, art.sha256)
    D.pin(models, a.sha256)
    D.pin(models, b.sha256)
    before = D.current_pin(models)
    s = models / D.SPEC_DIR / a.sha256 / "summary.json"
    s.chmod(0o644)
    s.write_text("{}")
    with pytest.raises(D.Refused, match="summary.json"):
        D.rollback(models)
    assert D.current_pin(models) == before
    s.unlink()
    shutil.copyfile(tmp_path / "fold-a" / "summary.json", s)
    _prc(models, a.sha256, machine="sparc")
    with pytest.raises(D.Refused, match="unpin"):
        D.rollback(models)
    assert D.current_pin(models) == before
    _prc(models, a.sha256)
    back = D.rollback(models)
    assert back is not None and back["encoder_sha256"] == a.sha256
    assert back["prc_sha256"] == D.file_sha256(models / D.SPEC_DIR / a.sha256 / D.PRC)


# ------------------------------------------------------------------------------------------------- health
def _ctx(tmp: Path) -> Any:
    return SimpleNamespace(settings=SimpleNamespace(research=SimpleNamespace(models_dir=str(tmp / "brain" / "models"))),
                           state_dir=tmp / "brain" / "state")


def _h(ctx: Any) -> H.Check:
    c = H.check_dp_serving(ctx)
    assert c is not None
    return c


def _hj(models: Path, approved: set[tuple[str, str]]) -> H.Check:
    """The check with the loader R1's dp_serve.load runs (dp_artifacts.load_pinned over the approved list)."""
    c = H.judge(models, load=lambda m: D.load_pinned(m, approved))
    assert c is not None
    return c


def _pca_sha(models: Path, sha: str) -> str:
    return str(json.loads((models / D.SPEC_DIR / sha / D.BUNDLE).read_text())["pca_sha256"])


def test_health_shows_dp_off_with_its_reason(tmp_path):
    art = _fixture_art()
    brain = Brain(tmp_path / "brain")
    models = brain.root / "models"
    ok_pair: set[tuple[str, str]] = {(art.sha256, "0" * 64)}

    assert H.judge(models, load=lambda m: D.load_pinned(m, ok_pair)) is None  # nothing installed: absent
    (models / D.SPEC_DIR).mkdir(parents=True)
    c = _hj(models, ok_pair)
    assert c.status == "ok" and c.reason.startswith("DP off: no pin")         # off by design: V4 serves

    (models / D.SPEC_DIR / D.PIN).write_text(json.dumps({"encoder_sha256": art.sha256, "pca_sha256": "0" * 64,
                                                         "pinned_utc": "2026-12-01T00:00:00+00:00", "history": []}))
    c = _hj(models, ok_pair)
    assert c.status == "warn" and "DP off: pinned sha" in c.reason and "missing" in c.reason
    c = _hj(models, set())
    assert c.status == "warn" and "not in the approved list" in c.reason

    _install(tmp_path, _fit_dir(tmp_path, art), art.sha256, brain)
    approved = {(art.sha256, _pca_sha(models, art.sha256))}
    (models / D.SPEC_DIR / D.PIN).unlink()
    _prc(models, art.sha256)
    D.pin(models, art.sha256)
    c = _hj(models, approved)
    assert c.status == "ok" and c.reason.startswith("DP servable") and art.sha256[:12] in c.reason

    (models / D.SPEC_DIR / art.sha256 / D.PRC).unlink()
    c = _hj(models, approved)
    assert c.status == "warn" and "DP off: parity unmeasured" in c.reason

    _prc(models, art.sha256, numpy="0.0.1")
    c = _hj(models, approved)
    assert c.status == "warn" and "numpy 0.0.1" in c.reason                  # a numpy upgrade needs a new PRC

    _prc(models, art.sha256, ok=False, fixture_parity={"ok": False, "max_abs": 1e-3})
    c = _hj(models, approved)
    assert c.status == "warn" and "parity failed" in c.reason

    _prc(models, art.sha256, latency_ms={"p50": 0.6, "p95": 1.0})            # passing, but not the pinned record
    c = _hj(models, approved)
    assert c.status == "warn" and "changed since the pin" in c.reason
    D.pin(models, art.sha256)                                                # re-pin accepts the new record
    assert _hj(models, approved).status == "ok"
    assert D.current_pin(models)["history"] == []                            # type: ignore[index]

    enc = models / D.SPEC_DIR / art.sha256 / "encoder.json"
    enc.chmod(0o644)
    enc.write_text(enc.read_text().replace('"seed":20261129', '"seed":20261128'))   # edited on disk
    c = _hj(models, approved)
    assert c.status == "warn" and "DP off: bad artifact" in c.reason


def test_health_runs_the_engine_loader_by_default(tmp_path, monkeypatch):
    """F1: the registered check reports what goldbot.engine.dp_serve.load loads, nothing else."""
    from goldbot.engine import dp_serve
    calls: list[Path] = []

    def fake_load(models_dir, manifest=dp_serve.MANIFEST_PATH, *, bars, native_of):
        calls.append(Path(models_dir))
        return dp_serve.DpServe(None, "engine says no", bars=bars, native_of=native_of)

    monkeypatch.setattr(dp_serve, "load", fake_load)
    models = tmp_path / "brain" / "models"
    (models / D.SPEC_DIR).mkdir(parents=True)
    c = _h(_ctx(tmp_path))
    assert calls == [models] and c.status == "ok" and c.reason == "DP off: engine says no"
    (models / D.SPEC_DIR / D.PIN).write_text(json.dumps({"encoder_sha256": "a" * 64, "pca_sha256": "b" * 64}))
    c = _h(_ctx(tmp_path))
    assert c.status == "warn" and c.reason == "DP off: engine says no"      # a pin the engine would not serve


def test_health_with_the_committed_manifest_reports_the_engine_off(tmp_path):
    """The real loader against the committed config/models/dp_v1_served.yaml: never raises, says why."""
    models = tmp_path / "brain" / "models"
    (models / D.SPEC_DIR).mkdir(parents=True)
    c = _h(_ctx(tmp_path))
    assert c.reason.startswith("DP off: ") or c.reason.startswith("DP servable")


def test_health_says_settings_unreadable():
    ctx: Any = SimpleNamespace(settings=None, state_dir=Path("/nonexistent"))
    c = _h(ctx)
    assert c.status == "warn" and "settings" in c.reason


def test_dp_serving_is_registered_and_re_exported_from_health():
    from goldbot.ops import health
    from goldbot.ops.checks.registry import _REGISTRY
    assert health.check_dp_serving is H.check_dp_serving
    assert any(s.fn is H.check_dp_serving for s in _REGISTRY.values())


# ------------------------------------------------------------------------------------------------- PRC
def test_prc_measures_fixture_parity_latency_and_rss_and_records_it_for_the_installed_sha(tmp_path):
    prc = _load_prc()
    art = _fixture_art()
    brain = Brain(tmp_path / "brain")
    _install(tmp_path, _fit_dir(tmp_path, art), art.sha256, brain)
    models = brain.root / "models"
    out = tmp_path / "prc.json"
    rc = prc.main(["--fixture", str(FIXTURE), "--models", str(models), "--sha", art.sha256, "--out", str(out),
                   "--repeats", "20", "--no-restart"])
    rep = json.loads(out.read_text())
    assert rc == 0 and rep["ok"] is True, rep
    assert rep["fixture_parity"]["max_abs"] <= V.PARITY_ATOL
    assert rep["installed_parity"]["ok"] and rep["installed_parity"]["codes_max_abs"] <= V.PARITY_ATOL
    assert rep["latency_ms"]["p50"] > 0 and rep["latency_ms"]["p95"] >= rep["latency_ms"]["p50"]
    assert rep["rss_mb"]["peak"] > 0 and rep["load_s"] > 0 and rep["machine"] == platform.machine()
    assert json.loads((models / D.SPEC_DIR / art.sha256 / D.PRC).read_text()) == rep
    D.pin(models, art.sha256)                                        # the recorded PRC is what pin accepts
    assert _hj(models, {(art.sha256, _pca_sha(models, art.sha256))}).status == "ok"


def test_prc_fails_on_a_wrong_fixture(tmp_path):
    prc = _load_prc()
    bad = tmp_path / "fx"
    shutil.copytree(FIXTURE, bad)
    codes = np.load(bad / "codes.npy")
    np.save(bad / "codes.npy", codes + np.float32(1e-3))
    out = tmp_path / "prc.json"
    assert prc.main(["--fixture", str(bad), "--out", str(out), "--repeats", "5", "--no-restart"]) == 1
    rep = json.loads(out.read_text())
    assert rep["ok"] is False and rep["fixture_parity"]["ok"] is False


def test_restore_verification_checks_the_installed_dp_bundles(tmp_path):
    from goldbot.ops.backup import verify_models
    art = _fixture_art()
    brain = Brain(tmp_path / "brain")
    _install(tmp_path, _fit_dir(tmp_path, art), art.sha256, brain)
    models = brain.root / "models"
    assert verify_models(models) == []
    f = models / D.SPEC_DIR / art.sha256 / "summary.json"
    f.chmod(0o644)
    f.write_text("{}")
    (models / D.SPEC_DIR / art.sha256 / "reference.json").unlink()
    probs = verify_models(models)
    assert any("summary.json checksum mismatch" in p for p in probs)
    assert any("reference.json missing" in p for p in probs)


def test_the_brain_commands_run_as_a_module(tmp_path):
    """`goldbot dp_artifacts ...` is `python -m goldbot.ops.dp_artifacts` in /opt/goldbot: status reads, a refusal
    exits 2 with the reason and writes nothing."""
    import subprocess
    models = tmp_path / "models"
    (models / D.SPEC_DIR).mkdir(parents=True)
    run = [sys.executable, "-m", "goldbot.ops.dp_artifacts", "--root", str(tmp_path), "--models", str(models)]
    r = subprocess.run([*run, "status"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["reason"].startswith("DP off: ")
    r = subprocess.run([*run, "pin", "a" * 64], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2 and "refused: " in r.stderr and "not installed" in r.stderr
    assert not (models / D.SPEC_DIR / D.PIN).exists()
