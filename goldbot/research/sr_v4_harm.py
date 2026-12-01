"""sr-v4 H-v0 harm watch (Phase B; card docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md §6 "Harm and
rollback test", §8 K2, rev 8 item (9), which supersedes the daily form of rev 7 item (9)).

The question: does v0's gate on (icm-probe, RBR15) reject winners? Per forward candidate,
    d = (keep_v0 - 1) * clip(net, ±CLIP_R)
(0 when v0 keeps it, minus its r2 replay net R when v0 drops it), so E[d] < 0 is harm against take-all.

Rows (one per arm x decision bar, the first candidate id, as `self_retrain.watch_served`, quant N4 on #536): every
forward RBR15 candidate decided at or after v0's activation, taken or not, with a non-void r2 replay label (rev 7
item (4)). keep_v0 is the RECORDED decision (ĝ - cost(x) > 0 on the cost inputs recorded at the decision, rev 7 item
(8)); a stale row whose ĝ and cost(x) were both recorded is v0's own decision on them (`recorded_keep`). A candidate
the live gate failed closed on before pricing it, or one dropped before the gate (no decision row), is scored offline
(`OfflineScorer`, wired by the job) from its decision-time vector (§6 R5 (i): the evidence never depends on whether
serving was available) with its cost recomputed ONLY from inputs available at its decision (the gate's own readers:
the slip row of its session day computed at or before it, DTB3 as of it, the last 1m quote visible at it, the serving
params written by then); such a row is FLAGGED `recomputed`. Its ĝ comes, in this order, from the vector stored on
the candidate, its pit-'written' nightly snapshot, or the engine's own decision-time score of v0's model version
(`exploration_model_scores`, ĝ = `sr_v4.gross_from_score`; prereg rev 9 implementation note 2, quant F2 12-01: "when no
written snapshot or obs vector exists, the offline scorer uses the engine's own decision-time score for v0's model
version"). A missing input is never imputed: none of the three -> counted `n_no_vector`, a vector but a missing cost input -> `n_no_cost`. Fail-closed rows (outcome stale) are also counted
`n_stale` (quant R1). A quarantined or void candidate is counted and left out; so is one still unlabelled
UNRESOLVED_TIMEOUT_DAYS session days after its horizon (`n_timeout`, reason `unresolved_timeout`, code review M1: one
label the labeller can never produce, a 1m feed gap, would otherwise hold every later day forever).

Step unit = one candidate (rev 8). A session day enters only once every one of its candidates is resolved
(labelled, void, quarantined or no-vector), days enter in order (an unresolved day holds every later one,
`waiting`), and a day's rows enter atomically, one step each, in (decision_utc, candidate_id) order.

The test (Waudby-Smith & Ramdas 2024, JRSS-B 86(1), predictable plug-in empirical Bernstein; Howard et al. 2021,
Ann. Statist. 49(2)), one-sided at ALPHA, betting on harm. Per row s: X_s = d_s / CLIP_R in [-1, 1], xi_s = -X_s,
    M_s = prod_{i<=s} exp(lambda_i xi_i - psi_E(lambda_i) (xi_i - mu_{i-1})^2),   psi_E(l) = -log(1 - l) - l,
    lambda_s = min(sqrt(2 log(1/ALPHA) / (sigma2_{s-1} s log(1 + s))), LAMBDA_CAP),
    mu_s = min(0, sum_{i<=s} xi_i / (s + 1)),  sigma2_s = (1 + sum_{i<=s} (xi_i - mu_i)^2) / (s + 1).
H0 is the conditional null E[xi_s | earlier rows] <= 0. Under it, xi_s - mu_{s-1} >= -1 (xi >= -1, mu <= 0) and
lambda in [0, 1) make M a nonnegative supermartingale (Fan et al. 2015: exp(l y - psi_E(l) y^2) <= 1 + l y for
y >= -1; then exp(l (mu - m)) (1 + l (m - mu)) <= 1). The clip of mu at 0 is that condition on [-1, 1] data.

Rev 9: a session-day random effect breaks the per-row conditional null inside a day, so Ville's inequality is NOT
claimed. The fire threshold FIRE_THRESHOLD (c*) is the smallest of {20, 25, 30, 40} whose acceptance sims pass every
cell (sim log sha256 in SIM_LOG_SHA256), and the false-alarm rate is claimed <= 0.05 only inside the simulated
envelope: day ICC <= 0.075 at Poisson 5/day, ICC <= 0.03 at Poisson <= 22/day. Envelope guard: when the trailing
ENVELOPE_DAYS entered session days average more than ENVELOPE_RATE candidates a day, the watch writes one
`harm_watch_out_of_envelope` row per breach episode (health `sr_v4_harm` WARNs, the program-director's alert path),
keeps scoring and does not suspend on that alone; the FA claim is void for rows entered during a breach. The rate is
over ENTERED days (days with >= 1 candidate), so it can only overstate the true session-day rate.

Fire: M_s >= FIRE_THRESHOLD after any row -> one row in aux.db `sr_v4_gate_suspended` (account, arm,
model_version, reason, trigger, written_ns), written through the gate's own `sr_v4_inputs.suspend` (one table, one
writer path). The suspension follows the day's commit; a crash between the two is repaired on the next run (the
persisted day says fired, no suspension row exists: it is written then), so a firing is never lost. Any row for (account, arm) makes the gate refuse; it is cleared only by a manual config change and
restart. v0 is never demoted and `self_retrain_models` is never written: v0 keeps scoring for the record (K2).

State: one append-only row per entered day in `sr_v4_harm_days` (the martingale state after the day's last row, and
the max log M over its rows), the day row and any suspension written in ONE transaction, so a restart resumes from
the last row and never counts a row twice. H-child is not built here: only v0 serves in Phase B.

Re-record (quant F2 condition 2, prereg rev 9 implementation note 2): `rerecord` enters ONE already recorded session
day again through `advance`'s own day entry (`_enter`) on the current reader, once per day and only with a reason. It
is refused unless the day is the latest recorded day of (account, arm, model), the state stored before it is the
state the old row was entered from, the old row neither fired nor was out of the envelope, and the day is ready under
the current reader. Everything stays append-only: the new row goes to `sr_v4_harm_days_rerecorded`, the audit (reason,
old row, new row, time) to `sr_v4_harm_supersede`, both in one transaction, and every reader reads the view
`sr_v4_harm_days_current` (a superseded row hidden, its re-record shown once). Nothing is updated or deleted. Run by
`python -m goldbot.research.sr_v4_harm rerecord ...` under the job's own lock (a one-off, quant-signed tool).
"""
from __future__ import annotations

import json
import logging
import math
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from goldbot.db.connection import Database, now_ns

log = logging.getLogger("goldbot.sr_v4_harm")

ACCOUNT = "icm-probe"                 # SR_V4_GATED = {("icm-probe", "RBR15")} (Phase B brief, Option A)
ARM = "RBR15"
BROKER = "icm"
SPEC = "sr-v4"
REPLAY_VERSION = "r2"
CLIP_R = 10.0                         # rows clipped to ±10 R; X_s = d_s / 10 in [-1, 1]
ALPHA = 0.05
FIRE_THRESHOLD = 25.0                 # c* (rev 9): smallest of {20, 25, 30, 40} passing all 9 sim cells (20 fails)
FIRE = FIRE_THRESHOLD
SIM_LOG_SHA256 = "f47e3e1961f938b989e15e21c8c397d5f2d63d69a008e399f982962defbb2ca7"   # full-10k-rev9.txt
ENVELOPE_RATE = 22.0                  # candidates per session day, trailing mean
ENVELOPE_DAYS = 20
LAMBDA_CAP = 0.5
MU0 = 0.0
SIGMA2_0 = 1.0
REASON = "H-v0 harm: v0 rejects winners against take-all (card §6, K2)"
UNRESOLVED_TIMEOUT_DAYS = 3           # code review M1: unlabelled this many session days after its horizon -> void
COST_MODEL = "cost_model"             # quant r2 F3: the gate's stale reason when its DecisionCost priors are not the fit's
VOID_TIMEOUT = "unresolved_timeout"

DAYS_TABLE = "sr_v4_harm_days"
RERECORDED = "sr_v4_harm_days_rerecorded"
SUPERSEDE = "sr_v4_harm_supersede"
CURRENT = "sr_v4_harm_days_current"           # what every reader reads: superseded rows out, their re-records in
DAYS_DDL = """CREATE TABLE IF NOT EXISTS sr_v4_harm_days (
       account TEXT NOT NULL,
       arm TEXT NOT NULL,
       model_version TEXT NOT NULL,
       session_day TEXT NOT NULL,
       t INTEGER NOT NULL,
       n INTEGER NOT NULL,
       n_rows INTEGER NOT NULL,
       d_sum REAL NOT NULL,
       lam_last REAL NOT NULL,
       log_m REAL NOT NULL,
       max_log_m REAL NOT NULL,
       sum_xi REAL NOT NULL,
       sum_sq REAL NOT NULL,
       mu REAL NOT NULL,
       sigma2 REAL NOT NULL,
       n_recomputed INTEGER NOT NULL,
       n_no_vector INTEGER NOT NULL,
       n_excluded INTEGER NOT NULL,
       n_stale INTEGER NOT NULL,
       n_no_cost INTEGER NOT NULL,
       n_timeout INTEGER NOT NULL,
       rate20 REAL NOT NULL,
       out_of_envelope INTEGER NOT NULL CHECK (out_of_envelope IN (0, 1)),
       fired INTEGER NOT NULL CHECK (fired IN (0, 1)),
       written_ns INTEGER NOT NULL,
       PRIMARY KEY (account, arm, model_version, session_day)
   ) STRICT"""
RERECORDED_DDL = DAYS_DDL.replace(DAYS_TABLE, RERECORDED, 1)
SUPERSEDE_DDL = """CREATE TABLE IF NOT EXISTS sr_v4_harm_supersede (
       account TEXT NOT NULL,
       arm TEXT NOT NULL,
       model_version TEXT NOT NULL,
       session_day TEXT NOT NULL,
       reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
       old_row TEXT NOT NULL CHECK (json_valid(old_row)),
       new_row TEXT NOT NULL CHECK (json_valid(new_row)),
       written_ns INTEGER NOT NULL,
       PRIMARY KEY (account, arm, model_version, session_day)
   ) STRICT"""
_KEY = ("x.account = s.account AND x.arm = s.arm AND x.model_version = s.model_version "
        "AND x.session_day = s.session_day")
CURRENT_DDL = (f"CREATE VIEW IF NOT EXISTS {CURRENT} AS "
               f"SELECT x.* FROM {DAYS_TABLE} x WHERE NOT EXISTS (SELECT 1 FROM {SUPERSEDE} s WHERE {_KEY}) "
               f"UNION ALL SELECT x.* FROM {RERECORDED} x WHERE EXISTS (SELECT 1 FROM {SUPERSEDE} s WHERE {_KEY})")
ENVELOPE_DDL = """CREATE TABLE IF NOT EXISTS harm_watch_out_of_envelope (
       account TEXT NOT NULL,
       arm TEXT NOT NULL,
       model_version TEXT NOT NULL,
       session_day TEXT NOT NULL,
       mean_rate REAL NOT NULL,
       window_days INTEGER NOT NULL,
       written_ns INTEGER NOT NULL,
       PRIMARY KEY (account, arm, model_version, session_day)
   ) STRICT"""
APPEND_ONLY = tuple(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
                        BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
                    for t in (DAYS_TABLE, "harm_watch_out_of_envelope", RERECORDED, SUPERSEDE)
                    for op in ("UPDATE", "DELETE"))
DAY_COLS = ("account", "arm", "model_version", "session_day", "t", "n", "n_rows", "d_sum", "lam_last", "log_m",
            "max_log_m", "sum_xi", "sum_sq", "mu", "sigma2", "n_recomputed", "n_no_vector", "n_excluded", "n_stale",
            "n_no_cost", "n_timeout", "rate20", "out_of_envelope", "fired", "written_ns")


# ---------------------------------------------------------------------------------------------- the e-process
def psi_e(lam: float | np.ndarray) -> Any:
    return -np.log1p(-np.asarray(lam)) - np.asarray(lam)


@dataclass(frozen=True)
class State:
    """The e-process after `t` rows. `log_m` = log M_t; `mu`, `sigma2` are the predictable plug-ins for row t + 1;
    `fired` latches (the suspension row is written once); `last_day` is the last entered session day."""
    t: int = 0
    log_m: float = 0.0
    sum_xi: float = 0.0
    sum_sq: float = 0.0
    mu: float = MU0
    sigma2: float = SIGMA2_0
    fired: bool = False
    last_day: str | None = None

    @property
    def m(self) -> float:
        return math.exp(min(self.log_m, 700.0))


def lam_of(sigma2_prev: float, s: int, alpha: float = ALPHA, cap: float = LAMBDA_CAP) -> float:
    """lambda_s for row s >= 1 from sigma2_{s-1}."""
    return float(min(math.sqrt(2.0 * math.log(1.0 / alpha) / (sigma2_prev * s * math.log1p(s))), cap))


def step(st: State, d: float) -> tuple[State, float]:
    """Enter one candidate's d (R; clipped to ±CLIP_R). Returns the new state and the row's lambda."""
    if not math.isfinite(d):
        raise ValueError(f"harm watch: d must be finite, got {d}")
    xi = -min(max(d, -CLIP_R), CLIP_R) / CLIP_R
    s = st.t + 1
    lam = lam_of(st.sigma2, s)
    log_m = st.log_m + lam * xi - float(psi_e(lam)) * (xi - st.mu) ** 2
    sum_xi = st.sum_xi + xi
    mu = min(0.0, (MU0 + sum_xi) / (s + 1))
    sum_sq = st.sum_sq + (xi - mu) ** 2
    sigma2 = (SIGMA2_0 + sum_sq) / (s + 1)
    fired = st.fired or log_m >= math.log(FIRE)
    return State(t=s, log_m=log_m, sum_xi=sum_xi, sum_sq=sum_sq, mu=mu, sigma2=sigma2, fired=fired,
                 last_day=st.last_day), lam


def run_paths(d: np.ndarray, length: np.ndarray | None = None, *, fires: Sequence[float] = (FIRE,),
              alpha: float = ALPHA, cap: float = LAMBDA_CAP) -> dict[str, np.ndarray]:
    """`step` vectorised over replications: d is (reps, L) of per-row d values (R), `length` the rows each rep uses
    (default L). Returns `at` (reps, len(fires)): the row count at which log M first reaches log c for each c in
    `fires` (-1: never), and `max_log_m` (reps,): the running max of log M (exact up to the largest c; a path stops
    once it crosses it). Every threshold reads the SAME path. The same arithmetic as `step` (tested)."""
    d = np.asarray(d, dtype=float)
    reps, L = d.shape
    length = np.full(reps, L) if length is None else np.asarray(length)
    log_m = np.zeros(reps)
    peak = np.zeros(reps)
    sum_xi = np.zeros(reps)
    sum_sq = np.zeros(reps)
    mu = np.full(reps, MU0)
    sigma2 = np.full(reps, SIGMA2_0)
    thr = np.log(np.asarray(fires, dtype=float))
    top = float(thr.max())
    at = np.full((reps, len(thr)), -1, dtype=int)
    c = math.log(1.0 / alpha)
    for j in range(L):
        on = (j < length) & (peak < top)             # a path that crossed the largest threshold stops
        if not on.any():
            break
        xi = -np.clip(d[:, j], -CLIP_R, CLIP_R) / CLIP_R
        s = j + 1.0
        lam = np.minimum(np.sqrt(2.0 * c / (sigma2 * s * math.log1p(s))), cap)
        log_m = np.where(on, log_m + lam * xi - psi_e(lam) * (xi - mu) ** 2, log_m)
        sum_xi = np.where(on, sum_xi + xi, sum_xi)
        mu = np.where(on, np.minimum(0.0, (MU0 + sum_xi) / (s + 1.0)), mu)
        sum_sq = np.where(on, sum_sq + (xi - mu) ** 2, sum_sq)
        sigma2 = np.where(on, (SIGMA2_0 + sum_sq) / (s + 1.0), sigma2)
        peak = np.maximum(peak, log_m)
        hit = on[:, None] & (at < 0) & (log_m[:, None] >= thr[None, :])
        at = np.where(hit, j + 1, at)
    return {"at": at, "max_log_m": peak}


def run_rows(d: np.ndarray, length: np.ndarray | None = None, *, fire: float = FIRE, alpha: float = ALPHA,
             cap: float = LAMBDA_CAP) -> tuple[np.ndarray, np.ndarray]:
    """`run_paths` at one threshold: (fired, row count at the first firing or -1)."""
    at = run_paths(d, length, fires=(fire,), alpha=alpha, cap=cap)["at"][:, 0]
    return at >= 0, at


# ---------------------------------------------------------------------------------------------- rows -> days
@dataclass(frozen=True)
class Row:
    """One forward candidate (one per arm x decision bar). `keep`: v0's decision (None: not scored, counted, never
    imputed; `missing` says why: "vector" or "cost"). `net_r`: the r2 replay net R (None: not resolved yet).
    `excluded`: void or quarantined (resolved, left out). `recomputed`: keep came from the offline scorer, not the
    recorded decision (flagged). `stale`: the live gate failed closed on it. `horizon_day`: the session day its
    horizon (decision + max hold) ends in, for the unresolved timeout."""
    candidate_id: str
    session_day: str
    decision_ns: int
    keep: bool | None
    net_r: float | None
    excluded: bool = False
    recomputed: bool = False
    stale: bool = False
    missing: str | None = None
    horizon_day: str | None = None

    @property
    def resolved(self) -> bool:
        return self.excluded or self.keep is None or self.net_r is not None


def session_days_between(a: str, b: str) -> int:
    """The trading (Mon-Fri) session days strictly after day `a` and before day `b`."""
    lo = np.datetime64(a, "D") + 1
    hi = np.datetime64(b, "D")
    return int(np.busday_count(lo, hi)) if hi > lo else 0


def timed_out(r: Row, before: str) -> bool:
    """Code review M1: still unlabelled UNRESOLVED_TIMEOUT_DAYS session days after its horizon's day (counted void,
    reason VOID_TIMEOUT, so its day enters)."""
    return (not r.resolved and r.horizon_day is not None
            and session_days_between(r.horizon_day, before) >= UNRESOLVED_TIMEOUT_DAYS)


def d_value(keep: bool, net_r: float) -> float:
    """d = (keep_v0 - 1) * clip(net, ±CLIP_R)."""
    return (float(keep) - 1.0) * min(max(float(net_r), -CLIP_R), CLIP_R)


@dataclass(frozen=True)
class Day:
    """A ready session day: its stepped rows as (decision_ns, candidate_id, d) in step order, and the counts."""
    session_day: str
    rows: tuple[tuple[int, str, float], ...]
    n_rows: int
    n_recomputed: int
    n_no_vector: int
    n_excluded: int
    n_stale: int = 0
    n_no_cost: int = 0
    n_timeout: int = 0

    @property
    def n(self) -> int:
        return len(self.rows)

    @property
    def d_sum(self) -> float:
        return float(sum(r[2] for r in self.rows))


@dataclass
class Ready:
    days: list[Day] = field(default_factory=list)
    waiting: str | None = None           # the first session day still holding unresolved candidates
    n_unresolved: int = 0


def ready_days(rows: Iterable[Row], *, after: str | None, before: str) -> Ready:
    """The session days in (after, before) whose candidates are all resolved, in order, up to the first unresolved
    day (which holds every later one). `before` is the current session day (still open: never entered). A candidate
    `timed_out` by `before` counts as void (n_excluded, n_timeout)."""
    by: dict[str, list[Row]] = {}
    for r in rows:
        if (after is None or r.session_day > after) and r.session_day < before:
            by.setdefault(r.session_day, []).append(r)
    out = Ready()
    for day in sorted(by):
        late = [r for r in by[day] if timed_out(r, before)]
        rs = [replace(r, excluded=True) if timed_out(r, before) else r for r in by[day]]
        pending = [r for r in rs if not r.resolved]
        if pending:
            out.waiting, out.n_unresolved = day, len(pending)
            break
        used = [r for r in rs if not r.excluded and r.keep is not None and r.net_r is not None]
        steps = sorted((r.decision_ns, r.candidate_id, d_value(bool(r.keep), r.net_r or 0.0)) for r in used)
        unscored = [r for r in rs if r.keep is None and not r.excluded]
        out.days.append(Day(session_day=day, rows=tuple(steps), n_rows=len(rs),
                            n_recomputed=sum(r.recomputed for r in used),
                            n_no_vector=sum(r.missing != "cost" for r in unscored),
                            n_excluded=sum(r.excluded for r in rs),
                            n_stale=sum(r.stale and not r.excluded for r in rs),
                            n_no_cost=sum(r.missing == "cost" for r in unscored),
                            n_timeout=len(late)))
    return out


# ---------------------------------------------------------------------------------------------- aux.db
def ensure_tables(db: Database) -> None:
    from goldbot.engine import sr_v4_inputs as I
    I.ensure_schema(db)                       # sr_v4_gate_suspended, sr_v4_gate_decisions, ... (the gate lane's DDL)
    with db.write() as conn:
        conn.execute(DAYS_DDL)
        conn.execute(ENVELOPE_DDL)
        conn.execute(RERECORDED_DDL)
        conn.execute(SUPERSEDE_DDL)
        conn.execute(CURRENT_DDL)
        for s in APPEND_ONLY:
            conn.execute(s)


def load_state(db: Database, account: str, arm: str, model_version: str, *, before: str | None = None) -> State:
    """The state after the last entered day (a fresh State when none), on the current reader: a restart resumes
    exactly here. `before`: the state stored before that session day instead."""
    with db.connection() as conn:
        r = conn.execute(f"SELECT t, log_m, sum_xi, sum_sq, mu, sigma2, fired, session_day FROM {CURRENT} "
                         "WHERE account = ? AND arm = ? AND model_version = ? AND (? IS NULL OR session_day < ?) "
                         "ORDER BY session_day DESC LIMIT 1", (account, arm, model_version, before, before)).fetchone()
    if r is None:
        return State()
    return State(t=int(r[0]), log_m=float(r[1]), sum_xi=float(r[2]), sum_sq=float(r[3]), mu=float(r[4]),
                 sigma2=float(r[5]), fired=bool(r[6]), last_day=str(r[7]))


def day_rows(db: Database, account: str, arm: str, model_version: str) -> list[dict[str, Any]]:
    """Every entered day of (account, arm, model) as the readers see it (`sr_v4_harm_days_current`), oldest first."""
    with db.connection() as conn:
        got = conn.execute(f"SELECT {', '.join(DAY_COLS)} FROM {CURRENT} WHERE account = ? AND arm = ? AND "
                           "model_version = ? ORDER BY session_day", (account, arm, model_version)).fetchall()
    return [dict(zip(DAY_COLS, r, strict=True)) for r in got]


def _recent(db: Database, account: str, arm: str, model_version: str,
            before: str | None = None) -> tuple[list[int], bool]:
    """The n_rows of the last ENVELOPE_DAYS - 1 entered days (oldest first) and whether the last one was in breach
    (`before`: of the days before that session day)."""
    with db.connection() as conn:
        got = conn.execute(f"SELECT n_rows, out_of_envelope FROM {CURRENT} WHERE account = ? AND arm = ? AND "
                           "model_version = ? AND (? IS NULL OR session_day < ?) ORDER BY session_day DESC LIMIT ?",
                           (account, arm, model_version, before, before, ENVELOPE_DAYS - 1)).fetchall()
    return [int(r[0]) for r in reversed(got)], bool(got and got[0][1])


def suspended(db: Database, account: str, arm: str) -> bool:
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM sr_v4_gate_suspended WHERE account = ? AND arm = ? LIMIT 1",
                            (account, arm)).fetchone() is not None


def advance(db: Database, rows: Sequence[Row], *, account: str, arm: str, model_version: str,
            today: str) -> dict[str, Any]:
    """Enter every ready day after the persisted state, one step per row in (decision_ns, candidate_id) order, firing
    on the first row with M_s >= FIRE_THRESHOLD. A day's row in sr_v4_harm_days (and any envelope row) is ONE
    transaction, so a rerun never counts a row twice; the suspension (`sr_v4_inputs.suspend`) follows it and is
    repaired at the next run if a crash came between. Never demotes, never
    touches self_retrain_models."""
    from goldbot.engine import sr_v4_inputs as I
    ensure_tables(db)
    st = load_state(db, account, arm, model_version)
    if st.fired and not suspended(db, account, arm):      # a crash after the fired day's commit: write it now
        I.suspend(db, account=account, arm=arm, model_version=model_version, reason=REASON,
                  trigger=json.dumps({"repair": True, "session_day": st.last_day, "t": st.t, "M": st.m,
                                      "fire": FIRE}, sort_keys=True))
    window, breach = _recent(db, account, arm, model_version)
    ready = ready_days(rows, after=st.last_day, before=today)
    entered, breaches = [], []
    for day in ready.days:
        e = _enter(st, day, window, breach, account=account, arm=arm, model_version=model_version)
        st, window, breach, rate, opens = e.state, e.window, e.out, e.rate, e.opens
        with db.write() as conn:
            _insert_day(conn, DAYS_TABLE, e.row)
            if opens:
                _insert_envelope(conn, e)
        if e.trig is not None:
            I.suspend(db, account=account, arm=arm, model_version=model_version, reason=REASON, trigger=e.trig)
        entered.append(day.session_day)
        if opens:
            breaches.append(day.session_day)
            log.warning("sr-v4 harm watch %s/%s: out of the simulated envelope from %s (trailing %d-day mean %.1f "
                        "candidates/day > %g): FA claim void for these rows; still scoring, no suspension",
                        account, arm, day.session_day, len(window), rate, ENVELOPE_RATE)
    return {"account": account, "arm": arm, "model_version": model_version, "entered": entered,
            "t": st.t, "M": st.m, "fired": st.fired,
            "waiting": ready.waiting, "n_unresolved": ready.n_unresolved,
            "n_recomputed": sum(d.n_recomputed for d in ready.days),
            "n_no_vector": sum(d.n_no_vector for d in ready.days),
            "n_no_cost": sum(d.n_no_cost for d in ready.days),
            "n_stale": sum(d.n_stale for d in ready.days),
            "n_timeout": sum(d.n_timeout for d in ready.days),
            "out_of_envelope": breach, "breach_opened": breaches,
            "suspended": suspended(db, account, arm)}


@dataclass(frozen=True)
class Entered:
    """One day entered on a state: the state after it, its day row (DAY_COLS order), the envelope window, rate and
    breach after it, whether it opens a breach episode, and the suspension trigger when it fired."""
    state: State
    row: tuple[Any, ...]
    window: list[int]
    rate: float
    out: bool
    opens: bool
    trig: str | None


def _enter(st: State, day: Day, window: list[int], breach: bool, *, account: str, arm: str,
           model_version: str) -> Entered:
    """`advance`'s and `rerecord`'s one day entry: one step per row in order, the in-day max, the firing trigger,
    the envelope rate over the trailing entered days."""
    was = st.fired
    lam, peak, trig = 0.0, st.log_m, None
    for dec, cid, d in day.rows:
        st, lam = step(st, d)
        peak = max(peak, st.log_m)
        if st.fired and not was and trig is None:
            trig = json.dumps({"session_day": day.session_day, "candidate_id": cid, "decision_ns": dec,
                               "t": st.t, "M": st.m, "alpha": ALPHA, "fire": FIRE}, sort_keys=True)
    st = replace(st, last_day=day.session_day)
    window = (window + [day.n_rows])[-ENVELOPE_DAYS:]
    rate = float(np.mean(window))
    out = rate > ENVELOPE_RATE
    row = (account, arm, model_version, day.session_day, st.t, day.n, day.n_rows, day.d_sum, lam, st.log_m, peak,
           st.sum_xi, st.sum_sq, st.mu, st.sigma2, day.n_recomputed, day.n_no_vector, day.n_excluded, day.n_stale,
           day.n_no_cost, day.n_timeout, rate, int(out), int(st.fired), now_ns())
    return Entered(state=st, row=row, window=window, rate=rate, out=out, opens=out and not breach, trig=trig)


def _insert_day(conn: Any, table: str, row: Sequence[Any]) -> None:
    conn.execute(f"INSERT INTO {table} ({', '.join(DAY_COLS)}) VALUES ({', '.join('?' * len(DAY_COLS))})", tuple(row))


def _insert_envelope(conn: Any, e: Entered) -> None:
    account, arm, model_version, day = e.row[:4]
    conn.execute("INSERT INTO harm_watch_out_of_envelope (account, arm, model_version, session_day, mean_rate, "
                 "window_days, written_ns) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (account, arm, model_version, day, e.rate, len(e.window), now_ns()))


class RerecordRefused(ValueError):
    """A re-record that does not meet every condition (`rerecord`): nothing is written."""


_STATE_COLS = ("t", "log_m", "sum_xi", "sum_sq", "mu", "sigma2")


def rerecord(db: Database, *, account: str, arm: str, model_version: str, day: str, reason: str, today: str,
             offline: KeepOf | None = None) -> dict[str, Any]:
    """Enter the recorded session day `day` of (account, arm, model_version) once more on the current reader
    (`read_rows` with `offline`, the job's own scorer) through `advance`'s day entry (`_enter`). Quant F2 condition 2:
    "a one-off, audited re-record of a single session day through the harm job's own code path".

    Refused (`RerecordRefused`, nothing written) unless: a reason is given; the model is v0 of the arm; the day is
    recorded and is the LATEST recorded day of the triple; it was never re-recorded (once per day); the state stored
    before it (`load_state(before=day)`; the starting state M = 1, sigma2 = 1, t = 0 when none) is the state the old
    row was entered from (t_old - n_old = t_before, and the whole state equal when the old row stepped nothing); the
    old row neither fired (a suspension is never undone) nor was out of the envelope; the day is ready under the
    current reader. Writes in ONE transaction the new row to `sr_v4_harm_days_rerecorded` and the audit row (reason,
    old row, new row, time) to `sr_v4_harm_supersede`, plus an envelope row if the new row opens a breach; a firing
    then suspends as `advance` does. Append-only: nothing is updated or deleted; `sr_v4_harm_days_current` shows the
    new row once."""
    if not reason or not reason.strip():
        raise RerecordRefused("a re-record needs a reason")
    ensure_tables(db)
    v = v0_version(db, arm=arm)
    if v is None or v[0] != model_version:
        raise RerecordRefused(f"{model_version} is not v0 of {arm} ({v[0] if v else None})")
    days = day_rows(db, account, arm, model_version)
    old = next((r for r in days if r["session_day"] == day), None)
    if old is None:
        raise RerecordRefused(f"{day} is not recorded for {account}/{arm}/{model_version}")
    if days[-1]["session_day"] != day:
        raise RerecordRefused(f"{day} is not the latest recorded day ({days[-1]['session_day']})")
    with db.connection() as conn:
        if conn.execute(f"SELECT 1 FROM {SUPERSEDE} WHERE account = ? AND arm = ? AND model_version = ? AND "
                        "session_day = ?", (account, arm, model_version, day)).fetchone() is not None:
            raise RerecordRefused(f"{day} was already re-recorded (once per day)")
    before = load_state(db, account, arm, model_version, before=day)
    if int(old["t"]) - int(old["n"]) != before.t or (
            int(old["n"]) == 0 and tuple(float(old[c]) for c in _STATE_COLS)
            != tuple(float(getattr(before, c)) for c in _STATE_COLS)):
        raise RerecordRefused(f"the old row of {day} was not entered from the state stored before it")
    if old["fired"] or old["out_of_envelope"]:
        raise RerecordRefused(f"the old row of {day} fired or was out of the envelope: not re-recordable")
    rows = read_rows(db, account=account, arm=arm, model_version=model_version, activation_ns=v[1], offline=offline)
    ready = ready_days(rows, after=before.last_day, before=today)
    if not ready.days or ready.days[0].session_day != day:
        raise RerecordRefused(f"{day} is not ready under the current reader (waiting {ready.waiting})")
    window, breach = _recent(db, account, arm, model_version, before=day)
    e = _enter(before, ready.days[0], window, breach, account=account, arm=arm, model_version=model_version)
    new = dict(zip(DAY_COLS, e.row, strict=True))
    with db.write() as conn:
        _insert_day(conn, RERECORDED, e.row)
        conn.execute(f"INSERT INTO {SUPERSEDE} (account, arm, model_version, session_day, reason, old_row, new_row, "
                     "written_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (account, arm, model_version, day, reason.strip(), json.dumps(old, sort_keys=True),
                      json.dumps(new, sort_keys=True), now_ns()))
        if e.opens:
            _insert_envelope(conn, e)
    if e.trig is not None:
        from goldbot.engine import sr_v4_inputs as I
        I.suspend(db, account=account, arm=arm, model_version=model_version, reason=REASON, trigger=e.trig)
    log.warning("sr-v4 harm watch %s/%s/%s: %s re-recorded (%s): t %s -> %s, M %.4g", account, arm, model_version,
                day, reason.strip(), old["t"], e.state.t, e.state.m)
    return {"account": account, "arm": arm, "model_version": model_version, "session_day": day,
            "old": old, "new": new, "M": e.state.m, "fired": e.state.fired}


# ---------------------------------------------------------------------------------------------- reading the candidates
# (keep, recomputed, missing): v0's offline decision, flagged, or None with why ("vector" / "cost"), never imputed
KeepOf = Callable[[Mapping[str, Any]], "tuple[bool | None, bool, str | None]"]


def v0_version(db: Database, *, broker: str = BROKER, arm: str = ARM) -> tuple[str, int] | None:
    """v0's model_version and activation_ns: the sr-v4 row of (broker, arm) (Phase B serves v0 only)."""
    with db.connection() as conn:
        r = conn.execute("SELECT model_version, activation_ns FROM self_retrain_models WHERE broker = ? AND arm_id = ? "
                         "AND spec_version = ? ORDER BY activation_ns, model_version LIMIT 1",
                         (broker, arm, SPEC)).fetchone()
    return None if r is None else (str(r[0]), int(r[1]))


def recorded_keep(rec: Mapping[str, Any]) -> tuple[bool | None, bool]:
    """keep_v0 from the gate's decision record (`sr_v4_gate_decisions`, rev 7 (8)): for a decided candidate (outcome
    kept / rejected / explore) the recorded `keep`; for a fail-closed one (outcome stale) v0's own decision
    ĝ - cost_x > 0 on the recorded numbers when both were recorded finite (quant R1: the gate records them on every
    stale row it priced), except a cost_model refusal: its cost(x) is on the gate's DecisionCost priors, not the
    fit's, so not v0's decision (quant r2 F3). (None, False) otherwise: the caller scores it offline (flagged
    recomputed)."""
    outcome = rec.get("outcome")
    if outcome is not None and outcome != "stale" and rec.get("keep") is not None:
        return bool(rec["keep"]), False
    g, c = rec.get("ghat"), None if rec.get("reason") == COST_MODEL else rec.get("cost_x")
    if g is not None and c is not None and math.isfinite(float(g)) and math.isfinite(float(c)):
        return float(g) - float(c) > 0.0, False
    return None, False


def _vector_sql(conn: Any) -> tuple[str, str, bool]:
    """The decision-time inputs of ĝ for a candidate, in precedence order: exploration_obs.features when stored, else
    the nightly point-in-time snapshot (research/feature_snapshots.py; pit = 'written' only: every minute it read was
    stored by the decision), and, as the third source, the engine's own decision-time score of v0's model version
    (`exploration_model_scores`, written at the decision by the frozen model; spec sr-v4 and v0's model_version only,
    the join's one `?`; prereg rev 9 implementation note 2). Returns (columns: features, feature_version, score; joins;
    whether the joins take v0's model_version)."""
    have = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    cols, joins = "o.features, o.feature_version", ""
    if {"exploration_feature_snapshots", "exploration_feature_vectors"} <= have:
        cols = ("COALESCE(o.features, fv.features), CASE WHEN o.features IS NOT NULL THEN o.feature_version "
                "ELSE fv.feature_version END")
        joins = ("LEFT JOIN exploration_feature_snapshots fs ON fs.candidate_id = o.candidate_id AND fs.status = 'ok' "
                 "AND fs.pit = 'written' LEFT JOIN exploration_feature_vectors fv ON fv.sha256 = fs.vector_sha256 ")
    if "exploration_model_scores" not in have:
        return cols + ", NULL", joins, False
    return (cols + ", ms.score", joins + "LEFT JOIN exploration_model_scores ms ON ms.candidate_id = o.candidate_id "
            f"AND ms.model_version = ? AND ms.spec_version = '{SPEC}' ", True)


def ghat_of_score(score: Any) -> float | None:
    """ĝ from the engine's logged score σ(ĝ) (`sr_v4.gross_from_score`); a score outside (0, 1), or none, is no score
    (never clipped into one)."""
    if score is None:
        return None
    p = float(score)
    if not (math.isfinite(p) and 0.0 < p < 1.0):
        return None
    from goldbot.research import sr_v4
    g = sr_v4.gross_from_score(p)
    return g if math.isfinite(g) else None


def read_rows(db: Database, *, account: str, arm: str, model_version: str, activation_ns: int,
              offline: KeepOf | None = None) -> list[Row]:
    """Every forward candidate of (account, arm) decided at or after v0's activation, taken or not, one per decision
    bar (the first by candidate id), with v0's keep and the r2 label. keep: the gate's recorded decision for v0
    (`sr_v4_gate_decisions`, the gate lane's table; `recorded_keep`); otherwise `offline(candidate)` ->
    (keep, recomputed, missing) from the decision-time vector or v0's engine score (`OfflineScorer`, `_vector_sql`).
    Without a scorer an unscored row is `missing` "vector" when no vector, no ĝ and no engine score exist, else
    "cost"; never imputed."""
    with db.connection() as conn:
        has_dec = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sr_v4_gate_decisions'"
                               ).fetchone() is not None
        dec_cols = "g.outcome, g.reason, g.keep, g.ghat, g.cost_x" if has_dec else "NULL, NULL, NULL, NULL, NULL"
        # quant r2 F2: a stale row written before the gate chose a model (no_scorer, pyramid_add, not_gateable,
        # not_demo, models_not_loaded, no_model, no_vector, model_refused, or an error before it) has no
        # model_version; it is still this candidate's refusal (candidate_id is the table's key: one row at most)
        dec_join = ("LEFT JOIN sr_v4_gate_decisions g ON g.candidate_id = o.candidate_id "
                    "AND (g.model_version = ? OR g.model_version IS NULL) " if has_dec else "")
        vec_cols, vec_join, vec_arg = _vector_sql(conn)
        args: tuple[Any, ...] = (arm, account, activation_ns, REPLAY_VERSION, REPLAY_VERSION)
        args += (model_version,) if vec_arg else ()
        got = conn.execute(
            f"SELECT o.candidate_id, o.session_day, o.decision_ns, o.quarantine, {vec_cols}, o.side, o.stop_dist, "
            f"o.max_hold_s, r.sim_r, v.candidate_id AS void, {dec_cols} FROM ("
            "  SELECT *, ROW_NUMBER() OVER (PARTITION BY decision_ns ORDER BY candidate_id) AS k "
            "  FROM exploration_obs WHERE arm_id = ? AND account_id = ? AND decision_ns >= ?) o "
            "LEFT JOIN exploration_replay r ON r.candidate_id = o.candidate_id AND r.replay_version = ? "
            "LEFT JOIN exploration_label_void v ON v.candidate_id = o.candidate_id AND v.replay_version = ? "
            f"{vec_join}{dec_join}WHERE o.k = 1 ORDER BY o.decision_ns, o.candidate_id",
            args + ((model_version,) if has_dec else ())).fetchall()
    # code review round 2 M1: unpacked by column name, never by position (a positional index read r.sim_r as the
    # hold once the vector columns gained feature_version)
    cols = ("cid", "day", "dec", "quar", "feats", "fver", "score", "side", "stop", "hold", "sim_r", "void", "outcome",
            "reason", "keep_rec", "ghat", "cost_x")
    named = [dict(zip(cols, g, strict=True)) for g in got]
    out = []
    if named:
        from goldbot.research import self_retrain as sr
        from goldbot.research.history_replay import session_day as sd
        # the label's horizon is sr.horizon_end's: decision + MAX_SEND_DELAY + max_hold_s. A NULL max_hold_s (a row
        # recorded without one) falls back to the decision (+ MAX_SEND_DELAY): its timeout runs from the decision day
        ends = sr.horizon_end(pd.DataFrame({
            "decision_utc": pd.to_datetime([int(n["dec"]) for n in named], unit="ns", utc=True),
            "max_hold_s": pd.Series([n["hold"] for n in named], dtype=float)}))
        horizon = [str(d) for d in sd(ends)]
    for i, n in enumerate(named):
        cid, day, dec, quar, feats, fver, score, side, stop, hold, sim_r, void, outcome, reason, keep_rec, ghat, \
            cost_x = (n[c] for c in cols)
        rec = {"outcome": outcome, "reason": reason, "keep": keep_rec, "ghat": ghat, "cost_x": cost_x}
        keep, recomputed = recorded_keep(rec)
        missing: str | None = None
        if keep is None and offline is not None:
            keep, recomputed, missing = offline({"candidate_id": cid, "decision_ns": dec, "features": feats,
                                                 "feature_version": fver, "score": score, "side": side, "stop_dist": stop,
                                                 "max_hold_s": hold, **rec})
            recomputed = recomputed or keep is not None
        if keep is None and missing is None:
            missing = "vector" if feats is None and ghat is None and ghat_of_score(score) is None else "cost"
        out.append(Row(candidate_id=str(cid), session_day=str(day), decision_ns=int(dec), keep=keep,
                       net_r=None if sim_r is None else float(sim_r),
                       excluded=quar is not None or void is not None, recomputed=bool(recomputed),
                       stale=outcome == "stale", missing=None if keep is not None else missing,
                       horizon_day=horizon[i]))
    return out


class OfflineScorer:
    """Code review M2 (backlog 284): v0's decision for a candidate the live gate did not price, as `KeepOf`.

    ĝ: the recorded one when finite, else v0's `LogitModel.margin_row` on the candidate's decision-time vector
    (`sr.design_row(features, side)`, the gate's own path, so the same vector gives the same ĝ bit for bit); a vector
    of a feature version v0 never trained on is no vector. With no usable vector, the engine's own decision-time score
    of v0's model version (`score`, read by `_vector_sql`): ĝ = `sr_v4.gross_from_score(score)` (prereg rev 9
    implementation note 2, quant F2). None of these -> no vector. cost(x): the recorded one when finite, else
    `sr_v4.live_cost_x` recomputed ONLY from inputs available at the decision, read through the gate's own readers
    (`sr_v4_inputs.serving_params` written by then, `live_slip` of the decision's session day computed by then,
    `dtb3` public by then, `decision_quote` on `sr_v4_inputs.quote_minutes` at the decision: one version per minute,
    the engine's feed precedence; a latest minute only another feed holds, without a write time, is no cost) and the
    candidate's own side, stop and hold; the fit's cost priors must be the scorer's (`cost_priors_sha256`). Any input missing or refused -> (None,
    False, "cost"): counted `n_no_cost`, never imputed. Lookahead-free by construction: every reader filters on the
    decision time. `minutes` is called once, lazily (only when a cost is recomputed)."""

    def __init__(self, db: Database, *, model: Any, model_version: str, broker: str,
                 minutes: Callable[[], Any]) -> None:
        self.db, self.model, self.model_version, self.broker = db, model, model_version, broker
        self._minutes = minutes
        self._bars: Any = None
        self.counts = {"scored": 0, "no_vector": 0, "no_cost": 0}

    @classmethod
    def for_v0(cls, db: Database, *, model_version: str, broker: str, minutes: Callable[[], Any]) -> OfflineScorer:
        """v0 as the engine loads it (`shadow_scoring.load_models`: provenance checked); refused -> ValueError."""
        from goldbot.engine.shadow_scoring import load_models
        models, problems = load_models(db, broker)
        for ms in models.values():
            for m in ms:
                if m.model_version == model_version:
                    return cls(db, model=m, model_version=model_version, broker=broker, minutes=minutes)
        raise ValueError(f"sr-v4 harm: v0 {model_version} not loadable at {broker}: {problems}")

    def bars(self) -> Any:
        if self._bars is None:
            self._bars = self._minutes()
        return self._bars

    def ghat(self, rec: Mapping[str, Any]) -> float | None:
        g = rec.get("ghat")
        if g is not None and math.isfinite(float(g)):
            return float(g)
        feats, fver = rec.get("features"), rec.get("feature_version")
        if feats is not None and rec.get("side") is not None and fver in tuple(self.model.feature_versions):
            from goldbot.research import self_retrain as sr
            f = json.loads(feats) if isinstance(feats, str) else dict(feats)
            val = float(self.model.model.margin_row(sr.design_row(f, int(rec["side"]))))
            # a known-version vector whose margin is non-finite is no vector: it never falls through to the score
            return val if math.isfinite(val) else None
        return ghat_of_score(rec.get("score"))

    def cost(self, rec: Mapping[str, Any]) -> float | None:
        c = None if rec.get("reason") == COST_MODEL else rec.get("cost_x")     # quant r2 F3: not on v0's priors
        if c is not None and math.isfinite(float(c)):
            return float(c)
        from goldbot.engine import sr_v4_inputs as I
        from goldbot.research import sr_v4
        dns = int(rec["decision_ns"])
        decision = pd.Timestamp(dns, unit="ns", tz="UTC")
        try:
            if rec.get("stop_dist") is None or rec.get("max_hold_s") is None or rec.get("side") is None:
                return None
            with self.db.connection() as conn:
                params = I.serving_params(conn, self.model_version, dns)
                slip = I.live_slip(conn, self.broker, decision)
                rate = I.dtb3(conn, decision)
            dc = sr_v4.DecisionCost()
            if params.cost_priors_sha != sr_v4.cost_priors_sha256(dc):
                return None
            # code review r2 M2 / quant F4: the engine's cut of the minutes at the decision (one version per minute,
            # its feed precedence); a minute only another feed holds and with no write time is not provably visible
            cut = I.quote_minutes(self.bars(), decision)
            last = cut.iloc[-1] if len(cut) else None
            if last is not None and int(last["rank"]) != 0 and not bool(last.get("written", False)):
                return None
            quote = I.decision_quote(cut, decision)
            row = pd.DataFrame({"side": [float(rec["side"])], "stop_dist": [float(rec["stop_dist"])],
                                "spread_dec_usd": [quote.spread_usd], "price_dec": [quote.mid],
                                "dtb3_pct": [rate.rate_pct], "max_hold_s": [float(rec["max_hold_s"])],
                                "decision_utc": [decision]})
            got = float(sr_v4.live_cost_x(row, night_share=params.night_share_v0, slip_ub95_usd=slip.per_leg_usd,
                                          dc=dc)[0])
        except (I.InputStale, ValueError):
            return None
        return got if math.isfinite(got) and got >= 0 else None

    def __call__(self, rec: Mapping[str, Any]) -> tuple[bool | None, bool, str | None]:
        g = self.ghat(rec)
        if g is None:
            self.counts["no_vector"] += 1
            return None, False, "vector"
        c = self.cost(rec)
        if c is None:
            self.counts["no_cost"] += 1
            return None, False, "cost"
        self.counts["scored"] += 1
        return g - c > 0.0, True, None


def run(db: Database, *, today: str, account: str = ACCOUNT, arm: str = ARM, broker: str = BROKER,
        offline: KeepOf | None = None) -> dict[str, Any]:
    """The daily job's body: v0 of (broker, arm), its forward rows, every ready day entered. Nothing without v0."""
    v = v0_version(db, broker=broker, arm=arm)
    if v is None:
        return {"account": account, "arm": arm, "status": "no_v0"}
    version, activation_ns = v
    rows = read_rows(db, account=account, arm=arm, model_version=version, activation_ns=activation_ns,
                     offline=offline)
    out = advance(db, rows, account=account, arm=arm, model_version=version, today=today) | {"status": "ok"}
    if isinstance(offline, OfflineScorer):
        out["offline"] = dict(offline.counts)
    return out


# ---------------------------------------------------------------------------------------------- simulations (tests)
SIM_SEED = 20261129
SIM_DAYS = 750
SIM_RATE = 5.0                        # Poisson candidates per day
SIM_BLOCK = 5.0                       # stationary bootstrap mean block length (rows)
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
             rate: float = SIM_RATE, icc: float = 0.0, horizon: int | None = None, t3_sd: float = 1.2,
             seed: int = SIM_SEED, chunk: int = 500, fires: Sequence[float] = (FIRE,)) -> dict[str, np.ndarray]:
    """Replications of the watch over `days` days with n_t ~ Poisson(rate) candidates a day, one step per candidate:
    kind "boot" = stationary block bootstrap (mean block SIM_BLOCK rows) of the centred `source` d; "t3" = Student t3
    scaled to sd t3_sd. icc: a day random effect (sd of the source x sqrt(icc)) mixed in at intra-day correlation icc
    (DEFF = 1 + (rate - 1) icc). delta (R) is added to every row (an injected harm when < 0), then rows clip at
    ±CLIP_R. horizon: rows beyond it are not stepped (the criterion's candidate count). Returns fired and n_at_fire
    at the first of `fires` (the candidate count at the first firing, -1: never), `at` (reps, len(fires)) for every
    threshold on the same paths, and max_log_m."""
    rng = np.random.default_rng(seed)
    ats, peaks = [], []
    sd = t3_sd
    if kind == "boot":
        if source is None:
            raise ValueError("boot needs a source")
        src = np.asarray(source, dtype=float)
        src = src - src.mean()
        sd = float(src.std())
    elif kind != "t3":
        raise ValueError(kind)
    for lo in range(0, reps, chunk):
        r = min(chunk, reps - lo)
        n = rng.poisson(rate, (r, days))
        total = n.sum(axis=1)
        if horizon is not None:
            total = np.minimum(total, horizon)
        length = int(total.max())
        if kind == "boot":
            v = src[_stationary_idx(rng, r, length, len(src), SIM_BLOCK)]
        else:
            v = rng.standard_t(3, (r, length)) * (t3_sd / math.sqrt(3.0))
        if icc:
            u = rng.standard_normal((r, days))
            ends = np.cumsum(n, axis=1)           # a row's day: the count of day ends at or before it
            day_of = np.stack([np.searchsorted(ends[i], np.arange(length), side="right") for i in range(r)])
            day_of = np.minimum(day_of, days - 1)
            v = math.sqrt(1.0 - icc) * v + math.sqrt(icc) * sd * np.take_along_axis(u, day_of, axis=1)
        v = np.clip(v + delta, -CLIP_R, CLIP_R)
        got = run_paths(v, total, fires=fires)
        ats.append(got["at"])
        peaks.append(got["max_log_m"])
    at = np.concatenate(ats)
    return {"fired": at[:, 0] >= 0, "n_at_fire": at[:, 0], "at": at, "max_log_m": np.concatenate(peaks)}


def clopper_pearson_upper(k: int, n: int, level: float = 0.95) -> float:
    """The one-sided-at-(1+level)/2 (two-sided 95 %) Clopper-Pearson upper bound of k/n."""
    from scipy.stats import beta
    return 1.0 if k >= n else float(beta.ppf(1.0 - (1.0 - level) / 2.0, k + 1, n - k))


__all__ = ["COST_MODEL", "CURRENT", "DAY_COLS", "DAYS_TABLE", "Entered", "RerecordRefused", "day_rows", "main",
           "rerecord", "OfflineScorer", "UNRESOLVED_TIMEOUT_DAYS", "VOID_TIMEOUT", "session_days_between", "timed_out",
           "ACCOUNT", "ALPHA", "ARM", "CLIP_R", "Day", "ENVELOPE_DAYS", "ENVELOPE_RATE", "FIRE", "FIRE_THRESHOLD", "LAMBDA_CAP", "Ready", "Row", "State", "advance",
           "d_value", "ensure_tables", "ghat_of_score", "lam_of", "load_state", "psi_e", "read_rows", "ready_days", "recorded_keep",
           "run", "run_paths", "run_rows", "simulate", "synthetic_d", "clopper_pearson_upper", "step", "suspended", "v0_version"]


# ---------------------------------------------------------------------------------------------- CLI (re-record)
def main(argv: Sequence[str] | None = None) -> int:
    """`python -m goldbot.research.sr_v4_harm rerecord --account A --arm ARM --model M --day YYYY-MM-DD --reason TEXT`:
    `rerecord` with the job's own offline scorer (`jobs.sr_v4_harm_rerecord`), under the job's lock (refused while
    the scheduler or a run-job holds it, or when the flock cannot be taken at all), never as root and only as the
    owner of state/aux.db (SRE F1, as `run_job.refusal`). Exit 0 re-recorded, 2 refused (nothing written)."""
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(prog="python -m goldbot.research.sr_v4_harm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rr = sub.add_parser("rerecord", help="re-record the latest recorded session day once, audited")
    rr.add_argument("--account", required=True)
    rr.add_argument("--arm", required=True)
    rr.add_argument("--model", required=True)
    rr.add_argument("--day", required=True)
    rr.add_argument("--reason", required=True)
    rr.add_argument("--state-dir", default="state")
    a = ap.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not a.reason.strip():
        print("rerecord refused: a re-record needs a reason", file=sys.stderr)
        return 2
    import os

    from goldbot.db.connection import db_path
    from goldbot.ops.scheduler import JobBusy, job_lock, job_lock_path
    state = Path(a.state_dir)
    # SRE F1, as run_job.refusal: never as root, only as the owner of aux.db (the service's files stay its user's)
    euid = os.geteuid()
    aux = db_path(state, "aux")
    why = ("never as root: as the service user (RUNBOOK 'sr-v4 harm watch: one-off re-record')" if euid == 0
           else f"no aux.db in {state.resolve()}" if not aux.is_file()
           else f"this user (uid {euid}) is not the owner of {aux}" if aux.stat().st_uid != euid else None)
    if why is not None:
        print(f"rerecord refused: {why}", file=sys.stderr)
        return 2
    try:
        with job_lock(job_lock_path(state, "sr_v4_harm")) as held:
            if not held:      # quant F2.R2: no flock here (or an unwritable state dir): never run beside the job
                print("rerecord refused: the job lock of sr_v4_harm could not be taken", file=sys.stderr)
                return 2
            from goldbot.config import load_settings
            from goldbot.ops.jobs import sr_v4_harm_rerecord
            from goldbot.ops.services.scheduler import job_context
            ctx = job_context(load_settings())
            ctx = ctx.model_copy(update={"state_dir": state})
            out = sr_v4_harm_rerecord(ctx, pd.Timestamp.now(tz="UTC"), account=a.account, arm=a.arm,
                                      model_version=a.model, day=a.day, reason=a.reason)
    except JobBusy:
        print("rerecord refused: job sr_v4_harm is running (its lock is held)", file=sys.stderr)
        return 2
    except RerecordRefused as exc:
        print(f"rerecord refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
