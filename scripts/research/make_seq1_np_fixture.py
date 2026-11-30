"""Write the CI-safe parity fixture of `seq1_np` (code review follow-up on #556): an untrained `seq1-emb-v2` artifact
(the production spec; its float32 blob stored, so no RNG change can alter it), a fixed batch of synthetic windows (no
market data: random moves, left padding, every tf channel) and torch's codes at every position.
tests/research/test_seq1_np.py::test_numpy_codes_match_the_committed_torch_fixture compares `NpEncoder.codes` with
them at atol 2e-6 without torch, so CI (no `dl` extra) still catches a change to the numpy forward.

    uv run --extra dl python scripts/research/make_seq1_np_fixture.py      # once; commit the three files
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "research" / "fixtures" / "seq1_np"


def main() -> int:
    import numpy as np
    import torch  # noqa: F401  - first (seq1.omp_before_torch)

    from goldbot.research import seq1 as S
    from goldbot.research import seq1_emb_v2 as V
    from goldbot.research import seq1_embed as E

    art = V.random_artifact(V.SPEC, seed=20261129)
    rng = np.random.default_rng(20261129)
    n, L = 14, V.SPEC.base.window
    X5 = np.clip(rng.standard_t(4, (n, 5, L)), -10, 10).astype(np.float32)
    X5[:, 4] = 1.0
    for i in range(0, n, 3):                       # left padding of different lengths, as early windows have
        pad = int(rng.integers(1, L - 2))
        X5[i, :, :pad] = 0.0
    X = np.concatenate([X5, V.one_hot(np.arange(n) % len(V.ENC_TFS))], axis=1).astype(np.float32)
    with S.TorchState(1) as t:
        net = E._net_of(art)
        with t.no_grad():
            codes = net.codes(t.from_numpy(X)).numpy().astype(np.float32)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "artifact.json").write_text(art.model_dump_json() + "\n")       # end-of-file hook
    np.save(OUT / "inputs.npy", X)
    np.save(OUT / "codes.npy", codes)
    print(f"artifact sha256 {art.sha256}; inputs {X.shape}; codes {codes.shape}; torch {t.__version__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
