"""dp-v1's served trunk and PCA: the live principal components rl-v1 reads (card
docs/research/prereg-2026-11-29-deep-policy.md rev 2 §2.1, §7; ADR 0109; ADR 0113 C2: "Inference on the brain is a
torch-free numpy forward pass of the TCN, PCA and heads, and no service imports torch"; rl-v1 card
docs/research/prereg-2026-11-30-rl-v1.md §3: "One `seq1-emb-v2` trunk and one `PcaArtifact`, the served v0 artifacts
of dp-v1, sha pinned. Three causal views per decision (native tf, 1h, 1d), bars as of `available_utc` (`asof_join`),
24 dims -> standardised PCs. Never fine-tuned, never refitted by rl-v1").

This module serves the trunk and the PCA only, not the E1 / S1 heads (they are `exit_policy.DpHeads`' business).

**The interface rl-v1 consumes (`goldbot/engine/rl_serve.py`; keep it exactly):**

    DpServe.pcs(arm_id: str, s: Pending) -> np.ndarray | None

- returns the standardised PCs of the candidate's three views, shape `(n_components,)` float64 (24 for the v0 PCA),
  PC1 first, in the PCA artifact's sign convention (each PC's largest-magnitude loading positive); rl-v1 reads PC1..PC4;
- the decision instant is `s.decision_utc` when set, else `s.bar_ts` (the signal bar's close);
- returns **None** (never raises) when DP is off (`on` False: nothing approved, no pin, the pin not approved, the PRC
  missing, failed or measured on another machine or numpy, an artifact missing, unreadable, sha-mismatched or a PCA
  of another encoder; `reason` says which), when the arm's native tf is unknown or not a native tf (1w is
  corpus-only), when a view has no bars, when any view is not a full 64-bar window of valid bars (stricter than the
  research `ok`, which admits a zero-padded window after the ATR warm-up: a padded view is never served), or when the
  forward pass fails. None means "no PCs for this candidate": the caller falls back as its card says.

`live_views(bars_by_tf, native, decision_utc) -> (X, ok)` builds the native / 1h / 1d views bit for bit as the research
`seq1_emb_v2.view_inputs` (its own `prepare`, `cut` and `one_hot`: one implementation, so no drift; tested on 2,000
decisions). The one difference is when a bar enters: research bars enter at `visible_at`; a live bar enters at its
**availability**, max(its `visible_at`, its `available_utc` (the store's write time; absent = `visible_at`), every
earlier bar's availability), found by `asof_join` on that availability. So a 1h or 1d bar enters only at its close and
only once it was written, and a later bar never enters before an earlier one (a late-written bar holds the bars after
it back with it, so a window never has a hole). On bars written on time this is exactly `view_inputs`.

`load(models_dir, manifest)` serves a pair only when three independent records agree (security review F1 on the
serving PR: "the yaml lists the APPROVED shas, pin.json picks the active one, and dp_serve serves only a pinned sha
that is in the approved list and whose PRC passes on this machine"):
1. `config/models/dp_v1_served.yaml` (`ServedManifest.approved`, reviewed in git; never settings.yaml) lists the
   approved (encoder, PCA) sha pairs. Empty, the committed state until the recorded fits land, is DP off.
2. `models/dp-v1/pin.json` (`dp_artifacts.current_pin`, written by `dp_artifacts pin` / `rollback` on the brain) picks
   the active pair; no pin is DP off. A pinned pair that is not in the approved list is DP off.
3. `models/dp-v1/<sha>/prc.json` (`dp_artifacts.prc_status`): the parity run passed for that encoder on this host's
   machine and numpy; missing, failed or measured elsewhere is DP off.
The files are `models/dp-v1/<sha>/encoder.json` and `pca.json`, loaded by `seq1_np.load_or_off` against the pinned
shas (their `compute_sha256`): missing, unreadable, edited or a PCA of another encoder is DP off. Any refusal, and a
missing or malformed manifest or another spec id, is DP off with `DpServe.reason` naming the first failing check, logged
at WARN; the engine and every other arm go on (card §7 ladder: "E1 or the encoder, or an artifact missing or
sha-mismatched (C2: DP off)"). Every load re-reads all three, so a restart after `dp_artifacts rollback` serves the
previous pin (if it is still approved and its PRC still passes) and never an unapproved file.

The serving objects read bars through two callables the engine wiring supplies (rl-v1 slice A): `bars(arm_id, tf)`,
the arm's instrument bars of `tf` (BAR_COLUMNS, optionally `available_utc`) or None, and `native_of(arm_id)`, the arm's
native tf or None. Timestamps are int64 epoch ns (`epoch_ns`). Outcome-free: no label, outcome or P&L is read here.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import yaml

from goldbot.base import FrozenRecord, load_record
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns
from goldbot.research import seq1_emb_v2 as V
from goldbot.research.seq1_np import NpEncoder, load_or_off

if TYPE_CHECKING:
    from goldbot.engine.exploration import Pending

log = logging.getLogger(__name__)

MANIFEST_PATH = Path(__file__).resolve().parents[2] / "config" / "models" / "dp_v1_served.yaml"
VALID = V.S.CHANNELS.index("valid")

BarsFor = Callable[[str, str], "pd.DataFrame | None"]
NativeOf = Callable[[str], "str | None"]


class ApprovedPair(FrozenRecord):
    """One reviewed (encoder, PCA) pair the brain may serve once pinned and its PRC passes."""
    encoder_sha256: str
    pca_sha256: str


class ServedManifest(FrozenRecord):
    """The approved dp-v1 trunk + PCA pairs (config/models/dp_v1_served.yaml). Empty is DP off."""
    spec_id: str = V.SPEC_ID
    approved: tuple[ApprovedPair, ...] = ()

    def approves(self, encoder_sha256: str, pca_sha256: str) -> bool:
        return ApprovedPair(encoder_sha256=encoder_sha256, pca_sha256=pca_sha256) in self.approved


def _ns(ts: Any) -> np.ndarray:
    return epoch_ns(pd.DatetimeIndex(pd.to_datetime(pd.Series(ts), utc=True)))


def _decisions(decision_utc: Any) -> np.ndarray:
    """int64 ns of one timestamp or a sequence of them."""
    if isinstance(decision_utc, (pd.Series, pd.Index, np.ndarray, list, tuple)):
        return _ns(list(decision_utc) if not isinstance(decision_utc, pd.Series) else decision_utc)
    return _ns([decision_utc])


def availability(bars: pd.DataFrame) -> np.ndarray:
    """Per bar (in `visible_at` order): int64 ns when it enters a live view, the running max of
    max(visible_at, available_utc); an absent or NaT `available_utc` is its `visible_at`."""
    vis = V.S._ns(bars["visible_at"])
    if "available_utc" in bars.columns:
        av = pd.to_datetime(bars["available_utc"], utc=True)
        av = av.where(av.notna(), pd.to_datetime(bars["visible_at"], utc=True))
        vis = np.maximum(vis, V.S._ns(av))
    return np.maximum.accumulate(vis) if len(vis) else vis


def last_available(avail: np.ndarray, dec: np.ndarray) -> np.ndarray:
    """Per decision: the index of the last bar available at or before it (-1: none), by `asof_join` on the bars'
    availability. `avail` is non-decreasing; of tied availabilities the latest bar is the one that joins."""
    if not len(avail):
        return np.full(len(dec), -1, dtype=np.int64)
    right = pd.DataFrame({"available_utc": pd.to_datetime(avail, unit="ns", utc=True),
                          "_last": np.arange(len(avail), dtype=np.int64)})
    right = right.drop_duplicates("available_utc", keep="last")    # no ties left for an unstable sort to reorder
    left = pd.DataFrame({"ts_utc": pd.to_datetime(dec, unit="ns", utc=True), "_row": np.arange(len(dec))})
    j = asof_join(left, right).sort_values("_row")["_last"]
    return j.fillna(-1).to_numpy(dtype=np.int64)


def live_views(bars_by_tf: Mapping[str, pd.DataFrame | None], native: str, decision_utc: Any
               ) -> tuple[np.ndarray, np.ndarray]:
    """The three views of each decision, (X (n, 3, 5 + 7, 64) float32, ok (n,)), bit for bit `view_inputs` on bars
    written on time; each bar enters at its `availability`. A tf with no bars gives a zero window (its tf channel
    set) and ok False. A native tf outside `NATIVE_TFS` raises (as research)."""
    if native not in V.NATIVE_TFS:
        raise ValueError(f"a decision's native tf is one of {', '.join(V.NATIVE_TFS)}, not {native}")
    spec = V.SPEC
    dec = _decisions(decision_utc)
    n = len(dec)
    nc = len(V.S.CHANNELS)
    X = np.zeros((n, len(V.VIEWS), V.S.n_inputs(spec.base), spec.base.window), dtype=np.float32)
    ok = np.ones(n, dtype=bool)
    for k, tf in enumerate((native, "1h", "1d")):
        X[:, k, nc:] = V.one_hot(np.full(n, V.ENC_TFS.index(V.enc_tf(tf))), spec)
        b = bars_by_tf.get(tf)
        if b is None or not len(b):
            ok[:] = False
            continue
        b = b.sort_values("visible_at", kind="stable").reset_index(drop=True)
        p = V.prepare(b, spec)
        w, okv = V.cut(p, last_available(availability(b), dec), spec)
        X[:, k, :nc] = w
        ok &= okv
    return X, ok


class DpServe:
    """dp-v1's served trunk + PCA for the engine: `pcs(arm_id, s)` (the module docstring's contract), `on`, `reason`
    and the pinned shas."""

    def __init__(self, encoder: NpEncoder | None, reason: str, *, bars: BarsFor, native_of: NativeOf) -> None:
        self.encoder = encoder
        self.reason = reason
        self._bars = bars
        self._native_of = native_of

    @property
    def on(self) -> bool:
        return self.encoder is not None

    @property
    def encoder_sha256(self) -> str | None:
        return self.encoder.sha256 if self.encoder is not None else None

    @property
    def pca_sha256(self) -> str | None:
        return self.encoder.pca.sha256 if self.encoder is not None and self.encoder.pca is not None else None

    def pcs(self, arm_id: str, s: Pending) -> np.ndarray | None:
        """The candidate's standardised PCs, (n_components,) float64, or None (see the module docstring)."""
        if self.encoder is None:
            return None
        try:
            native = self._native_of(arm_id)
            if native is None or native not in V.NATIVE_TFS:
                return None
            t = s.decision_utc if s.decision_utc is not None else s.bar_ts
            X, ok = live_views({tf: self._bars(arm_id, tf) for tf in {native, "1h", "1d"}}, native, t)
            if not ok[0] or not X[0, :, VALID, :].all():          # a short (zero-padded) view is never served
                return None
            return np.asarray(self.encoder.pcs(X)[0], dtype=np.float64)
        except Exception as exc:              # noqa: BLE001 - no PCs for this candidate; the engine continues
            log.warning("dp-v1 PCs for %s failed (%s): none served", arm_id, type(exc).__name__)
            return None


def load_manifest(path: Path | str = MANIFEST_PATH) -> ServedManifest:
    """The approved pairs, read tolerantly (ADR 0010): a field a newer release added (say the E1 / S1 heads' pairs) is
    dropped and counted in `schema_skew()`, so an older brain still serves the trunk; a wrong type raises."""
    return load_record(ServedManifest, yaml.safe_load(Path(path).read_text()), source="dp_v1_served")


def _active(models_dir: Path, manifest: Path | str, machine: str | None, numpy_version: str | None
            ) -> tuple[NpEncoder | None, str]:
    """(encoder, "ok") for the pinned, approved pair with a passing PRC here, else (None, the first failing check)."""
    from goldbot.ops import dp_artifacts as A
    try:
        m = load_manifest(manifest)
        if m.spec_id != V.SPEC_ID:
            raise ValueError(f"spec {m.spec_id} is not {V.SPEC_ID}")
    except Exception as exc:                  # noqa: BLE001 - DP off, the engine continues
        return None, f"bad manifest {manifest}: {type(exc).__name__}: {exc}"
    if not m.approved:
        return None, f"no approved sha ({Path(manifest).name} approves none)"
    try:
        pin = A.current_pin(models_dir)
    except A.Refused as exc:
        return None, f"pin unreadable: {exc}"
    if pin is None:
        return None, f"no pin ({models_dir / A.SPEC_DIR / A.PIN} absent)"
    sha, pca_sha = str(pin["encoder_sha256"]), str(pin.get("pca_sha256", ""))
    if not m.approves(sha, pca_sha):
        return None, f"pinned encoder {sha[:12]} / PCA {pca_sha[:12]} is not approved in {Path(manifest).name}"
    d = models_dir / A.SPEC_DIR / sha
    enc, why = load_or_off(d / "encoder.json", d / "pca.json", encoder_sha256=sha, pca_sha256=pca_sha)
    if enc is None:
        return None, why
    ok, why, _ = A.prc_status(models_dir, sha, machine=machine, numpy_version=numpy_version)
    if not ok:
        return None, f"PRC: {why}"
    return enc, "ok"


def load(models_dir: Path | str, manifest: Path | str = MANIFEST_PATH, *, bars: BarsFor, native_of: NativeOf,
         machine: str | None = None, numpy_version: str | None = None) -> DpServe:
    """The served trunk + PCA (approved in the manifest, pinned, PRC passed here), fail closed: any problem is DP off
    with its reason (WARN). `machine` / `numpy_version` default to this host's (tests pass another)."""
    enc, why = _active(Path(models_dir), manifest, machine, numpy_version)
    if enc is None:
        log.warning("dp-v1 trunk not served (%s): DP off", why)
    return DpServe(enc, why, bars=bars, native_of=native_of)


__all__ = ["MANIFEST_PATH", "ApprovedPair", "DpServe", "ServedManifest", "availability", "last_available", "live_views", "load",
           "load_manifest"]
