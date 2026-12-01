"""dp-v1 serving (R2): whether the pinned seq1-emb-v2 encoder/PCA would serve on this host, and if not, why (ADR 0113
C2; goldbot/ops/dp_artifacts.py installs, pins and rolls back; scripts/ops/dp_prc.py measures parity here).

  dp_serving  absent while models/dp-v1 does not exist (nothing installed yet)
              ok    "DP off: no pin": installed but nothing pinned, V4 serves by design
              warn  "DP off: <reason>": a pin exists but the pair would not serve: the pinned sha's files are missing,
                    the serving loader refuses them (seq1_np.load_or_off: unreadable, edited, sha mismatch, PCA of
                    another encoder), or parity is unmeasured, failed, or measured on another machine or numpy
              ok    "DP servable: ...": the pinned pair loads and its PRC passed on this machine and numpy

A DP that is off falls back to V4 (dp-v1 card section 7 ladder), so nothing here is a FAIL: the warning says that a
pin the team set is not serving. Reads models/dp-v1 only (research.models_dir); no order path, no torch.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "dp_serving"


def judge(models: Path) -> Check | None:
    """The rules of the module docstring over `<models>/dp-v1`."""
    from goldbot.ops import dp_artifacts as D
    from goldbot.research import seq1_np as N
    if not (Path(models) / D.SPEC_DIR).is_dir():
        return None
    try:
        pin = D.current_pin(models)
    except D.Refused as exc:
        return Check(name=NAME, status="warn", reason=f"DP off: pin unreadable ({exc})"[:400])
    if pin is None:
        return Check(name=NAME, status="ok", reason=f"DP off: no pin ({Path(models) / D.SPEC_DIR / D.PIN} absent); "
                                                    "V4 serves")
    sha = str(pin["encoder_sha256"])
    d = Path(models) / D.SPEC_DIR / sha
    enc, pca = d / "encoder.json", d / "pca.json"
    if not enc.exists() or not pca.exists():
        return Check(name=NAME, status="warn", reason=f"DP off: pinned sha {sha[:12]} missing in {d.parent}")
    loaded, why = N.load_or_off(enc, pca, encoder_sha256=sha, pca_sha256=str(pin.get("pca_sha256", "")))
    if loaded is None:
        return Check(name=NAME, status="warn", reason=f"DP off: {why}"[:400])
    ok, why, prc = D.prc_status(models, sha)
    if not ok or prc is None:
        return Check(name=NAME, status="warn", reason=f"DP off: {why}"[:400])
    fx = (prc.get("fixture_parity") or {}).get("max_abs")
    lat = prc.get("latency_ms") or {}
    return Check(name=NAME, status="ok",
                 reason=(f"DP servable: encoder {sha[:12]}, PCA {str(pin.get('pca_sha256', ''))[:12]}, pinned "
                         f"{pin.get('pinned_utc')}; parity {fx} on {prc.get('machine')} numpy {prc.get('numpy')}, "
                         f"p95 {lat.get('p95')} ms"))


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=175, when=_brain)
def check_dp_serving(ctx: HealthContext) -> Check | None:
    """DP on or off, with its reason (module docstring)."""
    if ctx.settings is None:
        return Check(name=NAME, status="warn", reason="settings unreadable: DP state unknown")
    return judge(Path(ctx.settings.research.models_dir))
