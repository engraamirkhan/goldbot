"""The rl-v1 posterior and its Thompson decision (H-112; prereg-2026-11-30-rl-v1.md sections 3, 4, 7, 7a, 9), and the
append-only aux.db store `rl_posteriors` / `rl_kill_latch` (aux migration 49) the engine reads.

* Posterior. Per (account, variant), one Gaussian posterior per take size f in REPLAY_SIZES: mean theta_a and
  covariance sigma2_a Sigma_a over the inputs x (one intercept per arm + the dp-v1 PC slopes, d <= 14), and for
  variant B the expected shortfall ES_a. "Each posterior carries the account id and its sha, and the engine refuses
  one that is not its own" (7a R1): the body names its account, broker and variant; `posterior_sha` is the sha256 of
  the canonical body; `read_served` recomputes it and refuses a mismatch, a body that is not a posterior, another
  account's or variant's body, and a posterior published more than STALE_AFTER ago.
* Thompson decision. "Draw theta_a from each posterior (seed = hash(candidate_id, variant, posterior sha)); take the
  argmax over {skip, Q_0.25, Q_0.5, Q_1}. Variant B replaces Q_a by its CVaR score", Q_a = theta_a x - f_a cost(x) +
  f_a gap, B's score Q_a - eta (Q_a - ES_a). p_TS is the share of TS_DRAWS seeded draws whose argmax is each action.
  The Thompson action is drawn from that logged p_TS with one more seeded uniform, so p_TS is the decision's exact
  propensity (an IPW weight never rests on an approximation of it).
* Non-finite guard (R9). "If any input of x, any draw, cost(x), gap, any Q or B's CVaR score is not finite, the
  decision is skip, with propensity 0 for every take (logged `rl_gate:nonfinite`), and no explore draw is taken. The
  argmax runs over finite values only; ties resolve to skip, then to the smallest f." A masked (infeasible) take is
  Q = -inf (card T1): out of the argmax, never a non-finite skip.
* Exploration floor. "`explore_u(candidate_id, variant)` < eps: the action is drawn uniformly over the three take
  sizes instead"; `explore_u` reads only those two, and the size is read from the same uniform (u / eps in thirds).
* Kill latch (section 9). "A restart reads the latch before any RL send, and a missing or unreadable latch counts as a
  kill": no latch row for (account, variant) is not killed; a store that cannot be read is killed (`killed`).

Isolation: this module never imports `rl_reward` (tests/test_entry_refusals.py), sends nothing and sizes nothing; the
engine applies the returned action only through the RiskGate.
"""
from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
from collections.abc import Collection, Sequence
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field, FiniteFloat, ValidationError, model_validator

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research.rl_log import REPLAY_SIZES, mu_of

log = logging.getLogger("goldbot.rl_posterior")

SPEC_VERSION: Literal["rl-v1"] = "rl-v1"
Variant = Literal["A", "B", "C"]
# card section 11 (frozen; a change is a new SPEC_VERSION and K +1)
EPSILON: dict[str, float] = {"A": 0.10, "B": 0.10, "C": 0.25}     # EPSILON: explore uniform over the take sizes
TS_DRAWS = 256                                                    # TS_DRAWS, seeded per (candidate, variant, sha)
CVAR_ETA = 0.05                                                   # CVAR (B): eta 0.05 at level 0.10
MAX_INPUTS = 14                                                   # INPUTS: d <= 14
STALE_AFTER = pd.Timedelta(hours=49)    # R201 reading: two missed 21:15 updates and an hour; then rl_gate:stale
NONFINITE = "rl_gate:nonfinite"
INFEASIBLE = "rl_gate:infeasible"       # card T1: every take deterministically infeasible (a mask), a skip at mu 1
_EXPLORE_TAG = "rl-v1|explore"
_UNIT = float(16 ** 13)                 # 13 hex digits = 52 bits: a uniform in [0, 1) exact in a double


class ActionPosterior(FrozenRecord):
    """One take size's Gaussian posterior: theta ~ N(mean, cov), cov = sigma2 x Sigma (Sigma the ridge inverse);
    `es` B's expected shortfall of f x (net - lambda_os o) (None for A and C); the forward and prior row counts."""
    f: float
    mean: tuple[FiniteFloat, ...]
    cov: tuple[tuple[FiniteFloat, ...], ...]
    sigma2: float = Field(gt=0, allow_inf_nan=False)
    es: float | None = Field(None, allow_inf_nan=False)
    n_rows: int = Field(ge=0)
    prior_rows: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _shapes(self) -> ActionPosterior:
        if self.f not in REPLAY_SIZES:
            raise ValueError(f"f {self.f} is not one of {REPLAY_SIZES}")
        d = len(self.mean)
        if len(self.cov) != d or any(len(r) != d for r in self.cov):
            raise ValueError(f"cov is not {d} x {d}")
        return self


class Posterior(FrozenRecord):
    """One (account, variant)'s rl-v1 posterior as of the update's 21:00 UTC cutoff (`as_of_utc`): `columns` names
    the inputs x in order (`arm:<ARM>` intercepts, then the PC slopes the broker's parity kept), one ActionPosterior
    per take size in REPLAY_SIZES order."""
    spec_version: Literal["rl-v1"] = SPEC_VERSION
    account_id: str = Field(min_length=1)
    broker: str = Field(min_length=1)
    variant_id: Variant
    as_of_utc: UtcTimestamp
    columns: tuple[str, ...] = Field(min_length=1)
    actions: tuple[ActionPosterior, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Posterior:
        if len(self.columns) > MAX_INPUTS:
            raise ValueError(f"{len(self.columns)} inputs: rl-v1 allows at most {MAX_INPUTS} (card section 3)")
        if tuple(a.f for a in self.actions) != REPLAY_SIZES:
            raise ValueError(f"one action posterior per size, in order {REPLAY_SIZES}")
        if any(len(a.mean) != len(self.columns) for a in self.actions):
            raise ValueError("every action posterior has one coefficient per input column")
        if self.variant_id == "B" and any(a.es is None for a in self.actions):
            raise ValueError("variant B carries ES for every take size (none: nothing is published)")
        return self

    def body(self) -> str:
        """The canonical JSON body (what is stored and hashed)."""
        return self.model_dump_json()

    @property
    def sha(self) -> str:
        return posterior_sha(self.body())


def posterior_sha(body: str) -> str:
    """sha256 of a posterior's stored body."""
    return hashlib.sha256(body.encode()).hexdigest()


class TsOut(FrozenRecord):
    """One variant's decision on one candidate: `p_ts` over (skip, 0.25, 0.5, 1), the Thompson action `f_ts`, the
    explore draw (`explore_u`, `explore`), the action `f_a` (0: skip) and its logged propensity `mu`; `gate`
    rl_gate:nonfinite on a non-finite input or score (a skip at mu 1, p_TS(skip) 1)."""
    p_ts: tuple[float, float, float, float]
    f_ts: float
    explore: bool
    explore_u: float = Field(ge=0, lt=1)
    f_a: float
    mu: float = Field(ge=0, le=1)
    epsilon: float
    gate: str | None = None
    posterior_sha: str

    @property
    def action(self) -> Literal["skip", "take"]:
        return "skip" if self.f_a == 0.0 else "take"


def explore_u(candidate_id: str, variant: str) -> float:
    """The exploration draw in [0, 1): a hash of the candidate id and the variant only (card section 5)."""
    return int(hashlib.sha256(f"{_EXPLORE_TAG}|{candidate_id}|{variant}".encode()).hexdigest()[:13], 16) / _UNIT


def _seed(candidate_id: str, variant: str, sha: str) -> int:
    return int(hashlib.sha256(f"{SPEC_VERSION}|ts|{candidate_id}|{variant}|{sha}".encode()).hexdigest()[:16], 16)


def _chol(cov: np.ndarray) -> np.ndarray | None:
    """The covariance's Cholesky factor (unique, so every host draws the same theta); a zero covariance draws its
    mean; any other matrix that is not positive definite is None (the caller fails closed)."""
    if not np.isfinite(cov).all():
        return None
    if not cov.any():
        return np.zeros_like(cov)
    try:
        return np.linalg.cholesky(cov)
    except np.linalg.LinAlgError:
        return None


def thompson(post: Posterior, x: Sequence[float], cost: float, gap: float, variant: str, candidate_id: str, *,
             masked: Collection[float] = ()) -> TsOut:
    """The variant's decision on one candidate (module docstring): `x` the inputs in `post.columns` order, `cost` the
    decision-time cost(x) in R at f 1, `gap` the broker's fill gap for the arm; `masked` the take sizes that are
    deterministically infeasible (Q = -inf). Raises on a posterior of another variant (a caller's bug, never served)."""
    if variant != post.variant_id:
        raise ValueError(f"posterior of variant {post.variant_id} asked for variant {variant}")
    eps = EPSILON[variant]
    sha = post.sha
    u = explore_u(candidate_id, variant)
    skip = TsOut(p_ts=(1.0, 0.0, 0.0, 0.0), f_ts=0.0, explore=False, explore_u=u, f_a=0.0, mu=1.0, epsilon=eps,
                 gate=NONFINITE, posterior_sha=sha)
    masked = {float(f) for f in masked}
    if masked & set(REPLAY_SIZES) == set(REPLAY_SIZES):
        # card T1 (quant HIGH 2): every take infeasible: Q = -inf for each, so the decision is skip, and the explore
        # draw (uniform over take sizes) has no action to take either: logged as a gate (mu 1, p_TS(skip) 1)
        return skip.model_copy(update={"gate": INFEASIBLE})
    xv = np.asarray([float(v) for v in x], dtype=float)
    if xv.shape != (len(post.columns),):
        raise ValueError(f"x has {xv.size} values for {len(post.columns)} columns")
    if not (np.isfinite(xv).all() and math.isfinite(cost) and math.isfinite(gap)):
        return skip
    rng = np.random.default_rng(_seed(candidate_id, variant, sha))
    scores = np.zeros((TS_DRAWS, 1 + len(REPLAY_SIZES)))          # column 0: skip at 0
    with np.errstate(all="ignore"):
        for j, a in enumerate(post.actions, start=1):
            chol = _chol(np.asarray(a.cov, dtype=float))
            z = rng.standard_normal((TS_DRAWS, len(post.columns)))
            if chol is None:
                return skip
            theta = np.asarray(a.mean, dtype=float) + z @ chol.T
            if not np.isfinite(theta).all():
                return skip
            q = theta @ xv - a.f * cost + a.f * gap
            if variant == "B":
                if a.es is None:
                    return skip
                q = q - CVAR_ETA * (q - a.es)
            if not np.isfinite(q).all():
                return skip
            scores[:, j] = -np.inf if a.f in masked else q
        u_ts = float(rng.random())
    best = np.argmax(scores, axis=1)            # the first maximum: skip, then the smallest f
    counts = np.bincount(best, minlength=scores.shape[1])
    p_ts = tuple(float(c) / TS_DRAWS for c in counts)
    f_ts = (0.0, *REPLAY_SIZES)[int(np.searchsorted(np.cumsum(counts), u_ts * TS_DRAWS, side="right"))]
    explore = u < eps
    f_a = REPLAY_SIZES[min(len(REPLAY_SIZES) - 1, int(u / eps * len(REPLAY_SIZES)))] if explore else f_ts
    p4 = (p_ts[0], p_ts[1], p_ts[2], p_ts[3])
    return TsOut(p_ts=p4, f_ts=f_ts, explore=explore, explore_u=u, f_a=f_a, mu=mu_of(f_a, p4, eps), epsilon=eps,
                 posterior_sha=sha)


def design(columns: Sequence[str], *, arm: str, side: int, pcs: dict[str, float]) -> list[float]:
    """The inputs x of one candidate in `columns` order (card section 3): 1 on its arm's intercept, then PC1,
    side x PC1, PC2, side x PC2, PC3, PC4 as named (`pc1`, `side_pc1`, ...). Raises on an arm the posterior has no
    intercept for and on a missing PC (the engine fails closed: rl_gate:stale)."""
    if f"arm:{arm}" not in columns:
        raise KeyError(f"no intercept for arm {arm}")
    out: list[float] = []
    for c in columns:
        if c.startswith("arm:"):
            out.append(1.0 if c == f"arm:{arm}" else 0.0)
        elif c.startswith("side_"):
            out.append(float(side) * float(pcs[c.removeprefix("side_")]))
        else:
            out.append(float(pcs[c]))
    return out


# ------------------------------------------------------------------------------------------- the store
_MAX_NS = 2 ** 63 - 1
_POST_COLS = ("account_id", "broker", "variant_id", "sha", "parent_sha", "body", "published_ns", "preserve_ok")


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def publish(db: Database, post: Posterior, *, preserve_ok: bool, parent_sha: str | None, now: pd.Timestamp) -> str:
    """Append one posterior (its sha returned). `preserve_ok` False records it but leaves `parent_sha` served."""
    body = post.body()
    sha = posterior_sha(body)
    with db.write() as conn:
        conn.execute(f"INSERT OR IGNORE INTO rl_posteriors ({', '.join(_POST_COLS)}) "
                     f"VALUES ({', '.join('?' * len(_POST_COLS))})",
                     (post.account_id, post.broker, post.variant_id, sha, parent_sha, body, _ns(now),
                      int(preserve_ok)))
    return sha


def served_row(db: Database, account_id: str, variant: str, *, at_ns: int | None = None
               ) -> tuple[str, str, int] | None:
    """(sha, body, published_ns) of the newest posterior of (account, variant) that passed the pre-serve check
    (published at or before `at_ns` when given)."""
    with db.connection() as conn:
        row = conn.execute("SELECT sha, body, published_ns FROM rl_posteriors WHERE account_id = ? AND variant_id = ? "
                           "AND preserve_ok = 1 AND published_ns <= ? ORDER BY published_ns DESC, sha LIMIT 1",
                           (account_id, variant, _MAX_NS if at_ns is None else at_ns)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]), int(row[2]))


def read_served(db: Database, account_id: str, variant: str, *, now: pd.Timestamp | None = None) -> Posterior | None:
    """The posterior (account, variant) may serve, or None (fail closed: rl_gate:stale): none published, the store
    unreadable, the sha not the body's, a body that is not a posterior or names another account or variant, or (with
    `now`) one published more than STALE_AFTER before it. With `now` only posteriors published by then are seen (the
    one served at that time)."""
    try:
        row = served_row(db, account_id, variant, at_ns=None if now is None else _ns(now))
    except sqlite3.Error as exc:
        log.warning("rl posterior store unreadable (%s): %s/%s serves nothing", type(exc).__name__, account_id,
                    variant)
        return None
    if row is None:
        return None
    sha, body, published_ns = row
    if posterior_sha(body) != sha:
        log.warning("rl posterior %s/%s: sha mismatch, not served", account_id, variant)
        return None
    try:
        post = Posterior.model_validate_json(body)
    except ValidationError:
        log.warning("rl posterior %s/%s: body is not a posterior, not served", account_id, variant)
        return None
    if post.account_id != account_id or post.variant_id != variant or post.sha != sha:
        log.warning("rl posterior %s/%s: body names %s/%s, not served", account_id, variant, post.account_id,
                    post.variant_id)
        return None
    if now is not None and _ns(now) - published_ns > STALE_AFTER.value:
        return None
    return post


def kill_state(db: Database, account_id: str, variant: str) -> Literal["clear", "killed", "unread"]:
    """Card section 9 ("a missing or unreadable latch counts as a kill"; no latch ROW is not a kill): `killed` when a
    KR1-KR3 kill is latched for (account, variant), `unread` when the latch store cannot be read (the engine refuses
    `rl_gate:kill_unread`, never sends), `clear` otherwise."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT 1 FROM rl_kill_latch WHERE account_id = ? AND variant_id = ? LIMIT 1",
                               (account_id, variant)).fetchone()
    except sqlite3.Error as exc:
        log.warning("rl kill latch unreadable (%s): %s/%s counted as killed", type(exc).__name__, account_id, variant)
        return "unread"
    return "clear" if row is None else "killed"


def account_kill_state(db: Database, account_id: str) -> Literal["clear", "killed", "unread"]:
    """Trading-safety L5 (slice A review): a kill latched for ANY variant on the account refuses rl-v1 there until a
    signed amendment clears it; unreadable is `unread`."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT 1 FROM rl_kill_latch WHERE account_id = ? LIMIT 1", (account_id,)).fetchone()
    except sqlite3.Error as exc:
        log.warning("rl kill latch unreadable (%s): %s counted as killed", type(exc).__name__, account_id)
        return "unread"
    return "clear" if row is None else "killed"


def killed(db: Database, account_id: str, variant: str) -> bool:
    """Card section 9: True when a kill is latched for (account, variant), or when the latch cannot be read."""
    return kill_state(db, account_id, variant) != "clear"


def latch_kill(db: Database, account_id: str, variant: str, rule: Literal["KR1", "KR2", "KR3"], detail: str, *,
               now: pd.Timestamp) -> None:
    """Card section 9: "A tripped kill is latched per (account, variant) in SQLite before the next decision". Append
    only (a second trip of the same rule keeps the first row); cleared only by a new card or a signed amendment.
    Raises when the store cannot be written (the caller fails closed)."""
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO rl_kill_latch (account_id, variant_id, rule, latched_ns, detail) "
                     "VALUES (?, ?, ?, ?, ?)", (account_id, variant, rule, _ns(now), detail))
