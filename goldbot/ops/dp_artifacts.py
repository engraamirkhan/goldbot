"""Install the recorded dp-v1 encoder (`seq1-emb-v2`) and its PCA on the brain, pin one, roll back (dp-v1 serving R2;
ADR 0113 C2: the brain serves a torch-free numpy forward; ADR 0048: the artifacts are market-derived, never committed).

The recorded fits run on the Mac (scripts/research/train_seq1_emb_v2.py --record) and leave a fold directory:
encoder-seed<s>.json per seed, pca.json, summary.json and manifest.json (artifact_sha256 per seed, pca_sha256). The
servable encoder is the one the PCA was fit on (`pca.encoder_sha256`); its content sha256 names the bundle.

  Mac    install FIT_DIR --sha S     build the bundle (refuses a sha not in the fit manifest, or one without its own
                                     PCA), stream each file to the brain's state/inbox/dp-v1/S/ (`receive`), then
                                     `promote` there; prints what was placed
  brain  receive S NAME   (stdin)    one bundle file into the inbox (a fixed name list, a size cap)
  brain  promote S                   read each inbox file once (O_NOFOLLOW, size-capped) into a private staging
                                     directory models/dp-v1/.staging-<rand>/, verify that copy (every sha256 against
                                     bundle.json and the fit manifest, the pair loaded by seq1_np.load_or_off), then
                                     rename the staging directory to models/dp-v1/S/ in one step and write the fit
                                     manifest to models/manifests/dp-v1-S.json; re-hash what was placed; remove the
                                     inbox. All or nothing: a refusal or a write failure leaves no new target behind.
                                     An identical existing install is left as is; a different file at a target
                                     refuses the whole promote (never overwritten)
  brain  pin S                       make S the served pair (models/dp-v1/pin.json, with the sha256 of the prc.json it
                                     was pinned on); refused unless S is installed intact and its PRC
                                     (scripts/ops/dp_prc.py) passed on this host's machine and numpy
  brain  rollback                    re-pin the previous sha (verified, its PRC passing again); with none before it,
                                     remove the pin (DP off, V4 serves)
  brain  status                      the pin and DP's state as the health check `dp_serving` reads it

`load_pinned(models, approved)` is the one serving chain (pin -> approved list -> installed -> PRC passed and the same
prc.json as at pin time -> load_or_off), shared by goldbot/engine/dp_serve.py and the health check.

Trust domain: the inbox, models/ and pin.json are written by the `goldbot` service user and read by the engine as the
same user. These checks protect against transport corruption, a concurrent or repeated `receive`, a crash mid-promote
and operator mistakes; they do not protect against a hostile process already running as `goldbot`, which could rewrite
these files and the code itself. Root never runs any of this.

On the brain each command runs as the service user through the `goldbot` wrapper (brain_bootstrap.sh), so nothing
here runs as root and every path written is under /opt/goldbot. The Mac reaches the brain only through the host alias
in ~/.ssh/goldbot.conf (`BRAIN_HOST`); no host or address is in this repository. Installing never pins and never
restarts a service: the pin is a separate, owner-visible step (docs/RUNBOOK.md "dp-v1 artifacts").
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

SPEC_DIR = "dp-v1"
INBOX = Path("state") / "inbox" / SPEC_DIR          # relative to the brain checkout (/opt/goldbot)
MODELS = Path("models")                             # = research.models_dir's default, relative to the checkout
FILES = ("encoder.json", "pca.json", "fit_manifest.json", "summary.json", "reference.json")
BUNDLE = "bundle.json"
PIN = "pin.json"
PRC = "prc.json"
MAX_FILE_BYTES = 64 << 20                           # an encoder is ~0.3 MB; anything near this is not a bundle file
PIN_HISTORY = 20
SSH_CONFIG = Path.home() / ".ssh" / "goldbot.conf"  # the host alias and address live there, never in this repo
BRAIN_HOST = "goldbot-brain"
SSH_TIMEOUT_S = 300
_SHA = re.compile(r"^[0-9a-f]{64}$")
_ARG = re.compile(r"^[A-Za-z0-9._-]+$")              # every word sent to the brain's shell over ssh
FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "research" / "fixtures" / "seq1_np"
REF_VIEWS = 4                                       # reference PCs over the fixture's first 4 x 3 windows

Copy = Callable[[Path, str, str], None]             # (local file, sha, bundle name) -> on the brain's inbox
Run = Callable[[list[str]], str]                    # dp_artifacts argv on the brain -> its stdout


class Refused(RuntimeError):
    """An install, promote, pin or rollback that would serve the wrong bytes or overwrite a file: nothing written."""


def check_sha(sha: str) -> str:
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise Refused(f"{sha!r} is not a sha256 (64 lower-case hex)")
    return sha


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise Refused(f"{path.name} is larger than {MAX_FILE_BYTES >> 20} MiB")
        doc = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError) as exc:
        raise Refused(f"{path.name} unreadable: {exc}") from exc
    if not isinstance(doc, dict):
        raise Refused(f"{path.name} is not a JSON object")
    return doc


def _fit_checks(fit_manifest: Mapping[str, Any], encoder_sha: str, pca_sha: str, pca_on: str) -> None:
    """The fit manifest names the encoder among its seeds and this PCA, and the PCA was fit on this encoder."""
    shas = fit_manifest.get("artifact_sha256")
    if not isinstance(shas, list) or encoder_sha not in shas:
        raise Refused(f"encoder {encoder_sha[:12]} is not in the fit manifest's artifact_sha256")
    if fit_manifest.get("pca_sha256") != pca_sha:
        raise Refused(f"PCA {pca_sha[:12]} is not the fit manifest's pca_sha256")
    if pca_on != encoder_sha:
        raise Refused(f"the PCA was fit on encoder {pca_on[:12]}, not {encoder_sha[:12]}: only that one is servable")


# ---------------------------------------------------------------------------------------------- Mac: the bundle
def reference(enc: Any, fixture: Path = FIXTURE) -> dict[str, Any]:
    """The installed encoder's outputs on the committed fixture windows, computed where the bundle is built; the
    brain's PRC recomputes them (same float64 forward, other BLAS) and compares."""
    import numpy as np
    x = np.load(fixture / "inputs.npy")
    views = x[:REF_VIEWS * 3].reshape(REF_VIEWS, 3, *x.shape[1:])
    return {"inputs_sha256": file_sha256(fixture / "inputs.npy"), "views": REF_VIEWS,
            "codes_last": enc.embed(x).tolist(), "pcs": enc.pcs(views).tolist()}


def bundle(fit_dir: Path, sha: str, out: Path, *, fixture: Path = FIXTURE) -> dict[str, Any]:
    """Write the bundle for encoder `sha` from a recorded fold into `out` (canonical names + bundle.json) and return
    bundle.json. Deterministic: the same fold gives the same bytes, so a re-install is a no-op on the brain."""
    from goldbot.research import seq1_embed as E
    from goldbot.research import seq1_np as N
    check_sha(sha)
    fit_dir = Path(fit_dir)
    man = _json(fit_dir / "manifest.json")
    if sha not in (man.get("artifact_sha256") or []):
        raise Refused(f"encoder {sha[:12]} is not in the fit manifest's artifact_sha256 ({fit_dir / 'manifest.json'})")
    enc_file = None
    for f in sorted(fit_dir.glob("encoder-seed*.json")):
        try:
            if E.load(f.read_text()).sha256 == sha:
                enc_file = f
                break
        except (OSError, ValueError):
            continue
    if enc_file is None:
        raise Refused(f"no encoder-seed*.json in {fit_dir} holds encoder {sha[:12]}")
    art = E.load(enc_file.read_text())
    try:
        pca = N.load_pca((fit_dir / "pca.json").read_text())
    except (OSError, ValueError) as exc:
        raise Refused(f"pca.json unreadable or its sha does not match: {exc}") from exc
    _fit_checks(man, sha, pca.sha256, pca.encoder_sha256)
    enc = N.NpEncoder.from_artifact(art, pca)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(enc_file, out / "encoder.json")
    shutil.copyfile(fit_dir / "pca.json", out / "pca.json")
    shutil.copyfile(fit_dir / "manifest.json", out / "fit_manifest.json")
    shutil.copyfile(fit_dir / "summary.json", out / "summary.json")
    (out / "reference.json").write_text(json.dumps(reference(enc, fixture), sort_keys=True))
    doc = {"spec": SPEC_DIR, "encoder_sha256": sha, "pca_sha256": pca.sha256, "fold": fit_dir.name,
           "files": {n: file_sha256(out / n) for n in FILES}}
    (out / BUNDLE).write_text(json.dumps(doc, sort_keys=True, indent=1))
    return doc


def install(fit_dir: Path, sha: str, *, copy: Copy, run: Run, work_dir: Path | None = None,
            fixture: Path = FIXTURE) -> dict[str, Any]:
    """Bundle on the Mac, stream every file to the brain's inbox, promote there. Returns the brain's promote result.
    Refused before anything is sent when the sha is not servable from this fold."""
    with tempfile.TemporaryDirectory(dir=_mk(work_dir) if work_dir is not None else None) as tmp:
        out = Path(tmp) / sha
        bundle(fit_dir, sha, out, fixture=fixture)
        for name in (*FILES, BUNDLE):
            copy(out / name, sha, name)
        res = run(["promote", sha])
    try:
        doc = json.loads(res)
    except ValueError as exc:
        raise Refused(f"the brain's promote answered no JSON: {res[-300:]!r}") from exc
    if not isinstance(doc, dict):
        raise Refused(f"the brain's promote answered {doc!r}")
    return doc


def _mk(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------------------------------------- the ssh transport
def _ssh(argv: list[str], *, host: str, ssh_config: Path, stdin: bytes | None = None) -> str:
    """`goldbot dp_artifacts <argv>` on the brain as the service user. The arguments are a sha and a fixed bundle name
    (both validated before this), so the remote shell's re-parse sees no metacharacter; a host that looks like an
    ssh option is refused."""
    if not host or host.startswith("-"):
        raise ValueError(f"ssh host {host!r} looks like an option: refusing")
    for a in (host, *argv):
        if not _ARG.match(a) or a.startswith("-"):
            raise ValueError(f"ssh argument {a!r} is not [A-Za-z0-9._-]+ or starts with '-': refusing")
    cmd = ["ssh", "-F", str(ssh_config), "-o", "BatchMode=yes", "--", host, "goldbot", "dp_artifacts", *argv]
    try:
        r = subprocess.run(cmd, input=stdin, capture_output=True, check=False, timeout=SSH_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ssh {host} timed out after {SSH_TIMEOUT_S} s: dp_artifacts {argv[0]}") from exc
    if r.returncode != 0:
        raise RuntimeError(f"dp_artifacts {argv[0]} on {host} failed (exit {r.returncode}): "
                           f"{r.stderr.decode(errors='replace').strip()[-600:]}")
    return r.stdout.decode()


def ssh_transport(host: str = BRAIN_HOST, ssh_config: Path = SSH_CONFIG) -> tuple[Copy, Run]:
    def copy(local: Path, sha: str, name: str) -> None:
        _ssh(["receive", check_sha(sha), _name(name)], host=host, ssh_config=ssh_config, stdin=local.read_bytes())

    def run(argv: list[str]) -> str:
        return _ssh(argv, host=host, ssh_config=ssh_config)
    return copy, run


# ---------------------------------------------------------------------------------------------- brain: inbox, promote
def _name(name: str) -> str:
    if name not in (*FILES, BUNDLE):
        raise Refused(f"{name!r} is not a dp-v1 bundle file")
    return name


def _write_new(path: Path, data: bytes) -> None:
    """Write `path` only if it does not exist: temp file, fsync, hard link (fails on an existing name), unlink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(name, 0o444)
        os.link(name, path)
    finally:
        os.unlink(name)


def receive(root: Path, sha: str, name: str, data: bytes) -> Path:
    """One bundle file into `<root>/state/inbox/dp-v1/<sha>/<name>` (atomic replace: the inbox is staging, checked by
    promote before anything is served)."""
    check_sha(sha)
    _name(name)
    if len(data) > MAX_FILE_BYTES:
        raise Refused(f"{name} is larger than {MAX_FILE_BYTES >> 20} MiB: not a bundle file")
    path = Path(root) / INBOX / sha / name
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def _regular(path: Path) -> Path:
    if path.is_symlink() or not path.is_file():
        raise Refused(f"{path.name} is missing or not a regular file")
    return path


def _read_once(path: Path) -> bytes:
    """A regular file's bytes, opened once without following a symlink and capped at MAX_FILE_BYTES."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise Refused(f"{path.name} is missing, a symlink or unreadable: {exc.strerror}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{path.name} is not a regular file")
        chunks, n = [], 0
        while chunk := os.read(fd, 1 << 20):
            n += len(chunk)
            if n > MAX_FILE_BYTES:
                raise Refused(f"{path.name} is larger than {MAX_FILE_BYTES >> 20} MiB")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def verify(src: Path, sha: str) -> dict[str, Any]:
    """bundle.json in `src` names encoder `sha`; every file matches its sha256 there; the fit manifest names the pair;
    the serving loader loads it. Returns bundle.json. `src` must not change while this runs: promote verifies its
    private staging copy, pin and rollback the read-only installed files."""
    from goldbot.research import seq1_np as N
    doc = _json(_regular(src / BUNDLE))
    if doc.get("encoder_sha256") != sha or doc.get("spec") != SPEC_DIR:
        raise Refused(f"bundle.json names encoder {str(doc.get('encoder_sha256'))[:12]}, not {sha[:12]}")
    files = doc.get("files")
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise Refused(f"bundle.json lists {sorted(files) if isinstance(files, dict) else files}, not {list(FILES)}")
    for n in FILES:
        got = file_sha256(_regular(src / n))
        if got != files[n]:
            raise Refused(f"{n}: sha256 {got[:12]} is not the bundle's {str(files[n])[:12]}")
    pca_sha = str(doc.get("pca_sha256", ""))
    pca_on = str(_json(src / "pca.json").get("encoder_sha256", ""))
    _fit_checks(_json(src / "fit_manifest.json"), sha, pca_sha, pca_on)
    enc, why = N.load_or_off(src / "encoder.json", src / "pca.json", encoder_sha256=sha, pca_sha256=pca_sha)
    if enc is None:
        raise Refused(f"the serving loader refuses the pair: {why}")
    return doc


def _same_or_absent(target: Path, data: bytes) -> bool:
    """True when `target` already holds exactly `data`, False when absent; Refused when it holds other bytes."""
    if target.is_symlink():
        raise Refused(f"{target} is a symlink: refusing")
    if not target.exists():
        return False
    if file_sha256(target) != hashlib.sha256(data).hexdigest():
        raise Refused(f"{target} is a different file at the same path: never overwritten")
    return True


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink(missing_ok=True)


def promote(root: Path, sha: str, *, models: Path = MODELS) -> dict[str, Any]:
    """Inbox -> private staging copy -> verify -> models/dp-v1/<sha>/ (one rename) and models/manifests/dp-v1-<sha>.json
    (module docstring). The verified bytes are the placed bytes: each inbox file is read once, before verification, so
    a `receive` landing mid-promote cannot slip unverified bytes in. Idempotent; all or nothing: on any refusal or
    error the targets this call created are removed and the existing ones are untouched."""
    check_sha(sha)
    root = Path(root)
    src = root / INBOX / sha
    mdir = Path(models) if Path(models).is_absolute() else root / models
    spec = mdir / SPEC_DIR
    dest = spec / sha
    man = mdir / "manifests" / f"{SPEC_DIR}-{sha}.json"
    names = (*FILES, BUNDLE)
    spec.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=spec, prefix=".staging-"))
    created: list[Path] = []
    plan: dict[str, str] = {}
    try:
        blobs = {n: _read_once(src / n) for n in names}
        for n in names:
            _write_new(stage / n, blobs[n])
        doc = verify(stage, sha)
        if dest.is_symlink():
            raise Refused(f"{dest} is a symlink: refusing")
        if dest.exists():
            for n in names:
                if not _same_or_absent(dest / n, blobs[n]):
                    raise Refused(f"{dest} exists without {n}: an incomplete install is never completed in place "
                                  "(move it aside by hand, then promote again)")
                plan[str(dest / n)] = "same"
        if _same_or_absent(man, blobs["fit_manifest.json"]):
            plan[str(man)] = "same"
        else:
            _write_new(man, blobs["fit_manifest.json"])
            created.append(man)
            plan[str(man)] = "new"
        if not dest.exists():
            os.chmod(stage, 0o755)
            os.rename(stage, dest)                   # one step: the directory is complete or absent
            created.append(dest)
            plan.update({str(dest / n): "new" for n in names})
        for n in names:                              # what is in place is what was verified
            if file_sha256(dest / n) != hashlib.sha256(blobs[n]).hexdigest():
                raise Refused(f"{dest / n} changed after it was placed")
        if file_sha256(man) != hashlib.sha256(blobs["fit_manifest.json"]).hexdigest():
            raise Refused(f"{man} changed after it was placed")
    except BaseException:
        for c in reversed(created):                  # undo only what this promote created
            _remove(c)
        raise
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    if src.is_dir() and not src.is_symlink():
        shutil.rmtree(src)                           # promoted: a later receive starts a fresh inbox
    rel = {(str(Path(k).relative_to(root)) if Path(k).is_relative_to(root) else k): v for k, v in plan.items()}
    return {"encoder_sha256": sha, "pca_sha256": doc["pca_sha256"], "placed": rel}


# ---------------------------------------------------------------------------------------------- pin, rollback, PRC
def current_pin(models: Path) -> dict[str, Any] | None:
    """models/dp-v1/pin.json, or None when there is none (DP off). Raises Refused when it is unreadable."""
    p = Path(models) / SPEC_DIR / PIN
    if not p.exists():
        return None
    doc = _json(p)
    check_sha(str(doc.get("encoder_sha256", "")))
    return doc


def prc_status(models: Path, sha: str, *, machine: str | None = None,
               numpy_version: str | None = None) -> tuple[bool, str, dict[str, Any] | None]:
    """(passed, reason, the PRC) of models/dp-v1/<sha>/prc.json against this host: the same encoder, passed, measured
    on this machine and numpy (a numpy upgrade changes the BLAS and needs a new PRC)."""
    import numpy as np
    machine = machine or platform.machine()
    numpy_version = numpy_version or np.__version__
    p = Path(models) / SPEC_DIR / sha / PRC
    if not p.exists():
        return False, f"parity unmeasured on this host (run scripts/ops/dp_prc.py --sha {sha[:12]}...)", None
    try:
        doc = _json(p)
    except Refused as exc:
        return False, f"parity record unreadable: {exc}", None
    if doc.get("encoder_sha256") != sha:
        return False, f"parity record is for encoder {str(doc.get('encoder_sha256'))[:12]}", doc
    if doc.get("ok") is not True:
        fx, ins = doc.get("fixture_parity") or {}, doc.get("installed_parity") or {}
        return False, (f"parity failed (fixture max abs {fx.get('max_abs')}, installed "
                       f"{ins.get('codes_max_abs', ins.get('max_abs'))})"), doc
    if doc.get("machine") != machine:
        return False, f"parity measured on {doc.get('machine')}, this host is {machine}: re-run the PRC", doc
    if doc.get("numpy") != numpy_version:
        return False, f"parity measured on numpy {doc.get('numpy')}, now {numpy_version}: re-run the PRC", doc
    return True, "parity recorded", doc


def _write_pin(models: Path, doc: dict[str, Any] | None) -> None:
    from goldbot.base import write_atomic
    p = Path(models) / SPEC_DIR / PIN
    if doc is None:
        p.unlink(missing_ok=True)
    else:
        write_atomic(p, json.dumps(doc, sort_keys=True, indent=1))


def pin(models: Path, sha: str, *, now: str | None = None) -> dict[str, Any]:
    """Serve encoder `sha` (installed, bundle intact, PRC passed here). The previous pin goes on the history stack."""
    import pandas as pd
    check_sha(sha)
    d = Path(models) / SPEC_DIR / sha
    if not (d / BUNDLE).exists():
        raise Refused(f"encoder {sha[:12]} is not installed in {d}")
    doc = verify(d, sha)
    prc_sha = _passing_prc_sha(models, sha)
    cur = current_pin(models)
    if cur is not None and cur["encoder_sha256"] == sha:
        if cur.get("prc_sha256") == prc_sha:
            return cur
        hist = list(cur.get("history", []))          # the same sha on a new PRC: re-recorded, no history entry
    else:
        hist = list(cur.get("history", [])) if cur else []
        if cur is not None:
            hist.append({k: cur[k] for k in ("encoder_sha256", "pca_sha256", "pinned_utc") if k in cur})
    new = {"encoder_sha256": sha, "pca_sha256": doc["pca_sha256"], "prc_sha256": prc_sha,
           "pinned_utc": now or pd.Timestamp.now(tz="UTC").isoformat(), "history": hist[-PIN_HISTORY:]}
    _write_pin(models, new)
    return new


def rollback(models: Path, *, now: str | None = None) -> dict[str, Any] | None:
    """Re-pin the previous sha after verifying its installed files and that its PRC still passes here (refused
    otherwise: `unpin` turns DP off whatever the history); with none before it remove the pin, so DP is off and V4
    serves. Never deletes an artifact."""
    import pandas as pd
    cur = current_pin(models)
    if cur is None:
        return None
    hist = list(cur.get("history", []))
    if not hist:
        _write_pin(models, None)
        return None
    prev = hist.pop()
    sha = check_sha(str(prev.get("encoder_sha256", "")))
    d = Path(models) / SPEC_DIR / sha
    if not (d / BUNDLE).exists():
        raise Refused(f"previous encoder {sha[:12]} is no longer installed: rollback refused (use `unpin`)")
    doc = verify(d, sha)
    try:
        prc_sha = _passing_prc_sha(models, sha)
    except Refused as exc:
        raise Refused(f"rollback refused: {exc} (use `unpin` to turn DP off)") from exc
    new = {"encoder_sha256": sha, "pca_sha256": doc["pca_sha256"], "prc_sha256": prc_sha,
           "pinned_utc": now or pd.Timestamp.now(tz="UTC").isoformat(), "history": hist}
    _write_pin(models, new)
    return new


def _passing_prc_sha(models: Path, sha: str) -> str:
    ok, why, _ = prc_status(models, sha)
    if not ok:
        raise Refused(f"encoder {sha[:12]}: {why}")
    return file_sha256(Path(models) / SPEC_DIR / sha / PRC)


def load_pinned(models: Path, approved: Collection[tuple[str, str]]) -> tuple[Any, str]:
    """(NpEncoder, "ok") for the pinned pair, or (None, reason): DP off, never an exception. The serving chain shared
    by goldbot/engine/dp_serve.py and the health check `dp_serving`: a pin that reads; its (encoder, PCA) pair in
    `approved` (config/models/dp_v1_served.yaml); installed; its PRC passing on this machine and numpy and the very
    prc.json the pin was made on (pin.json `prc_sha256`); `seq1_np.load_or_off` loading it."""
    from goldbot.research import seq1_np as N
    try:
        p = current_pin(models)
    except Refused as exc:
        return None, f"pin unreadable ({exc})"
    if p is None:
        return None, f"no pin ({Path(models) / SPEC_DIR / PIN} absent)"
    sha, pca_sha = str(p["encoder_sha256"]), str(p.get("pca_sha256", ""))
    if (sha, pca_sha) not in {(str(a), str(b)) for a, b in approved}:
        return None, f"pinned encoder {sha[:12]} / PCA {pca_sha[:12]} is not in the approved list (dp_v1_served.yaml)"
    d = Path(models) / SPEC_DIR / sha
    if not (d / "encoder.json").exists() or not (d / "pca.json").exists():
        return None, f"pinned sha {sha[:12]} missing in {d.parent}"
    ok, why, _ = prc_status(models, sha)
    if not ok:
        return None, why
    try:
        prc_sha = file_sha256(d / PRC)
    except OSError as exc:
        return None, f"parity record unreadable: {exc}"
    if p.get("prc_sha256") != prc_sha:
        return None, "parity record changed since the pin (a new PRC): pin again to accept it"
    enc, why = N.load_or_off(d / "encoder.json", d / "pca.json", encoder_sha256=sha, pca_sha256=pca_sha)
    return (enc, "ok") if enc is not None else (None, why)


def unpin(models: Path) -> None:
    """DP off now: remove the pin (artifacts stay)."""
    _write_pin(models, None)


# ---------------------------------------------------------------------------------------------- command line
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.dp_artifacts", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=".", help="the checkout (brain: /opt/goldbot, the wrapper's cwd)")
    ap.add_argument("--models", default=None, help="models dir (default: research.models_dir, relative to --root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="Mac: bundle a recorded fold and install it on the brain")
    i.add_argument("fit_dir", type=Path)
    i.add_argument("--sha", required=True)
    i.add_argument("--host", default=BRAIN_HOST, help="ssh alias in ~/.ssh/goldbot.conf")
    r = sub.add_parser("receive", help="brain: one bundle file from stdin into the inbox")
    r.add_argument("sha")
    r.add_argument("name")
    for c in ("promote", "pin"):
        sub.add_parser(c).add_argument("sha")
    for c in ("rollback", "unpin", "status"):
        sub.add_parser(c)
    a = ap.parse_args(argv)
    root = Path(a.root)
    models = Path(a.models) if a.models else root / _models_dir()
    try:
        if a.cmd == "install":
            copy, run = ssh_transport(a.host)
            out: Any = install(a.fit_dir, a.sha, copy=copy, run=run)
        elif a.cmd == "receive":
            out = {"received": str(receive(root, a.sha, a.name, sys.stdin.buffer.read(MAX_FILE_BYTES + 1)))}
        elif a.cmd == "promote":
            out = promote(root, a.sha, models=models)
        elif a.cmd == "pin":
            out = pin(models, a.sha)
        elif a.cmd == "rollback":
            out = rollback(models) or {"pin": None, "dp": "off"}
        elif a.cmd == "unpin":
            unpin(models)
            out = {"pin": None, "dp": "off"}
        else:
            from goldbot.ops.checks.dp_serving import judge
            chk = judge(models)
            out = {"pin": current_pin(models), "status": chk.status if chk else "absent",
                   "reason": chk.reason if chk else "nothing installed (no models/dp-v1)"}
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


def _models_dir() -> str:
    try:
        from goldbot.config import load_settings
        return str(load_settings().research.models_dir)
    except Exception:                       # noqa: BLE001 - settings unreadable: the default layout
        return str(MODELS)


if __name__ == "__main__":
    raise SystemExit(main())
