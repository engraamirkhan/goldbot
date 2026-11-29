"""Torch-free numpy inference of dp-v1's encoder `seq1-emb-v2` and its label-free PCA (ADR 0113 C2: "Inference on the
brain is a torch-free numpy forward pass of the TCN, PCA and heads, and no service imports torch"; card
docs/research/prereg-2026-11-29-deep-policy.md §4 C2, §5 code-parity oracle).

`NpEncoder` re-implements `seq1_embed.build`'s eval-mode forward (dropout off) from the artifact's float32 weights:
the input projection, six residual blocks of two causal dilated convolutions written as one matrix product over the
stacked taps (as `seq1.build_net`), the 8-dim bottleneck. It computes in float64, so the result does not depend on
the host's float32 BLAS blocking (Accelerate on the Mac, OpenBLAS on the aarch64 brain): the only difference from the
torch forward is torch's own float32 rounding, bounded by the parity test at atol 2e-6 (tests/research/test_seq1_np.py
on the Mac; the serving PR's PRC repeats it on the brain, ADR 0113 C2).

`load_or_off` is the serving loader: a missing, unreadable or sha-mismatched encoder or PCA artifact, or a PCA fit on
another encoder's codes, returns (None, reason) and never raises: DP is off and the arm falls back to V4 (card §7
ladder, KD6). The PCA artifact (`PcaArtifact`) lives here so the brain needs numpy and pydantic only.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import numpy as np

from goldbot.base import FrozenRecord

log = logging.getLogger(__name__)


class PcaArtifact(FrozenRecord):
    """A label-free PCA of the 24-dim view codes (card §2 P): PCs are rows of `components`, ordered by variance, each
    signed so its largest-magnitude loading is positive; `sd` = sqrt of the eigenvalue, so PCs are standardised on the
    fit rows. `encoder_sha256` pins the encoder whose codes it was fit on."""
    spec_id: str = "seq1-emb-v2-pca"
    encoder_sha256: str
    n_fit: int
    mean: tuple[float, ...]
    components: tuple[tuple[float, ...], ...]
    sd: tuple[float, ...]
    sha256: str = ""

    @property
    def n_components(self) -> int:
        return len(self.components)

    def compute_sha256(self) -> str:
        body = self.model_dump(mode="json", exclude={"sha256"})
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def pca_transform(p: PcaArtifact, Z: np.ndarray) -> np.ndarray:
    """Standardised PCs of codes Z (n, 24) -> (n, n_components)."""
    z = np.asarray(Z, dtype=np.float64)
    return (z - np.asarray(p.mean)) @ np.asarray(p.components).T / np.asarray(p.sd)


def load_pca(raw: str) -> PcaArtifact:
    p = PcaArtifact.model_validate_json(raw)
    if p.compute_sha256() != p.sha256:
        raise ValueError("seq1-emb-v2 PCA artifact sha mismatch")
    return p


class NpEncoder:
    """The eval-mode forward of `seq1_embed.build` in numpy float64 (weights from a verified artifact)."""

    def __init__(self, *, window: int, kernel: int, dilations: tuple[int, ...], dim: int,
                 weights: dict[str, np.ndarray], sha256: str, pca: PcaArtifact | None = None) -> None:
        self.window, self.kernel, self.dilations, self.dim = window, kernel, dilations, dim
        self.w = weights
        self.sha256 = sha256
        self.pca = pca

    @classmethod
    def from_artifact(cls, art: Any, pca: PcaArtifact | None = None) -> NpEncoder:
        """`art`: a `seq1_embed.EmbedArtifact` (its sha recomputed here; a mismatch raises)."""
        if art.compute_sha256() != art.sha256 or not art.outcome_free:
            raise ValueError("seq1-emb-v2 artifact sha mismatch or not outcome-free")
        if pca is not None and pca.encoder_sha256 != art.sha256:
            raise ValueError("the PCA was fit on another encoder's codes")
        w, off = {}, 0
        for name, shape in zip(art.names, art.shapes, strict=True):
            n = int(np.prod(shape)) if shape else 1
            w[name] = np.frombuffer(art.blob, dtype="<f4", count=n, offset=off * 4).reshape(shape).astype(np.float64)
            off += n
        if off * 4 != len(art.blob):
            raise ValueError("seq1-emb-v2 artifact blob size does not match its shapes")
        b = art.spec.base
        return cls(window=b.window, kernel=b.kernel, dilations=tuple(b.dilations), dim=art.spec.dim, weights=w,
                   sha256=art.sha256, pca=pca)

    def _lin(self, x: np.ndarray, name: str) -> np.ndarray:
        return x @ self.w[f"{name}.weight"].T + self.w[f"{name}.bias"]

    def _causal(self, x: np.ndarray, name: str, d: int) -> np.ndarray:
        L = x.shape[1]
        pad = (self.kernel - 1) * d
        xp = np.concatenate([np.zeros((x.shape[0], pad, x.shape[2])), x], axis=1)
        taps = np.concatenate([xp[:, i * d:i * d + L, :] for i in range(self.kernel)], axis=2)
        return self._lin(taps, f"{name}.mix")

    def codes(self, X: np.ndarray) -> np.ndarray:
        """Every position's 8-dim code, (n, window, dim); causal (position t reads positions <= t)."""
        x = np.asarray(X, dtype=np.float64)
        if x.ndim == 2:
            x = x[None]
        z = self._lin(x.transpose(0, 2, 1), "trunk.inp")
        for i, d in enumerate(self.dilations):
            a = np.maximum(self._causal(z, f"trunk.blocks.{i}.a", d), 0.0)
            z = np.maximum(z + self._causal(a, f"trunk.blocks.{i}.b", d), 0.0)
        return self._lin(z, "bottleneck")

    def embed(self, X: np.ndarray) -> np.ndarray:
        """The code at the window's last position: (n, dim), or (dim,) for one window (C, L)."""
        one = np.asarray(X).ndim == 2
        out = self.codes(X)[:, -1, :]
        return out[0] if one else out

    def embed_views(self, Xv: np.ndarray) -> np.ndarray:
        """Views (n, 3, C, L) -> z (n, 3 x dim): [z_native, z_1h, z_1d]."""
        x = np.asarray(Xv)
        n, k = x.shape[:2]
        return self.embed(x.reshape(n * k, *x.shape[2:])).reshape(n, k * self.dim)

    def pcs(self, Xv: np.ndarray) -> np.ndarray:
        if self.pca is None:
            raise ValueError("no PCA artifact loaded")
        return pca_transform(self.pca, self.embed_views(Xv))


def load_or_off(encoder_path: Path | str, pca_path: Path | str, *, encoder_sha256: str,
                pca_sha256: str) -> tuple[NpEncoder | None, str]:
    """(encoder, "ok"), or (None, reason) when an artifact is missing, unreadable, not the manifest's sha, or the PCA
    belongs to another encoder: DP off, never an exception (ADR 0113 C2)."""
    from goldbot.research import seq1_embed as E
    try:
        art = E.load(Path(encoder_path).read_text())
        if art.sha256 != encoder_sha256:
            raise ValueError(f"encoder sha {art.sha256[:12]} is not the manifest's {encoder_sha256[:12]}")
        pca = load_pca(Path(pca_path).read_text())
        if pca.sha256 != pca_sha256:
            raise ValueError(f"PCA sha {pca.sha256[:12]} is not the manifest's {pca_sha256[:12]}")
        return NpEncoder.from_artifact(art, pca), "ok"
    except FileNotFoundError as e:
        why = f"missing artifact: {e.filename}"
    except Exception as e:                       # any bad artifact turns DP off; the engine continues on V4
        why = f"bad artifact: {e}"
    log.warning("seq1-emb-v2 off: %s", why)
    return None, why


__all__ = ["NpEncoder", "PcaArtifact", "load_or_off", "load_pca", "pca_transform"]
