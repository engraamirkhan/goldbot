"""box-learn-v1 multi-task NN (docs/research/prereg-2026-12-15-box-learn-v1.md section B3, frozen 4e7a3261; errata
rev 5a items 2 and 15). Research only: torch on the Mac CPU, no engine, no order path.

- Inputs (39): the fold's 37 selected pool columns, standardised on the training fold; a missing value takes the
  training-fold mean (errata 2: tf is the missing flag, missingness being fully determined by tf), then side and tf.
- Trunk: 39 -> 64 -> 64, GELU, dropout 0.2.
- Level-value head (the owner's entry, stop and target heads): v(e, s, x) = a_e + b_s + c_x + d_esx over the 180
  servable templates, L2 on d (`nn_d_l2`); masked Huber, delta 1.0 ATR_T, on the UNCLIPPED ATR_T labels (errata 15),
  cells that are decision-infeasible or unlabelled masked out.
- Fill head: P(retest) of E1m and EKm (BCE); auxiliary MAE / MFE in ATR_T of E1m / EKm / E0 (Huber). Both weighted
  `nn_aux_weight` [i]: the card fixes the heads, not their weights.
- Adam (lr 1e-3, weight decay 1e-3), batch 256, early stopping on the purged inner last-year block
  (`nn_patience` epochs without a better validation level loss, the best weights kept).

Deterministic per seed (torch.manual_seed, a seeded numpy batch order, deterministic algorithms, fixed threads), so
the truncation leg compares bit-identical decisions.

Process isolation: torch's and LightGBM's OpenMP runtimes cannot share a process on macOS (LightGBM after torch
aborts in pthread_mutex_init; a multi-threaded torch fit with LightGBM merely imported dies). Every fit therefore runs
in its own `python -m goldbot.research.box_learn_nn` process (`fit_many`), which returns the weights as numpy arrays;
inference is numpy (`Fitted.predict`, the serving form of section B3), so the parent never imports torch.
"""
from __future__ import annotations

import os
import pickle
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import numpy as np
from scipy.special import erf

N_ENTRY, N_STOP, N_EXIT = 3, 10, 6
N_TPL = N_ENTRY * N_STOP * N_EXIT
_E = np.repeat(np.arange(N_ENTRY), N_STOP * N_EXIT)
_S = np.tile(np.repeat(np.arange(N_STOP), N_EXIT), N_ENTRY)
_X = np.tile(np.arange(N_EXIT), N_ENTRY * N_STOP)


class Scaler(NamedTuple):
    mean: np.ndarray
    std: np.ndarray

    def apply(self, x: np.ndarray) -> np.ndarray:
        z = np.where(np.isfinite(x), x, self.mean[None, :])
        return (z - self.mean[None, :]) / self.std[None, :]


def scaler(x: np.ndarray) -> Scaler:
    """Training-fold mean and sd per column (an all-missing column: mean 0, sd 1)."""
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            m = np.nanmean(x, axis=0)
            s = np.nanstd(x, axis=0)
    m = np.where(np.isfinite(m), m, 0.0)
    s = np.where(np.isfinite(s) & (s > 1e-12), s, 1.0)
    return Scaler(m, s)


def design(x: np.ndarray, side: np.ndarray, tf_code: np.ndarray, sc: Scaler) -> np.ndarray:
    return np.column_stack([sc.apply(x), side.astype(float), tf_code.astype(float)]).astype(np.float32)


class Batch(NamedTuple):
    x: np.ndarray            # (n, 39)
    y: np.ndarray            # (n, 180) ATR_T, NaN where unknown
    m: np.ndarray            # (n, 180) bool: decision-feasible and labelled
    fill_y: np.ndarray       # (n, 2)
    fill_k: np.ndarray       # (n, 2) bool
    aux: np.ndarray          # (n, 6)
    aux_k: np.ndarray        # (n, 6) bool
    w: np.ndarray | None = None      # (n,) loss weight of the row's cells, mean 1 over the cells; None = all 1


def _net(n_in: int, hidden: int, dropout: float) -> Any:
    import torch
    from torch import nn

    class Net(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.trunk = nn.Sequential(nn.Linear(n_in, hidden), nn.GELU(), nn.Dropout(dropout),
                                       nn.Linear(hidden, hidden), nn.GELU(), nn.Dropout(dropout))
            self.a, self.b, self.c = nn.Linear(hidden, N_ENTRY), nn.Linear(hidden, N_STOP), nn.Linear(hidden, N_EXIT)
            self.d = nn.Linear(hidden, N_TPL)
            self.fill = nn.Linear(hidden, 2)
            self.aux = nn.Linear(hidden, 6)
            self.register_buffer("ie", torch.as_tensor(_E))
            self.register_buffer("is_", torch.as_tensor(_S))
            self.register_buffer("ix", torch.as_tensor(_X))

        def forward(self, x: Any) -> tuple[Any, Any, Any, Any]:
            h = self.trunk(x)
            d = self.d(h)
            v = self.a(h)[:, self.ie] + self.b(h)[:, self.is_] + self.c(h)[:, self.ix] + d
            return v, d, self.fill(h), self.aux(h)
    return Net()


def _losses(net: Any, b: dict[str, Any], spec: Any) -> tuple[Any, Any]:
    import torch
    import torch.nn.functional as F
    v, d, fl, ax = net(b["x"])
    m = b["m"]
    y = torch.where(m, b["y"], torch.zeros_like(b["y"]))
    hub = F.huber_loss(v, y, reduction="none", delta=spec.nn_huber_delta)
    w = b["w"][:, None]                     # over the cell count, not the batch's weight: unbiased for the epoch's loss
    level = (hub * m * w).sum() / m.sum().clamp(min=1)
    fk, ak = b["fill_k"], b["aux_k"]
    bce = F.binary_cross_entropy_with_logits(fl, b["fill_y"], reduction="none")
    fill = (bce * fk * w).sum() / fk.sum().clamp(min=1)
    aux_y = torch.where(ak, b["aux"], torch.zeros_like(b["aux"]))
    aux_l = F.huber_loss(ax, aux_y, reduction="none", delta=spec.nn_huber_delta)
    aux = (aux_l * ak * w).sum() / ak.sum().clamp(min=1)
    total = level + spec.nn_d_l2 * (d ** 2).mean() + spec.nn_aux_weight * (fill + aux)
    return total, level


def _tensors(b: Batch) -> dict[str, Any]:
    import torch
    return {"x": torch.as_tensor(b.x, dtype=torch.float32),
            "y": torch.as_tensor(np.nan_to_num(b.y, nan=0.0), dtype=torch.float32),
            "m": torch.as_tensor(b.m & np.isfinite(b.y)),
            "fill_y": torch.as_tensor(b.fill_y.astype(np.float32)), "fill_k": torch.as_tensor(b.fill_k),
            "aux": torch.as_tensor(np.nan_to_num(b.aux, nan=0.0).astype(np.float32)),
            "aux_k": torch.as_tensor(b.aux_k & np.isfinite(b.aux)),
            "w": torch.as_tensor(np.ones(len(b.x)) if b.w is None else b.w, dtype=torch.float32)}


class Fitted(NamedTuple):
    state: dict[str, np.ndarray]           # numpy weights (the .npz of section B3)
    n_in: int
    epochs: int

    def predict(self, x: np.ndarray, spec: Any = None, *, fast: bool = False) -> np.ndarray:
        """Numpy inference (eval mode: no dropout; exact erf GELU as torch's default). `fast`: float32 and the tanh
        GELU approximation, for the descriptive Friedman H only (never a decision)."""
        w = self.state
        dt = np.float32 if fast else np.float64

        def lin(h: np.ndarray, k: str) -> np.ndarray:
            return np.asarray(h @ w[f"{k}.weight"].T.astype(dt) + w[f"{k}.bias"].astype(dt), dtype=dt)

        def gelu(h: np.ndarray) -> np.ndarray:
            if fast:
                return np.asarray(0.5 * h * (1.0 + np.tanh(0.7978846 * (h + 0.044715 * h ** 3))), dtype=dt)
            return np.asarray(0.5 * h * (1.0 + erf(h / np.sqrt(2.0))), dtype=dt)
        x = np.asarray(x, dtype=dt)
        h = gelu(lin(gelu(lin(x, "trunk.0")), "trunk.3"))
        return lin(h, "a")[:, _E] + lin(h, "b")[:, _S] + lin(h, "c")[:, _X] + lin(h, "d")


def fit(train: Batch, val: Batch | None, spec: Any, seed: int, threads: int = 4) -> Fitted:
    """One seed's fit (module docstring), in THIS process (imports torch: call it from a worker, `fit_many`).
    `val` None: no early stopping, `nn_max_epochs` epochs."""
    import torch
    torch.manual_seed(seed)
    torch.set_num_threads(threads)
    torch.use_deterministic_algorithms(True)
    net = _net(train.x.shape[1], spec.nn_hidden, spec.nn_dropout)
    opt = torch.optim.Adam(net.parameters(), lr=spec.nn_lr, weight_decay=spec.nn_wd)
    tr = _tensors(train)
    va = _tensors(val) if val is not None and len(val.x) else None
    rng = np.random.default_rng(seed)
    n = len(train.x)
    best, best_state, stale, ep = np.inf, None, 0, 0
    for ep in range(1, spec.nn_max_epochs + 1):
        net.train()
        order = rng.permutation(n)
        for i in range(0, n, spec.nn_batch):
            ix = torch.as_tensor(order[i:i + spec.nn_batch])
            loss, _ = _losses(net, {k: t[ix] for k, t in tr.items()}, spec)
            opt.zero_grad()
            loss.backward()
            opt.step()
        if va is None:
            continue
        net.eval()
        with torch.no_grad():
            _, lv = _losses(net, va, spec)
        cur = float(lv)
        if cur < best - 1e-9:
            best, stale = cur, 0
            best_state = {k: v.detach().clone() for k, v in net.state_dict().items()}
        else:
            stale += 1
            if stale >= spec.nn_patience:
                break
    state = best_state if best_state is not None else {k: v.detach().clone() for k, v in net.state_dict().items()}
    keep = {k: v.numpy().astype(np.float64) for k, v in state.items() if not k.startswith(("ie", "is_", "ix"))}
    return Fitted(state=keep, n_in=train.x.shape[1], epochs=ep)


def fit_many(train: Batch, val: Batch | None, spec: Any, seeds: Sequence[int], threads: int = 8) -> list[Fitted]:
    """One fit per seed, each in its own `python -m goldbot.research.box_learn_nn` process (module docstring: only
    numpy, scipy and torch are imported there, never LightGBM), seeds in parallel; results in seed order."""
    seeds = [int(s) for s in seeds]
    workers = max(1, min(len(seeds), threads))
    per = max(1, threads // workers)
    plain = spec.model_dump() if hasattr(spec, "model_dump") else dict(vars(spec))
    out: dict[int, Fitted] = {}
    with tempfile.TemporaryDirectory(prefix="box-learn-nn-") as tmp:
        src = Path(tmp) / "in.pkl"
        with open(src, "wb") as fh:
            pickle.dump((tuple(train), None if val is None else tuple(val), plain), fh)
        env = {**os.environ, "OMP_NUM_THREADS": str(per), "MKL_NUM_THREADS": str(per)}
        todo = list(seeds)
        running: list[tuple[int, subprocess.Popen[bytes], Path]] = []
        while todo or running:
            while todo and len(running) < workers:
                s = todo.pop(0)
                dst = Path(tmp) / f"out-{s}.pkl"
                cmd = [sys.executable, "-m", "goldbot.research.box_learn_nn", str(src), str(s), str(per), str(dst)]
                running.append((s, subprocess.Popen(cmd, env=env, stderr=subprocess.PIPE), dst))
            s, p, dst = running.pop(0)
            _, err = p.communicate()
            if p.returncode != 0:
                for _, q, _ in running:
                    q.kill()
                raise RuntimeError(f"box-learn-v1 NN seed {s} failed ({p.returncode}): {err.decode()[-2000:]}")
            with open(dst, "rb") as fh:
                state, n_in, epochs = pickle.load(fh)
            out[s] = Fitted(state=state, n_in=n_in, epochs=epochs)
    return [out[s] for s in seeds]


def _main(argv: Sequence[str]) -> int:
    src, seed, threads, dst = argv[0], int(argv[1]), int(argv[2]), argv[3]
    with open(src, "rb") as fh:
        tr, va, plain = pickle.load(fh)
    f = fit(Batch(*tr), None if va is None else Batch(*va), SimpleNamespace(**plain), seed, threads)
    with open(dst, "wb") as fh:
        pickle.dump((f.state, f.n_in, f.epochs), fh)
    return 0


def export_npz(f: Fitted) -> dict[str, np.ndarray]:
    """Serving (section B3): the weights as numpy arrays, for numpy inference (`.npz`)."""
    return dict(f.state)


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
