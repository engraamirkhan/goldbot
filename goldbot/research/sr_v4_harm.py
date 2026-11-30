"""sr-v4 H-v0 harm watch (Phase B; card docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md §6 "Harm and
rollback test", §8 K2, rev 7 item (9); the signed Phase B brief's operational spec).

The question: does v0's gate on (icm-probe, RBR15) reject winners? Per forward candidate,
    d = (keep_v0 - 1) * clip(net, ±CLIP_R)
(0 when v0 keeps it, minus its r2 replay net R when v0 drops it), so E[d] < 0 is harm against take-all.

Rows (one per arm x decision bar, the first candidate id, as `self_retrain.watch_served`, quant N4 on #536): every
forward RBR15 candidate decided at or after v0's activation, taken or not, with a non-void r2 replay label (rev 7
item (4)). keep_v0 is the RECORDED decision (ĝ - cost(x) > 0 on the cost inputs recorded at the decision, rev 7 item
(8)); a candidate the live gate failed closed on is scored offline from its decision-time snapshot (§6 R5 (i): the
evidence never depends on whether serving was available) and, when its cost was not recorded, its cost is recomputed
and the row is FLAGGED `recomputed`. A candidate with no vector is counted (`no_vector`), never imputed. A
quarantined or void candidate is counted and left out.

Days: X_t = D_t / (CLIP_R * n_t), D_t the day's sum of d, n_t its rows (n_t = 0: no step). A session day enters only
once every one of its candidates is resolved (labelled, void, quarantined or no-vector), and days enter in order: an
unresolved day holds every later one (`waiting`).

The test (Waudby-Smith & Ramdas 2024, JRSS-B 86(1), predictable plug-in empirical Bernstein; Howard et al. 2021,
Ann. Statist. 49(2)), one-sided at ALPHA, betting on harm with xi_s = -X_s in [-1, 1]:
    M_t = prod_{s<=t} exp(lambda_s xi_s - psi_E(lambda_s) (xi_s - mu_{s-1})^2),   psi_E(l) = -log(1 - l) - l,
    lambda_s = min(sqrt(2 log(1/ALPHA) / (sigma2_{s-1} s log(1 + s))), LAMBDA_CAP),
    mu_s = min(0, (MU0 + sum_{i<=s} xi_i) / (s + 1)),  sigma2_s = (SIGMA2_0 + sum_{i<=s} (xi_i - mu_i)^2) / (s + 1).
Validity: under H0 (E[xi_s | past] <= 0) M is a nonnegative supermartingale because xi_s - mu_{s-1} >= -1 (xi >= -1,
mu <= 0) and lambda in [0, 1) (Fan et al. 2015 inequality exp(l y - psi_E(l) y^2) <= 1 + l y for y >= -1), then
exp(l (mu - m)) (1 + l (m - mu)) <= 1. Hence P(sup_t M_t >= 1/ALPHA) <= ALPHA (Ville). The clip of mu at 0 is that
validity condition on [-1, 1] data, not a tuning knob. MU0 = 0 (the null boundary) and SIGMA2_0 = 1 (the [-1, 1]
analogue of WSR's 1/4 on [0, 1]); after the first day the cap binds at any realistic variance.

Fire: M_t >= FIRE (= 1/ALPHA = 20) -> one row in aux.db `sr_v4_gate_suspended` (account, arm, model_version, reason,
trigger, written_ns), INSERT OR IGNORE, the schema shared with goldbot/engine/sr_v4_inputs.py (keep it identical). Any
row for (account, arm) makes the gate refuse; it is cleared only by a manual config change and restart. v0 is never
demoted and `self_retrain_models` is never written: v0 keeps scoring for the record (K2).

State: one append-only row per entered day in `sr_v4_harm_days` (the whole martingale state after that day), so a
restart resumes from the last row and never re-enters a day. H-child is not built here: only v0 serves in Phase B.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from goldbot.db.connection import Database, now_ns

ACCOUNT = "icm-probe"                 # SR_V4_GATED = {("icm-probe", "RBR15")} (Phase B brief, Option A)
ARM = "RBR15"
BROKER = "icm"
SPEC = "sr-v4"
REPLAY_VERSION = "r2"
CLIP_R = 10.0                         # rows clipped to ±10 R; X_t = D_t / (10 n_t) in [-1, 1]
ALPHA = 0.05
FIRE = 1.0 / ALPHA                    # M_t >= 20
LAMBDA_CAP = 0.5
MU0 = 0.0
SIGMA2_0 = 1.0
REASON = "H-v0 harm: v0 rejects winners against take-all (card §6, K2)"

SUSPENDED_DDL = """CREATE TABLE IF NOT EXISTS sr_v4_gate_suspended (
       account TEXT NOT NULL,
       arm TEXT NOT NULL,
       model_version TEXT NOT NULL,
       reason TEXT NOT NULL,
       trigger TEXT NOT NULL,
       written_ns INTEGER NOT NULL
   )"""
DAYS_DDL = """CREATE TABLE IF NOT EXISTS sr_v4_harm_days (
       account TEXT NOT NULL,
       arm TEXT NOT NULL,
       model_version TEXT NOT NULL,
       session_day TEXT NOT NULL,
       t INTEGER NOT NULL,
       n INTEGER NOT NULL,
       d_sum REAL NOT NULL,
       x REAL NOT NULL,
       lam REAL NOT NULL,
       log_m REAL NOT NULL,
       sum_xi REAL NOT NULL,
       sum_sq REAL NOT NULL,
       mu REAL NOT NULL,
       sigma2 REAL NOT NULL,
       n_total INTEGER NOT NULL,
       n_recomputed INTEGER NOT NULL,
       n_no_vector INTEGER NOT NULL,
       n_excluded INTEGER NOT NULL,
       fired INTEGER NOT NULL CHECK (fired IN (0, 1)),
       written_ns INTEGER NOT NULL,
       PRIMARY KEY (account, arm, model_version, session_day)
   ) STRICT"""
APPEND_ONLY = tuple(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
                        BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
                    for t in ("sr_v4_harm_days",) for op in ("UPDATE", "DELETE"))


# ---------------------------------------------------------------------------------------------- the e-process
def psi_e(lam: float | np.ndarray) -> Any:
    return -np.log1p(-np.asarray(lam)) - np.asarray(lam)


@dataclass(frozen=True)
class State:
    """The martingale after `t` entered days. `log_m` = log M_t; `mu`, `sigma2` are the predictable plug-ins for day
    t + 1; `fired` latches (the suspension row is written once)."""
    t: int = 0
    log_m: float = 0.0
    sum_xi: float = 0.0
    sum_sq: float = 0.0
    mu: float = MU0
    sigma2: float = SIGMA2_0
    n_total: int = 0
    fired: bool = False
    last_day: str | None = None

    @property
    def m(self) -> float:
        return math.exp(min(self.log_m, 700.0))


def lam_of(sigma2_prev: float, s: int, alpha: float = ALPHA, cap: float = LAMBDA_CAP) -> float:
    """The brief's lambda_s for day s >= 1 from sigma2_{s-1}."""
    return float(min(math.sqrt(2.0 * math.log(1.0 / alpha) / (sigma2_prev * s * math.log1p(s))), cap))


def step(st: State, x: float, n: int, day: str | None = None) -> tuple[State, float]:
    """Enter one day with X_t = x in [-1, 1] from n >= 1 rows. Returns the new state and the day's lambda."""
    if not (n >= 1 and math.isfinite(x) and -1.0 - 1e-12 <= x <= 1.0 + 1e-12):
        raise ValueError(f"harm watch: a day needs n >= 1 and X in [-1, 1], got n={n}, X={x}")
    xi = -min(max(x, -1.0), 1.0)
    s = st.t + 1
    lam = lam_of(st.sigma2, s)
    log_m = st.log_m + lam * xi - float(psi_e(lam)) * (xi - st.mu) ** 2
    sum_xi = st.sum_xi + xi
    mu = min(0.0, (MU0 + sum_xi) / (s + 1))
    sum_sq = st.sum_sq + (xi - mu) ** 2
    sigma2 = (SIGMA2_0 + sum_sq) / (s + 1)
    fired = st.fired or log_m >= math.log(FIRE)
    return State(t=s, log_m=log_m, sum_xi=sum_xi, sum_sq=sum_sq, mu=mu, sigma2=sigma2, n_total=st.n_total + n,
                 fired=fired, last_day=day), lam


def run_days(x: np.ndarray, n: np.ndarray, *, fire: float = FIRE, alpha: float = ALPHA,
             cap: float = LAMBDA_CAP) -> tuple[np.ndarray, np.ndarray]:
    """The same e-process vectorised over replications: x, n are (reps, days) (n = 0: no step). Returns, per rep,
    whether it fired and the cumulative candidate count at the first firing (n_at_fire; -1 when it never fired).
    Bit-for-bit the arithmetic of `step` (tested)."""
    x = np.asarray(x, dtype=float)
    n = np.asarray(n, dtype=int)
    reps, days = x.shape
    t = np.zeros(reps)
    log_m = np.zeros(reps)
    sum_xi = np.zeros(reps)
    sum_sq = np.zeros(reps)
    mu = np.full(reps, MU0)
    sigma2 = np.full(reps, SIGMA2_0)
    cum = np.zeros(reps, dtype=int)
    at = np.full(reps, -1, dtype=int)
    thr = math.log(fire)
    c = math.log(1.0 / alpha)
    for j in range(days):
        on = n[:, j] > 0
        if not on.any():
            continue
        xi = -np.clip(x[:, j], -1.0, 1.0)
        s = t + 1.0
        lam = np.minimum(np.sqrt(2.0 * c / (sigma2 * s * np.log1p(s))), cap)
        new_log_m = log_m + lam * xi - psi_e(lam) * (xi - mu) ** 2
        new_sum_xi = sum_xi + xi
        new_mu = np.minimum(0.0, (MU0 + new_sum_xi) / (s + 1.0))
        new_sum_sq = sum_sq + (xi - new_mu) ** 2
        new_sigma2 = (SIGMA2_0 + new_sum_sq) / (s + 1.0)
        log_m = np.where(on, new_log_m, log_m)
        sum_xi = np.where(on, new_sum_xi, sum_xi)
        mu = np.where(on, new_mu, mu)
        sum_sq = np.where(on, new_sum_sq, sum_sq)
        sigma2 = np.where(on, new_sigma2, sigma2)
        t = np.where(on, s, t)
        cum = cum + n[:, j]
        hit = on & (at < 0) & (log_m >= thr)
        at = np.where(hit, cum, at)
    return at >= 0, at


# ---------------------------------------------------------------------------------------------- rows -> days
@dataclass(frozen=True)
class Row:
    """One forward candidate (one per arm x decision bar). `keep`: v0's decision (None: no vector, counted, never
    imputed). `net_r`: the r2 replay net R (None: not resolved yet). `excluded`: void or quarantined (resolved, left
    out). `recomputed`: keep came from a recomputed cost, not the recorded one (flagged)."""
    candidate_id: str
    session_day: str
    decision_ns: int
    keep: bool | None
    net_r: float | None
    excluded: bool = False
    recomputed: bool = False

    @property
    def resolved(self) -> bool:
        return self.excluded or self.keep is None or self.net_r is not None


def d_value(keep: bool, net_r: float) -> float:
    """d = (keep_v0 - 1) * clip(net, ±CLIP_R)."""
    return (float(keep) - 1.0) * min(max(float(net_r), -CLIP_R), CLIP_R)


@dataclass(frozen=True)
class Day:
    session_day: str
    n: int
    d_sum: float
    n_recomputed: int
    n_no_vector: int
    n_excluded: int

    @property
    def x(self) -> float:
        return self.d_sum / (CLIP_R * self.n) if self.n else 0.0


@dataclass
class Ready:
    days: list[Day] = field(default_factory=list)
    waiting: str | None = None           # the first session day still holding unresolved candidates
    n_unresolved: int = 0


def ready_days(rows: Iterable[Row], *, after: str | None, before: str) -> Ready:
    """The session days in (after, before) whose candidates are all resolved, in order, up to the first unresolved
    day (which holds every later one). `before` is the current session day (still open: never entered)."""
    by: dict[str, list[Row]] = {}
    for r in rows:
        if (after is None or r.session_day > after) and r.session_day < before:
            by.setdefault(r.session_day, []).append(r)
    out = Ready()
    for day in sorted(by):
        rs = by[day]
        pending = [r for r in rs if not r.resolved]
        if pending:
            out.waiting, out.n_unresolved = day, len(pending)
            break
        used = [r for r in rs if not r.excluded and r.keep is not None and r.net_r is not None]
        out.days.append(Day(session_day=day, n=len(used),
                            d_sum=float(sum(d_value(bool(r.keep), r.net_r or 0.0) for r in used)),
                            n_recomputed=sum(r.recomputed for r in used),
                            n_no_vector=sum(r.keep is None and not r.excluded for r in rs),
                            n_excluded=sum(r.excluded for r in rs)))
    return out


# ---------------------------------------------------------------------------------------------- aux.db
def ensure_tables(db: Database) -> None:
    with db.write() as conn:
        conn.execute(SUSPENDED_DDL)
        conn.execute(DAYS_DDL)
        for s in APPEND_ONLY:
            conn.execute(s)


def load_state(db: Database, account: str, arm: str, model_version: str) -> State:
    """The state after the last entered day (a fresh State when none): a restart resumes exactly here."""
    with db.connection() as conn:
        r = conn.execute("SELECT t, log_m, sum_xi, sum_sq, mu, sigma2, n_total, fired, session_day "
                         "FROM sr_v4_harm_days WHERE account = ? AND arm = ? AND model_version = ? "
                         "ORDER BY t DESC LIMIT 1", (account, arm, model_version)).fetchone()
    if r is None:
        return State()
    return State(t=int(r[0]), log_m=float(r[1]), sum_xi=float(r[2]), sum_sq=float(r[3]), mu=float(r[4]),
                 sigma2=float(r[5]), n_total=int(r[6]), fired=bool(r[7]), last_day=str(r[8]))


def suspended(db: Database, account: str, arm: str) -> bool:
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM sr_v4_gate_suspended WHERE account = ? AND arm = ? LIMIT 1",
                            (account, arm)).fetchone() is not None


def advance(db: Database, rows: Sequence[Row], *, account: str, arm: str, model_version: str,
            today: str) -> dict[str, Any]:
    """Enter every ready day after the persisted state, each day and (on the first M_t >= 20) the suspension row in
    ONE transaction, so a crash leaves either both or neither. Never demotes, never touches self_retrain_models."""
    ensure_tables(db)
    st = load_state(db, account, arm, model_version)
    ready = ready_days(rows, after=st.last_day, before=today)
    entered = []
    for day in ready.days:
        was = st.fired
        lam = 0.0
        if day.n:
            st, lam = step(st, day.x, day.n, day.session_day)
        else:                                       # a day of excluded / no-vector rows only: logged, no step
            st = replace(st, last_day=day.session_day)
        trig = None
        if st.fired and not was:
            trig = json.dumps({"session_day": day.session_day, "t": st.t, "M": st.m, "n_total": st.n_total,
                               "alpha": ALPHA, "fire": FIRE}, sort_keys=True)
        with db.write() as conn:
            conn.execute("INSERT INTO sr_v4_harm_days (account, arm, model_version, session_day, t, n, d_sum, x, lam, "
                         "log_m, sum_xi, sum_sq, mu, sigma2, n_total, n_recomputed, n_no_vector, n_excluded, fired, "
                         "written_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (account, arm, model_version, day.session_day, st.t, day.n, day.d_sum, day.x, lam, st.log_m,
                          st.sum_xi, st.sum_sq, st.mu, st.sigma2, st.n_total, day.n_recomputed, day.n_no_vector,
                          day.n_excluded, int(st.fired), now_ns()))
            if trig is not None:
                conn.execute("INSERT OR IGNORE INTO sr_v4_gate_suspended (account, arm, model_version, reason, trigger, "
                             "written_ns) VALUES (?, ?, ?, ?, ?, ?)",
                             (account, arm, model_version, REASON, trig, now_ns()))
        entered.append(day.session_day)
    return {"account": account, "arm": arm, "model_version": model_version, "entered": entered,
            "t": st.t, "M": st.m, "n_total": st.n_total, "fired": st.fired,
            "waiting": ready.waiting, "n_unresolved": ready.n_unresolved,
            "n_recomputed": sum(d.n_recomputed for d in ready.days),
            "n_no_vector": sum(d.n_no_vector for d in ready.days),
            "suspended": suspended(db, account, arm)}


# ---------------------------------------------------------------------------------------------- reading the candidates
KeepOf = Callable[[Mapping[str, Any]], "tuple[bool | None, bool]"]


def v0_version(db: Database, *, broker: str = BROKER, arm: str = ARM) -> tuple[str, int] | None:
    """v0's model_version and activation_ns: the sr-v4 row of (broker, arm) (Phase B serves v0 only)."""
    with db.connection() as conn:
        r = conn.execute("SELECT model_version, activation_ns FROM self_retrain_models WHERE broker = ? AND arm_id = ? "
                         "AND spec_version = ? ORDER BY activation_ns, model_version LIMIT 1",
                         (broker, arm, SPEC)).fetchone()
    return None if r is None else (str(r[0]), int(r[1]))


def _columns(conn: Any, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}


def recorded_keep(rec: Mapping[str, Any]) -> tuple[bool | None, bool]:
    """keep_v0 from the scored-candidate record (rev 7 (8)): `keep` as recorded, else ĝ - cost_x > 0 on the recorded
    numbers. (None, False) when nothing was recorded (the caller then scores offline, flagged)."""
    k = rec.get("keep")
    if k is not None:
        return bool(k), False
    g, c = rec.get("ghat"), rec.get("cost_x")
    if g is not None and c is not None and math.isfinite(float(g)) and math.isfinite(float(c)):
        m = float(g) - float(c)
        return m > 0.0, False
    return None, False


def read_rows(db: Database, *, arm: str, model_version: str, activation_ns: int,
              offline: KeepOf | None = None) -> list[Row]:
    """Every forward candidate of `arm` decided at or after v0's activation, on any account of the host, one per
    decision bar (the first by candidate id), with v0's keep and the r2 label. keep: the recorded one
    (`exploration_model_scores` of v0, the columns keep / ghat / cost_x when the cost-inputs lane recorded them);
    otherwise `offline(candidate)` -> (keep, recomputed) from the decision-time snapshot; None = no vector (counted,
    never imputed)."""
    with db.connection() as conn:
        cols = _columns(conn, "exploration_model_scores")
        extra = [c for c in ("keep", "ghat", "cost_x") if c in cols]
        sel = ", ".join(f"s.{c}" for c in extra) or "NULL"
        got = conn.execute(
            f"SELECT o.candidate_id, o.session_day, o.decision_ns, o.quarantine, o.features, o.side, "
            f"r.sim_r, v.candidate_id, s.candidate_id, {sel} FROM ("
            "  SELECT *, ROW_NUMBER() OVER (PARTITION BY decision_ns ORDER BY candidate_id) AS k "
            "  FROM exploration_obs WHERE arm_id = ? AND decision_ns >= ?) o "
            "LEFT JOIN exploration_replay r ON r.candidate_id = o.candidate_id AND r.replay_version = ? "
            "LEFT JOIN exploration_label_void v ON v.candidate_id = o.candidate_id AND v.replay_version = ? "
            "LEFT JOIN exploration_model_scores s ON s.candidate_id = o.candidate_id AND s.model_version = ? "
            "WHERE o.k = 1 ORDER BY o.decision_ns",
            (arm, activation_ns, REPLAY_VERSION, REPLAY_VERSION, model_version)).fetchall()
    out = []
    for g in got:
        cid, day, dec, quar, feats, side, sim_r, void, scored = g[:9]
        rec = dict(zip(extra, g[9:9 + len(extra)], strict=True))
        keep, recomputed = recorded_keep(rec) if scored is not None else (None, False)
        if keep is None and offline is not None:
            keep, recomputed = offline({"candidate_id": cid, "decision_ns": dec, "features": feats, "side": side,
                                        **rec})
            recomputed = recomputed or keep is not None
        out.append(Row(candidate_id=str(cid), session_day=str(day), decision_ns=int(dec), keep=keep,
                       net_r=None if sim_r is None else float(sim_r),
                       excluded=quar is not None or void is not None, recomputed=bool(recomputed)))
    return out


def run(db: Database, *, today: str, account: str = ACCOUNT, arm: str = ARM, broker: str = BROKER,
        offline: KeepOf | None = None) -> dict[str, Any]:
    """The daily job's body: v0 of (broker, arm), its forward rows, every ready day entered. Nothing without v0."""
    v = v0_version(db, broker=broker, arm=arm)
    if v is None:
        return {"account": account, "arm": arm, "status": "no_v0"}
    version, activation_ns = v
    rows = read_rows(db, arm=arm, model_version=version, activation_ns=activation_ns, offline=offline)
    return advance(db, rows, account=account, arm=arm, model_version=version, today=today) | {"status": "ok"}


# ---------------------------------------------------------------------------------------------- simulations (tests)
SIM_SEED = 20261129
SIM_DAYS = 750
SIM_RATE = 5.0                        # Poisson candidates per day
SIM_BLOCK = 5.0                       # stationary bootstrap mean block length (rows)
SIM_DEFF = 1.3
# the synthetic stand-in for RBR15's centred OOF d (fit-1130), a loser/winner mixture matched in mean 0, variance,
# skew and kurtosis (0.94, -2.93, 15.7 on the real rows; this recipe gives 0.93, -3.1, 15.2): the real d values are
# trade outcomes of a gold arm (market-derived, ADR 0048), so they stay local and only these 5 numbers are pinned
SYNTH = {"p_win": 0.2204, "loss_mean": 0.7148, "loss_sd": 0.3053, "win_shape": 0.6746, "win_scale": 1.5073}


def synthetic_d(n: int, rng: np.random.Generator) -> np.ndarray:
    """n centred d values from SYNTH (losers ~ N, winners ~ -Gamma; d = -net when v0 drops), clipped ±CLIP_R."""
    win = rng.random(n) < SYNTH["p_win"]
    v = np.where(win, -rng.gamma(SYNTH["win_shape"], SYNTH["win_scale"], n),
                 SYNTH["loss_mean"] + SYNTH["loss_sd"] * rng.standard_normal(n))
    v = np.clip(v, -CLIP_R, CLIP_R)
    return v - v.mean()


def _stationary_idx(rng: np.random.Generator, reps: int, length: int, size: int, block: float) -> np.ndarray:
    starts = rng.random((reps, length)) < 1.0 / block
    starts[:, 0] = True
    new = rng.integers(0, size, (reps, length))
    pos = np.arange(length)
    last = np.maximum.accumulate(np.where(starts, pos, 0), axis=1)
    return (np.take_along_axis(new, last, axis=1) + (pos - last)) % size


def simulate(kind: str, *, reps: int, delta: float = 0.0, source: np.ndarray | None = None, days: int = SIM_DAYS,
             rate: float = SIM_RATE, deff: float | None = None, t3_sd: float = 1.2, seed: int = SIM_SEED,
             chunk: int = 1000) -> dict[str, np.ndarray]:
    """Replications of the watch on `days` days with n_t ~ Poisson(rate): kind "boot" = stationary block bootstrap
    (mean block SIM_BLOCK) of the centred `source` d; "t3" = Student t3 scaled to sd t3_sd. delta (R) is added to every
    row (an injected harm when < 0), then rows clip at ±CLIP_R. deff: a day random effect with intra-day correlation
    rho = (deff - 1) / (rate - 1) on top. Returns fired (bool) and n_at_fire (candidates at the first firing, -1)."""
    rng = np.random.default_rng(seed)
    fired, at = [], []
    sd = 1.0
    if kind == "boot":
        if source is None:
            raise ValueError("boot needs a source")
        src = np.asarray(source, dtype=float)
        src = src - src.mean()
        sd = float(src.std())
    rho = 0.0 if deff is None else (deff - 1.0) / (rate - 1.0)
    for lo in range(0, reps, chunk):
        r = min(chunk, reps - lo)
        n = rng.poisson(rate, (r, days))
        total = n.sum(axis=1)
        length = int(total.max())
        if kind == "boot":
            v = src[_stationary_idx(rng, r, length, len(src), SIM_BLOCK)]
        elif kind == "t3":
            v = rng.standard_t(3, (r, length)) * (t3_sd / math.sqrt(3.0))
            sd = t3_sd
        else:
            raise ValueError(kind)
        if rho:
            u = rng.standard_normal((r, days))
            ends = np.cumsum(n, axis=1)           # a row's day: the count of day ends at or before it
            day_of = np.stack([np.searchsorted(ends[i], np.arange(length), side="right") for i in range(r)])
            day_of = np.minimum(day_of, days - 1)
            v = math.sqrt(1.0 - rho) * v + math.sqrt(rho) * sd * np.take_along_axis(u, day_of, axis=1)
        v = np.clip(v + delta, -CLIP_R, CLIP_R)
        c = np.concatenate([np.zeros((r, 1)), np.cumsum(v, axis=1)], axis=1)
        ends = np.cumsum(n, axis=1)
        d_sum = np.diff(np.concatenate([np.zeros((r, 1)), np.take_along_axis(c, ends, axis=1)], axis=1), axis=1)
        x = np.where(n > 0, d_sum / (CLIP_R * np.maximum(n, 1)), 0.0)
        f, a = run_days(x, n)
        fired.append(f)
        at.append(a)
    return {"fired": np.concatenate(fired), "n_at_fire": np.concatenate(at)}


def clopper_pearson_upper(k: int, n: int, level: float = 0.95) -> float:
    """The one-sided-at-(1+level)/2 (two-sided 95 %) Clopper-Pearson upper bound of k/n."""
    from scipy.stats import beta
    return 1.0 if k >= n else float(beta.ppf(1.0 - (1.0 - level) / 2.0, k + 1, n - k))


__all__ = ["ACCOUNT", "ALPHA", "ARM", "CLIP_R", "Day", "FIRE", "LAMBDA_CAP", "Ready", "Row", "State", "advance",
           "d_value", "ensure_tables", "lam_of", "load_state", "psi_e", "read_rows", "ready_days", "recorded_keep",
           "run", "run_days", "simulate", "synthetic_d", "clopper_pearson_upper", "step", "suspended", "v0_version"]
