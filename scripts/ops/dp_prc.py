"""dp-v1 serving PRC on the brain (aarch64, OpenBLAS): ADR 0113 C2 "the serving PR's PRC repeats [the parity] on the
brain". Writes one JSON report; with --sha it also records it as models/dp-v1/<sha>/prc.json, which `dp_artifacts pin`
and the health check `dp_serving` require (same machine, same numpy).

  fixture parity    NpEncoder on the committed fixture (tests/research/fixtures/seq1_np: the production-spec artifact,
                    14 windows and torch's codes) at every position, max abs <= PARITY_ATOL (2e-6)
  installed parity  (--sha) the installed encoder's last-position codes and PCs on the fixture windows against the
                    reference.json computed where the bundle was built (codes <= PARITY_ATOL, PCs <= PCS_ATOL)
  latency           p50/p95 ms of one decision (3 views -> 24 codes -> PCs), the serving call, after a warm-up
  RSS               MB before loading, after loading, and the process peak
  load / restart    in-process load_or_off seconds; restart = a fresh interpreter importing seq1_np and loading
                    the pair (what an engine restart pays), skipped with --no-restart

Run on the brain as the service user (docs/RUNBOOK.md "dp-v1 artifacts"):
  cd /opt/goldbot && sudo -u goldbot .venv/bin/python scripts/ops/dp_prc.py --sha <sha>
Exit 0 when every measured parity passes, 1 otherwise. Read-only except the report files.
"""
from __future__ import annotations

import argparse
import json
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from goldbot.ops import dp_artifacts as D  # noqa: E402

PCS_ATOL = 1e-4          # = tests/research/test_seq1_np.py PCs against the research path


def rss_mb() -> float:
    """Current RSS in MB (Linux /proc; elsewhere the peak, the best the platform offers without psutil)."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    return peak_mb()


def peak_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1 << 20) if sys.platform == "darwin" else r / 1024     # bytes on macOS, KiB on Linux


def fixture_parity(fixture: Path) -> dict[str, Any]:
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_embed as E
    from goldbot.research import seq1_np as N
    art = E.load((fixture / "artifact.json").read_text())
    X, want = np.load(fixture / "inputs.npy"), np.load(fixture / "codes.npy")
    got = N.NpEncoder.from_artifact(art).codes(X)
    m = float(np.abs(got - want).max()) if got.shape == want.shape else float("inf")
    return {"ok": bool(m <= V.PARITY_ATOL), "max_abs": m, "atol": V.PARITY_ATOL, "artifact_sha256": art.sha256,
            "shape": list(got.shape)}


def installed_parity(enc: Any, ref: dict[str, Any], fixture: Path) -> dict[str, Any]:
    from goldbot.research import seq1_emb_v2 as V
    if ref.get("inputs_sha256") != D.file_sha256(fixture / "inputs.npy"):
        return {"ok": False, "why": "the fixture inputs are not the ones the reference was computed on"}
    x = np.load(fixture / "inputs.npy")
    k = int(ref["views"])
    views = x[:k * 3].reshape(k, 3, *x.shape[1:])
    c = float(np.abs(enc.embed(x) - np.asarray(ref["codes_last"])).max())
    p = float(np.abs(enc.pcs(views) - np.asarray(ref["pcs"])).max())
    return {"ok": bool(c <= V.PARITY_ATOL and p <= PCS_ATOL), "codes_max_abs": c, "pcs_max_abs": p,
            "codes_atol": V.PARITY_ATOL, "pcs_atol": PCS_ATOL}


def latency(enc: Any, fixture: Path, repeats: int) -> dict[str, Any]:
    x = np.load(fixture / "inputs.npy")
    one = x[:3][None]                                   # one decision: (1, 3 views, C, L)
    for _ in range(3):
        enc.pcs(one)
    ts = []
    for _ in range(repeats):
        t = time.perf_counter()
        enc.pcs(one)
        ts.append((time.perf_counter() - t) * 1e3)
    a = np.asarray(ts)
    return {"p50": round(float(np.percentile(a, 50)), 4), "p95": round(float(np.percentile(a, 95)), 4),
            "max": round(float(a.max()), 4), "n": repeats}


def restart_s(enc_path: Path, pca_path: Path, sha: str, pca_sha: str) -> float:
    code = ("import sys, time; t = time.perf_counter(); sys.modules['torch'] = None\n"
            "from goldbot.research import seq1_np as N\n"
            f"e, why = N.load_or_off({str(enc_path)!r}, {str(pca_path)!r}, encoder_sha256={sha!r}, "
            f"pca_sha256={pca_sha!r})\n"
            "assert e is not None, why\nprint(time.perf_counter() - t)\n")
    t = time.perf_counter()
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"fresh-interpreter load failed: {r.stderr.strip()[-400:]}")
    return round(time.perf_counter() - t, 3)


def run(a: argparse.Namespace) -> dict[str, Any]:
    from goldbot.research import seq1_np as N
    fixture = Path(a.fixture)
    rep: dict[str, Any] = {"machine": platform.machine(), "system": platform.system(), "python":
                           platform.python_version(), "numpy": np.__version__, "measured_utc":
                           time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    rss0 = rss_mb()
    rep["fixture_parity"] = fixture_parity(fixture)
    enc = None
    if a.sha:
        sha = D.check_sha(a.sha)
        d = Path(a.models) / D.SPEC_DIR / sha
        bundle = json.loads((d / D.BUNDLE).read_text())
        rep["encoder_sha256"], rep["pca_sha256"] = sha, bundle["pca_sha256"]
        t = time.perf_counter()
        enc, why = N.load_or_off(d / "encoder.json", d / "pca.json", encoder_sha256=sha,
                                 pca_sha256=bundle["pca_sha256"])
        rep["load_s"] = round(time.perf_counter() - t, 4)
        if enc is None:
            rep["installed_parity"] = {"ok": False, "why": why}
        else:
            rep["installed_parity"] = installed_parity(enc, json.loads((d / "reference.json").read_text()), fixture)
            if not a.no_restart:
                rep["restart_s"] = restart_s(d / "encoder.json", d / "pca.json", sha, bundle["pca_sha256"])
    else:
        from goldbot.research import seq1_emb_v2 as V
        from goldbot.research import seq1_embed as E
        art = E.load((fixture / "artifact.json").read_text())
        pca = V.fit_pca(np.random.default_rng(0).normal(0, 1, (100, 24)), encoder_sha256=art.sha256)
        t = time.perf_counter()
        enc = N.NpEncoder.from_artifact(art, pca)
        rep["load_s"] = round(time.perf_counter() - t, 4)
    rss1 = rss_mb()
    if enc is not None:
        rep["latency_ms"] = latency(enc, fixture, a.repeats)
    rep["rss_mb"] = {"before_load": round(rss0, 1), "after_load": round(rss1, 1), "peak": round(peak_mb(), 1)}
    rep["ok"] = bool(rep["fixture_parity"]["ok"] and (not a.sha or rep["installed_parity"].get("ok") is True))
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fixture", default=str(D.FIXTURE))
    ap.add_argument("--models", default="models", help="research.models_dir (brain: /opt/goldbot/models)")
    ap.add_argument("--sha", default=None, help="the installed encoder sha: also record models/dp-v1/<sha>/prc.json")
    ap.add_argument("--out", default=None, help="report path (default: stdout only)")
    ap.add_argument("--repeats", type=int, default=500)
    ap.add_argument("--no-restart", action="store_true", help="skip the fresh-interpreter load timing")
    a = ap.parse_args(argv)
    rep = run(a)
    text = json.dumps(rep, indent=1, sort_keys=True)
    if a.out:
        Path(a.out).write_text(text)
    if a.sha:
        from goldbot.base import write_atomic
        write_atomic(Path(a.models) / D.SPEC_DIR / a.sha / D.PRC, text)
    print(text)
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
