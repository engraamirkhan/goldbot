"""dp-v1 serving: whether the engine's dp-v1 loader would serve the encoder/PCA on this host, and if not, why (ADR 0113
C2). goldbot/ops/dp_artifacts.py installs, pins and rolls back; scripts/ops/dp_prc.py measures parity here.

The check runs the engine's own loader (`goldbot.engine.dp_serve.load`, the call the engine makes at start) on the
same models directory and pins, so it reports what a restarted engine loads, never a second opinion. The running
engine's in-memory state is not readable from here: if a pin changed after the engine started, this line shows the
state the engine reaches at its next load.

  dp_serving  absent while models/dp-v1 does not exist (nothing installed yet)
              ok    "DP off: <reason>" while there is no pin: V4 serves by design
              warn  "DP off: <reason>": a pin exists but the loader would not serve it (not approved, sha missing,
                    bad artifact, parity unmeasured, failed, stale after a numpy or machine change, or a PRC newer
                    than the pin)
              ok    "DP servable: ...": the loader serves the pair

A DP that is off falls back to V4 (dp-v1 card section 7 ladder), so nothing here is a FAIL: the warning says that a
pin the team set is not serving. Reads models/dp-v1 and config/models/dp_v1_served.yaml; no order path, no torch.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "dp_serving"
Loader = Callable[[Path], tuple[Any, str]]          # models dir -> (encoder or None, reason)


def engine_load(models: Path) -> tuple[Any, str]:
    """The engine's loader, called exactly as the engine calls it (no bars are read: `load` only loads)."""
    from goldbot.engine import dp_serve
    s = dp_serve.load(models, bars=lambda arm, tf: None, native_of=lambda arm: None)
    return s.encoder, s.reason


def judge(models: Path, load: Loader = engine_load) -> Check | None:
    """The rules of the module docstring over `<models>/dp-v1` with the given loader."""
    from goldbot.ops import dp_artifacts as D
    if not (Path(models) / D.SPEC_DIR).is_dir():
        return None
    try:
        enc, why = load(Path(models))
    except Exception as exc:                 # noqa: BLE001 - the loader must not raise; if it does, say so
        enc, why = None, f"loader raised {type(exc).__name__}: {exc}"
    try:
        pin = D.current_pin(models)
    except D.Refused:
        pin = {}                             # a pin file exists but does not read: the team meant DP on
    if enc is None:
        return Check(name=NAME, status="ok" if pin is None else "warn", reason=f"DP off: {why}"[:400])
    pca_sha = getattr(getattr(enc, "pca", None), "sha256", "")
    parts = [f"DP servable: encoder {str(enc.sha256)[:12]}, PCA {str(pca_sha)[:12]}"]
    if pin:
        parts.append(f"pinned {pin.get('pinned_utc')}")
        ok, _, prc = D.prc_status(models, str(pin["encoder_sha256"]))
        if ok and prc is not None:
            parts.append(f"parity {(prc.get('fixture_parity') or {}).get('max_abs')} on {prc.get('machine')} numpy "
                         f"{prc.get('numpy')}, p95 {(prc.get('latency_ms') or {}).get('p95')} ms")
    return Check(name=NAME, status="ok", reason="; ".join(parts)[:400])


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=175, when=_brain)
def check_dp_serving(ctx: HealthContext) -> Check | None:
    """DP on or off as the engine's loader sees it, with its reason (module docstring)."""
    if ctx.settings is None:
        return Check(name=NAME, status="warn", reason="settings unreadable: DP state unknown")
    return judge(Path(ctx.settings.research.models_dir))
