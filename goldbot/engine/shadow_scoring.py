"""Shadow scoring: every frozen self-retrain model scores every exploration candidate of its arm, and the score is
logged with the model's sha256 and the feature version. No decision reads it (lifecycle plan W1, owner 2026-11-25:
"focus on proper model training and retraining with clear objectives"; ADR 0101).

The plan's rule (ml-researcher W1): "Every candidate gets the scores of every frozen model ..., logged with
`model_version` ... No gating." As built here:

* No gating. `submit` is called by `exploration.candidate` AFTER the candidate's row is written and returns nothing.
  The queue, `_send`, the budget, the caps and the RiskGate never read a score. A test runs one engine with models and
  one without and finds the same orders, refusals, gate calls and records.
* Never on the tick, and never beside it. The vector is `feature_snapshots.decision_features`, the nightly snapshot's
  own function, and it takes 0.1-0.5 s per decision. It is built on one background thread per exploration block. The
  tick only puts a job on a bounded queue (well under 5 ms per candidate, measured in tests/test_shadow_scoring.py).
  The worker shares the GIL with the tick (trading-safety F1 of #463: a pure-Python tick ran 1.6x slower during a
  build). So a scoring job waits DEFER_S after it was queued (a bar close's send burst is over by then), never runs
  while an exploration pass is in progress, and runs one job per pass end (or per IDLE_S without a pass). A gate's
  vector build (`prewarm`) has its own lane: it goes before every scoring job, never waits a deferral and starts at
  the first moment no pass runs (incident 2026-11-30/12-01, at GATE_WAIT_S). Builds are taken SR_V4_GATED pairs
  first, then by deadline (bar close + GATE_WAIT_S; trading-safety M1 on 9dc69fe3).
* Bounded memory (F4): at most QUEUE_MAX scoring jobs, and one pinned 1m frame per (timeframe, decision): at most
  FRAMES_MAX for scoring jobs and, counted apart, GATE_FRAMES for gate builds. A job older than one bar of its timeframe
  (plus DEFER_S) is dropped. A full queue, a frame over the cap or an expired job is counted, logged and left
  unscored. Jobs queued at a restart are lost; health's model_influence counts them as eligible but unscored.
* Decision-time numbers, written once afterwards (ADR 0101). The vector reads only minutes visible at the decision. A
  model scores only candidates decided after its data cutoff (`cutoff_ns`), so every score is out of sample. The score
  is the number a synchronous scorer would have logged before the decision; it lands on the row a moment after the
  row is recorded.
* Provenance (ADR 0010: JSON through `load_record_json`, never a pickle; SRE gap "load refuses a mismatch"). A row is
  served only when all of these hold:
  - its spec is in SCORED_SPECS (sr-v2; sr-v4 Phase A, scored only) and its inputs are the trainer's `INPUTS`;
  - its stored `model_sha256` equals the SHA-256 of its stored JSON text;
  - its data cutoff precedes its activation;
  - its training feature versions are recorded.
  A refused row is logged once and named in the published state. A vector whose feature version the model never
  trained on is not scored by that model.
* Parity: scores use the trainer's arithmetic without pandas, `self_retrain.design_row` (signed columns, side) and
  `LogitModel.score_row`, bit for bit `design` then `LogitModel.score` (tested), so the gate decides on the tick. The
  vector is hashed and stored as the nightly snapshot's (`feature_snapshots.vector_sha256` / `store_vector`), so the
  two shas are equal when both builds read the same minutes (tested). They are NOT always equal live: on the brain
  (quant F4 on a3f568eb) 0 of 21 RBR15 engine shas matched the nightly one while ĝ matched exactly, so the two
  differ only in columns v0 does not use, and they read different minutes (the engine's memory since its start, the
  nightly job the store's minute versions as of each decision). The engine's vector is kept in the feature-vector
  table through `feature_snapshots.store_vector` (content-addressed, append-only, never read by a fit), so a
  mismatch is a query naming its columns.
* Write-once. Rows go to `exploration_model_scores`, which is append-only. `exploration_obs` gets `meta_p`,
  `model_version` and `feature_version` only where all three are still NULL. The `meta_p` value is the arm's ACTIVE
  model's score, or the score of its newest model when none is active. Health's `model_influence` counts these rows
  as scored, and its "changed" count stays 0 because nothing gates.
* Fail soft. Any error (unreadable table, no vector, a failed write) is logged, counted and skipped. Nothing raises
  into the engine.

Scope: the models are gold-only (the trainer is gold-only), so non-gold arms are never queued. The scorer reads
`self_retrain_models` and writes `exploration_model_scores`, those three NULL columns of `exploration_obs` and each
scored vector once (`feature_snapshots.store_vector`). It never reaches an order, a close, a size, a limit or the gate.

The demo entry gate. Owner 2026-11-25: "everything should be live immediately", then "before deploying, the models
should be trained"; on since 2026-11-29 (ADR 0111). It acts only when every one of these holds:
- the account's `model_gate` flag is set (accounts.yaml: the demo exploration accounts since 2026-11-29; refused at
  load off demo, `ops.accounts`) and the engine is a demo engine;
- `risk.gate.is_demo` says demo at the signal (`cost_probe.demo_now`);
- the arm is a strategy or learning arm's first unit, never a control, a replay_only, owner-experiment or cost arm,
  never an arm under an open pre-registered read (GATE_EXEMPT: GD1D / GD1P, quant C1 on #536), and never a pyramid
  add (`arm_gateable`);
- the (broker, arm) pair is not one sr-v2 reports with counts only and never judges (`self_retrain.count_only_arms`:
  the vantage pairs of rl-v1's seven arms while the vantage cohort or rl-v1 C runs; prereg-amendment-2026-12-01-
  vantage-learning-cohort.md section 5). Such a pair is still scored and logged;
- the served model's spec is in GATE_SPECS (sr-v2 since 2026-11-29; owner 2026-11-25, memory models-live-on-demo:
  "models serve and gate on demo as soon as fitted, ~10 % explore, auto-rollback on harm"; gates are for real money
  and edge claims, not for demo learning). A fitted filter gates whether the weekly run left it `shadow` or promoted
  it `active` (ACTIVE stays the statistical promotion, an edge claim), unless its own walk-forward already measured
  harm or cannot be parsed (`may_gate`). Every gating shadow filter is watched daily on its served scores by
  model_watch (`self_retrain.watch_served`; active ones keep the weekly step-4 demotion) and demoted on forward harm;
  the scorer drops it at its next reload (RELOAD_S), so the rollback is the pre-model rule.

What it does, in `exploration._send`, before the RiskGate:
- it keeps a candidate iff the model's stored rule keeps it (sr-v2: score >= tau); a kept fill carries evidence class
  `model_kept` (KEPT_EVIDENCE, in NOT_EDGE_EVIDENCE: arm + filter, never the arm's edge) and its decision record the
  model version and score;
- a rejected candidate with `explore_u(candidate) < EXPLORE_P` is still sent as an exploration sample (ADR 0098
  section 3). Its propensity is EXPLORE_P, logged on every rejected candidate, and its fill carries evidence class
  `explore_sample`, which no edge read or arm n counts (evidence_exclusions.NOT_EDGE_EVIDENCE); the money and
  kill stops do count it (NOT_STOP_EVIDENCE excludes only the cohort);
- the rest are refused with `model_gate:<model_version>`, recorded and replay-labelled like any refused candidate.

The vector is built on the worker, in the gate-build lane, between the engine's passes. The queue holds the signal
(`gate_waits`, read again on every pass) until the vector is built, at most GATE_WAIT_S after its bar closes. With no
vector, no model or any error, the generic gate fails open to the existing rule (the sr-v4 gate refuses,
`stale:no_vector`). Exits never pass here.
"""
from __future__ import annotations

import heapq
import itertools
import json
import logging
import math
import queue
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord, Record, load_record_json
from goldbot.config import SR_V4_GATED
from goldbot.db.connection import now_ns
from goldbot.instruments import GOLD

if TYPE_CHECKING:
    from goldbot.db import Database
    from goldbot.engine.exploration import Arm, Exploration, Pending
    from goldbot.engine.runner import Engine
    from goldbot.research.feature_snapshots import Snapshot

log = logging.getLogger("goldbot.shadow_scoring")

SERVED_STATUSES = ("active", "shadow")   # the frozen models scored (demoted and superseded ones are not)
RELOAD_S = 300.0                 # the models are re-read at most this often (worker's monotonic clock)
QUEUE_MAX = 200                  # jobs waiting at most; a full queue drops the job unscored (counted)
FRAMES_MAX = 8                   # distinct (timeframe, decision) 1m frames pinned by waiting jobs at most
DEFER_S = 10.0                   # a scoring job waits this long after it was queued (after the close's send burst)
IDLE_S = 2.0                     # the worker runs one scoring job per exploration pass end, or per IDLE_S with no pass
# frames the gate builds pin, counted apart from the scoring jobs' FRAMES_MAX (scoring cannot crowd a build out): the
# 15m, 1h, 4h and 1d gated timeframes can all close at once (the frames of one close are one engine frame, shared)
GATE_FRAMES = 4
WORKER_RETRY_S = 1.0             # the worker sleeps this long after an error choosing its next job, then goes on
BUILD_LATENCY_KEPT = 200         # gate builds whose prewarm -> vector latency is kept for the published p50/p95
TAILS_KEPT = 4                  # decided minutes whose unbuilt minutes are kept (`note_minutes`): a 5m signal waits <= 30 s
VECTORS_KEPT = 64                # (timeframe, decision) vectors kept: arms deciding on one bar share one build
ERROR_WINDOW_S = 900.0           # the published state names the last failure while it is this recent (wall clock)
DROP_LOG_EVERY_S = 60.0          # a full queue is logged at most this often
# the demo gate (module docstring): spec versions whose models may gate. sr-v2 from 2026-11-29 (owner 2026-11-25,
# "models serve and gate on demo as soon as fitted": the weekly filters were fitted and reached no decision). A literal,
# not `self_retrain.SPEC_VERSION`: the engine starts without the trainer (tests/test_demo_learning_live.py pins both)
GATE_SPECS: frozenset[str] = frozenset({"sr-v2", "sr-v4"})
# the specs whose stored filters are SCORED (logged, ADR 0101). sr-v4 Phase A (prereg-2026-11-29-sr-v4-history-replay-
# filters.md section 6: "v0 of every non-HARMFUL arm scores every candidate of its replay-only row"): scored, never
# gated. Its v0 is a LogitModel on INPUTS whose score is σ(ĝ) and whose tau (2.0) is above any sigmoid, so it keeps
# nothing under the sr-v2 rule; Phase B adds it to GATE_SPECS with the ĝ − cost(x) hook after its trading-safety
# review. Literals for the same reason as GATE_SPECS (tests pin them to the trainers)
SCORED_SPECS: frozenset[str] = frozenset({"sr-v2", "sr-v4"})
# specs whose keep rule is not `score >= tau` (sr-v4: ĝ − cost(x) > 0): the GENERIC gate (`may_gate`) refuses them even
# though they are in GATE_SPECS (trading-safety LOW on #555). sr-v4 gates only through its own hook, `v4_gate`, and only
# the (account, arm) pairs of SR_V4_GATED (Phase B, signed design 2026-11-30)
GATE_HOOK_PENDING: frozenset[str] = frozenset({"sr-v4"})
SR_V4 = "sr-v4"
# SR_V4_GATED (goldbot/config.py, where the settings validator also reads it): Phase B's (account, arm)
# pairs, prereg rev 7 (1); static, rollback is removing the pair and restarting the engine (manual, recorded). On a
# bound arm the gate reads only sr-v4 models; sr-v2 models of the arm are still scored but never gate and are never
# primary
V4_STALE = "stale:"              # GATE_REFUSAL + V4_STALE + <why>: every fail-closed refusal of the sr-v4 gate
GATED_ROLES = ("strategy", "learning")
# arms under an OPEN pre-registered read are never gated (quant C1 on #536): a filter would change the read's population
# after registration while its control twins stay ungated. Remove a line when its read closes (kill or continue)
GATE_EXEMPT: dict[str, str] = {
    "GD1D": "prereg-amendment-2026-11-20-gd1-asia-learning.md: arm-vs-twin and kill reads open to 250 fills",
    "GD1P": "prereg-amendment-2026-11-20-gd1-asia-learning.md: arm-vs-twin and kill reads open to 250 fills",
}
EXPLORE_P = 0.10                 # ADR 0098 section 3: the randomised share of model-rejected candidates still traded
EXPLORE_EVIDENCE = "explore_sample"
# a fill a filter KEPT (quant C1 on #536): "arm + filter", selected by a harm watch it survived, so never the arm's edge,
# n or ranking (evidence_exclusions.NOT_EDGE_EVIDENCE); its money counts toward the arm's stops like a sample's
KEPT_EVIDENCE = "model_kept"
GATE_REFUSAL = "model_gate:"     # blocked_reason prefix (health model_influence counts it as "changed")
# a gated signal waits at most this long after its bar close for its vector: the hard bound on a gated entry's delay.
# The wait ends at the first pass after the build, so the usual delay is the close step plus one build. Measured
# 2026-12-01 (`decision_features` on an engine-sized 90,000-minute 1m frame, Apple M-series, idle): 15m median 0.72 s,
# max 0.85 s; 1h 0.57 / 0.68 s; 4h 0.42 / 0.58 s; on the same Mac under load (load average 11 on 12 cores) 15m median
# 1.70 s, max 2.37 s, worst of all timeframes 4.34 s (scripts/measure_gate_build.py). Budget from the bar close: the
# 15m+ close step 2-5 s (`exploration.on_pass`) + one build at ~4x the idle worst (the brain's ARM cores, the GIL
# shared with the passes, F1) ~3.5-4.5 s + a model reload and a pass interval ~1 s = ~10.5 s; 15 s leaves a margin
# and is a quarter of the 15m+ stale limit (`exploration.stale_s`, 60 s). It was 5.0 until the incident of
# 2026-11-30/12-01: every icm-probe RBR15 decision refused `stale:no_vector` "not built in time", the build queued
# FIFO behind scoring jobs' DEFER_S
GATE_WAIT_S = 15.0
# a 1m/5m signal never waits for a vector (trading-safety F3 of #463): the sr-v3 card allows them only after its three
# conditions, so they stay out of the gate in code
GATE_EXCLUDED_TFS = ("1m", "5m")


class ModelScoringConfig(Record):
    """The engine's two model switches (`runner.EngineConfig` inherits them; ADR 0023: runner.py only shrinks)."""
    # settings research.self_retrain.shadow_score (lifecycle W1, ADR 0101): every frozen self-retrain model scores each
    # gold exploration candidate of its arm on a background thread and the score is logged; no decision reads it.
    # Off by default (tests, tools); production switches it with the settings (ops/services/engine.py)
    shadow_score: bool = False
    # accounts.yaml `model_gate` on a demo account (ADR 0101; shipped off on every account): a gating model may refuse
    # exploration entries before the RiskGate, with a 10 % exploration sample still taken (module docstring)
    model_gate: bool = False
    # accounts.yaml `deep_policy` on a demo account (dp-v1 G4, `ops.services.engine.engine_deep_policy`; off on every
    # account): the account's `<ARM>DP` arms may be served by the deep policy (goldbot/engine/exit_policy.py)
    deep_policy: bool = False
    # accounts.yaml `rl_policy.variant` on a demo probe_only account (rl-v1 7a R1, `ops.services.engine.
    # engine_rl_variant`; null on every account until Phase B): the variant its `<ARM>RL` arms serve
    # (goldbot/engine/rl_serve.py). None: every RL decision is refused `rl_gate:off`
    rl_variant: Literal["A", "B", "C"] | None = None
    # the engine's broker's count-only arms (`count_only_for` on the accounts loaded at start, ops/services/engine.py):
    # never gated (`gate`), still scored. Read once: the cohort config that makes them count-only takes effect only at
    # a restart, so a start-time read is always in step with it. Empty in tests and tools
    count_only_arms: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Job:
    """One candidate to score (no candidate id: a gate's vector build). Its 1m frame is held once per (timeframe,
    decision) by the scorer (`ShadowScorer.frames`): the engine's frame as it was at the first job of that decision.
    The engine replaces that frame on every update and never mutates it in place (broker_bars.append_bars, _replace;
    history), so the worker reads a frame no one writes."""
    candidate_id: str
    arm_id: str
    tf: str
    side: int
    decision: pd.Timestamp
    queued_at: float = 0.0           # monotonic, set by `ShadowScorer.submit`
    deadline_ns: int = 0             # a gate's build: its signal's bar close + GATE_WAIT_S (UTC ns), the lane's order

    @property
    def key(self) -> tuple[str, int]:
        return self.tf, int(self.decision.value)


class ServedModel(FrozenRecord):
    """One frozen model that passed the provenance checks (`load_models`)."""
    model_version: str
    arm_id: str
    status: str
    spec_version: str
    sha256: str
    cutoff_ns: int
    activation_ns: int
    feature_versions: tuple[str, ...]
    model: Any                       # research.self_retrain.LogitModel (imported lazily: the engine starts without it)
    oos_edge: float | None = None    # its own walk-forward's edge vs no model in R (`self_retrain.oos_edge`), if read


class Scored(FrozenRecord):
    """One model's score of one candidate."""
    model_version: str
    sha256: str
    spec_version: str
    score: float
    primary: bool


NO_PROVENANCE = "no recorded"   # the prefix of the refusals of a row trained before provenance was recorded (mig. 45)
MODEL_COLUMNS = ("model_version, arm_id, status, spec_version, cutoff_ns, activation_ns, model, model_sha256, "
                 "feature_versions")   # the row `provenance_problem` reads (health model_influence reads the same)


def provenance_problem(row: tuple[Any, ...]) -> tuple[str | None, ServedModel | None]:
    """(why the row is refused, None) or (None, the served model). The one rule: the scorer serves by it and the
    model_influence health check counts by it (goldbot/ops/checks/learning.py)."""
    from goldbot.research import self_retrain as sr
    from goldbot.research.self_retrain import LogitModel
    version, arm_id, status, spec, cutoff, activation, body, sha, fvs = row
    name = f"{arm_id} {version}"
    if spec not in SCORED_SPECS:
        return f"{name}: spec {spec} is not one of {sorted(SCORED_SPECS)}", None
    if not sha:
        return f"{name}: no recorded model_sha256 (trained before provenance was recorded)", None
    if sr.model_sha256(str(body)) != str(sha):
        return f"{name}: model sha256 mismatch (the stored JSON is not what was trained)", None
    if cutoff is None or activation is None or int(cutoff) >= int(activation):
        return f"{name}: data cutoff not before activation", None
    try:
        got = json.loads(fvs) if fvs else []
        versions = tuple(str(v) for v in got) if isinstance(got, list) else ()
    except ValueError:
        versions = ()
    if not versions:
        return f"{name}: no recorded training feature version", None
    try:
        model = load_record_json(LogitModel, str(body), source="aux.db self_retrain_models")   # ADR 0010
    except ValueError as exc:
        return f"{name}: model unreadable ({type(exc).__name__})", None
    n = len(sr.INPUTS)
    if model.inputs != sr.INPUTS or {len(model.medians), len(model.means), len(model.scales), len(model.coef)} != {n} \
            or not all(math.isfinite(v) for v in (*model.medians, *model.means, *model.scales, *model.coef,
                                                  model.intercept, model.tau)):
        return f"{name}: not the frozen {n} inputs or non-finite numbers", None
    return None, ServedModel(model_version=str(version), arm_id=str(arm_id), status=str(status),
                             spec_version=str(spec), sha256=str(sha), cutoff_ns=int(cutoff),
                             activation_ns=int(activation), feature_versions=versions, model=model)


def load_models(db: Database, broker: str) -> tuple[dict[str, tuple[ServedModel, ...]], list[str]]:
    """The broker's frozen models in SERVED_STATUSES by arm (provenance verified), and the rows refused with why.
    Read-only."""
    q = ", ".join("?" for _ in SERVED_STATUSES)
    with db.connection() as conn:
        rows = conn.execute(
            f"SELECT {MODEL_COLUMNS} FROM self_retrain_models WHERE broker = ? AND status IN ({q}) "
            "ORDER BY arm_id, cutoff_ns, model_version", (broker, *SERVED_STATUSES)).fetchall()
        oos = {str(v): o for v, o in conn.execute(
            f"SELECT model_version, oos FROM self_retrain_models WHERE broker = ? AND status IN ({q})",
            (broker, *SERVED_STATUSES)).fetchall()}
    from goldbot.research.self_retrain import oos_edge
    out: dict[str, list[ServedModel]] = {}
    problems: list[str] = []
    for row in rows:
        why, served = provenance_problem(tuple(row))
        if why is not None or served is None:
            problems.append(str(why))
            continue
        served = served.model_copy(update={"oos_edge": oos_edge(oos.get(served.model_version))})
        out.setdefault(served.arm_id, []).append(served)
    return {a: tuple(ms) for a, ms in out.items()}, problems


def bound(account_id: str, arm_id: str) -> bool:
    """The (account, arm) is gated by sr-v4 (SR_V4_GATED)."""
    return (account_id, arm_id) in SR_V4_GATED


def v4_models(models: tuple[ServedModel, ...]) -> tuple[ServedModel, ...]:
    return tuple(m for m in models if m.spec_version == SR_V4)


def generic(models: tuple[ServedModel, ...]) -> tuple[ServedModel, ...]:
    """The generic gate's candidates: sr-v4 filtered out before `gating_models` and `primary` (rev 7 (1))."""
    return tuple(m for m in models if m.spec_version != SR_V4)


def primary(models: tuple[ServedModel, ...], *, is_bound: bool = False) -> ServedModel | None:
    """The model whose score goes on the candidate's row. A bound arm (SR_V4_GATED): its sr-v4 models only, none
    when it has none (sr-v2 is never its primary). Otherwise among the arm's models of a generic gating spec when it has
    any (an sr-v4 shadow score never takes `meta_p` from an sr-v2 filter), else all of them; its ACTIVE model (the one
    a gate would use), else its newest by data cutoff (then version)."""
    if is_bound:
        pool = v4_models(models)
    else:
        pool = tuple(m for m in generic(models) if m.spec_version in GATE_SPECS) or models
    if not pool:
        return None
    active = [m for m in pool if m.status == "active"]
    return max(active or pool, key=lambda m: (m.cutoff_ns, m.model_version))


def score(models: tuple[ServedModel, ...], snap: Snapshot, side: int, decision_ns: int, *, is_bound: bool = False
          ) -> tuple[list[Scored], list[str]]:
    """Every model's score of one vector (pure). A model is skipped (with why) when the candidate was decided at or
    before its data cutoff (in sample) or when the vector's feature version is not one it trained on."""
    from goldbot.research import self_retrain as sr
    usable: list[ServedModel] = []
    skipped: list[str] = []
    for m in models:
        if decision_ns <= m.cutoff_ns:
            skipped.append(f"{m.model_version}: decided at or before its data cutoff (in sample)")
        elif snap.feature_version not in m.feature_versions:
            skipped.append(f"{m.model_version}: feature version {snap.feature_version} not trained on")
        else:
            usable.append(m)
    if not usable:
        return [], skipped
    x = sr.design_row(snap.features, side)              # one vector, no pandas: the gate scores on the tick
    got: list[tuple[ServedModel, float]] = []
    for m in usable:
        p = m.model.score_row(x)
        if math.isfinite(p):
            got.append((m, p))
        else:
            skipped.append(f"{m.model_version}: non-finite score")
    if not got:
        return [], skipped
    head = primary(tuple(m for m, _ in got), is_bound=is_bound)
    return [Scored(model_version=m.model_version, sha256=m.sha256, spec_version=m.spec_version, score=p,
                   primary=m is head) for m, p in got], skipped


def write(db: Database, candidate_id: str, decision_ns: int, snap: Snapshot, scored: list[Scored]) -> None:
    """The scores (append-only rows) and the candidate's primary score, model and feature version, written once: never
    over a value already recorded (nothing when no score is primary: a bound arm with no sr-v4 score)."""
    from goldbot.research.feature_snapshots import store_vector
    at = now_ns()
    head = next((s for s in scored if s.primary), None)
    with db.write() as conn:
        vsha = store_vector(conn, snap)          # the vector itself, once: a parity mismatch names its columns (F4)
        conn.executemany(
            "INSERT OR IGNORE INTO exploration_model_scores (candidate_id, model_version, model_sha256, spec_version, "
            "feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(candidate_id, s.model_version, s.sha256, s.spec_version, snap.feature_version, vsha, s.score,
              int(s.primary), decision_ns, at) for s in scored])
        if head is None:
            return
        conn.execute("UPDATE exploration_obs SET meta_p = ?, model_version = ?, feature_version = ? "
                     "WHERE candidate_id = ? AND meta_p IS NULL AND model_version IS NULL AND feature_version IS NULL",
                     (head.score, head.model_version, snap.feature_version, candidate_id))


# the counts health judges as rates of the current UTC day (`Counts.today`; trading-safety C2 on d6ebf2cf: counts since
# the engine started kept a WARN up until the next restart): the gate's decisions, the builds and the score writes
DAILY = frozenset({"scored", "write_failed", "gate_build_dropped", "gate_build_late", "gate_fail_open", "gate_kept",
                   "gate_refused", "gate_sampled", "gate_stale"})


class Counts(dict[str, int]):
    """The scorer's counts since the engine started; every increase of a DAILY count also lands in `today`, the counts
    of the current UTC day (`day`), cleared when the day changes. Plain dict reads and `+=` writes, so no call site
    changes; updates through `|=` (the zeroed initial counts) are not counted."""

    def __init__(self, *args: Any, **kw: int) -> None:
        super().__init__(*args, **kw)
        self.day = ""
        self.today: dict[str, int] = {}

    def __setitem__(self, key: str, value: int) -> None:
        old = self.get(key, 0)
        super().__setitem__(key, value)
        if key in DAILY and value > old:
            day = time.strftime("%Y-%m-%d", time.gmtime(time.time()))
            if day != self.day:
                self.day, self.today = day, {}
            self.today[key] = self.today.get(key, 0) + (value - old)


class ShadowScorer:
    """One exploration block's scorer: a bounded job queue and one daemon worker thread that loads the models, builds
    each decision's vector once, scores and writes. Counters are for the engine state file (`published`)."""

    def __init__(self, db: Database, broker: str, *, queue_max: int = QUEUE_MAX, start: bool = True,
                 account_id: str = "", count_only: frozenset[str] = frozenset()) -> None:
        self.db, self.broker, self.account_id = db, broker, account_id
        self.jobs: queue.Queue[Job] = queue.Queue(maxsize=queue_max)           # scoring jobs, FIFO
        # gate builds (`prewarm`), a heap under `cv`: SR_V4_GATED pairs first, then by deadline. Each pins one of
        # GATE_FRAMES frames (`build_frames`), which bounds the lane
        self.builds: list[tuple[int, int, int, Job]] = []
        self._seq = itertools.count()
        self._builds_open = 0                              # builds queued or running (`drain`), under `cv`
        self.build_frames: dict[tuple[str, int], pd.DataFrame] = {}
        self.build_latency: deque[float] = deque(maxlen=BUILD_LATENCY_KEPT)   # prewarm -> vector built, seconds
        self._held: Job | None = None                      # the scoring job waiting for its turn (`_next`)
        self.models: dict[str, tuple[ServedModel, ...]] = {}
        self.problems: list[str] = []
        self.loaded_at: float | None = None
        self.vectors: OrderedDict[tuple[str, int], Snapshot | None] = OrderedDict()
        self.counts = Counts({"submitted": 0, "scored": 0, "scores": 0, "no_model": 0, "not_scored": 0,
                              "failed": 0, "dropped": 0})
        # a failed `write` (vector + scores in one transaction, so both are lost; quant F4.2), read by health sr_v4_gate
        self.counts |= {"write_failed": 0}
        self.counts |= {"gate_kept": 0, "gate_refused": 0, "gate_sampled": 0, "gate_fail_open": 0}
        # the sr-v4 gate (`v4_gate`): it never fails open, every refusal it cannot decide is `gate_stale`
        self.counts |= {"gate_stale": 0}
        self.error: str | None = None
        self.error_at: float | None = None
        self._dropped_logged: float = 0.0
        self.counts |= {"expired": 0, "gate_build_late": 0}
        # a gate build refused at submit (no GATE_FRAMES frame free for it), once per key: `prewarm` keeps the signal
        # waiting and retries on later passes (trading-safety M1 on a3f568eb, C1 on d6ebf2cf; health sr_v4_gate)
        self.counts |= {"gate_build_dropped": 0}
        # a 1m/5m candidate submitted with no kept tail (`note_minutes`): its vector misses the decision bar's last
        # minute (quant F6, ADR 0120); SUB_15M stays gate-excluded, so it is a parity count only
        self.counts |= {"tail_missing": 0}
        # the broker's count-only arms (`count_only`), fixed at start (EngineConfig.count_only_arms)
        self.count_only_arms: frozenset[str] = frozenset(count_only)
        self._refused: OrderedDict[tuple[str, int], None] = OrderedDict()   # keys counted in gate_build_dropped
        self.lock = threading.Lock()                       # guards `vectors`, `frames`, `build_frames`, `warming`
        self.warming: set[tuple[str, int]] = set()
        self.frames: dict[tuple[str, int], tuple[pd.DataFrame, int]] = {}   # key -> (frame, jobs waiting on it)
        # key -> the minutes a 1m/5m arm decided on that the pinned frame (bars_1m) did not hold yet (`note_minutes`):
        # joined to the frame on the worker (`with_tail`), never on the tick; dropped with the frame
        self.tails: dict[tuple[str, int], pd.DataFrame] = {}
        self.cv = threading.Condition()                    # the engine's pass marks (F1)
        self.in_pass = False
        self.pass_ends = 0
        self._used_gap = -1
        self._last_turn = 0.0
        self.thread = threading.Thread(target=self._loop, name=f"shadow-score-{broker}", daemon=True)
        if any(a == account_id for a, _ in SR_V4_GATED):
            try:
                from goldbot.engine import sr_v4_inputs
                sr_v4_inputs.ensure_schema(db)     # the gate's tables; a failure leaves them missing: the gate refuses
            except Exception as exc:          # noqa: BLE001 - never stops the engine; v4_gate fails closed
                log.warning("sr-v4 gate tables not created (%s): its arms refuse every entry", type(exc).__name__)
        if start:
            self.thread.start()

    # ------------------------------------------------------------------------------------------ the tick's side
    def submit(self, job: Job, minutes: pd.DataFrame, tail: pd.DataFrame | None = None) -> bool:
        """Queue one job with the engine's 1m frame; never blocks, never raises. False when it was dropped (the scoring
        queue full or a new decision's frame over FRAMES_MAX; for a gate's build, GATE_FRAMES builds already pinned).
        A job with no candidate id is a gate's build and goes to its own lane (`builds`). `tail`: the minutes the
        decision read that `minutes` does not hold yet (a 1m/5m arm's, `note_minutes`), pinned with the frame."""
        self.counts["submitted"] += 1
        job = Job(**{**job.__dict__, "queued_at": time.monotonic()})
        if not job.candidate_id:
            ok = self._submit_build(job, minutes)
        else:
            with self.lock:
                ok = job.key in self.frames or job.key in self.vectors or len(self.frames) < FRAMES_MAX
                if ok:
                    try:
                        self.jobs.put_nowait(job)
                    except queue.Full:
                        ok = False
                if ok and job.key not in self.vectors:
                    frame, n = self.frames.get(job.key, (minutes, 0))
                    self.frames[job.key] = (frame, n + 1)
                    if n == 0 and tail is not None and not tail.empty:
                        self.tails[job.key] = tail
            if ok:
                with self.cv:
                    self.cv.notify_all()
        if not ok and job.candidate_id:                    # a refused build is `prewarm`'s (gate_build_dropped)
            self.counts["dropped"] += 1
            if time.monotonic() - self._dropped_logged >= DROP_LOG_EVERY_S:
                self._dropped_logged = time.monotonic()
                log.warning("shadow scoring full (%d jobs, %d frames): candidate %s left unscored (%d dropped so far)",
                            self.jobs.qsize(), len(self.frames), job.candidate_id, self.counts["dropped"])
        return ok

    def _submit_build(self, job: Job, minutes: pd.DataFrame) -> bool:
        """A gate's build onto its heap; one frame of GATE_FRAMES pinned (`prewarm` queues a key once). The last frame
        is reserved for SR_V4_GATED pairs (trading-safety C1 on d6ebf2cf: after a restart an hour close can bring more
        gated keys than GATE_FRAMES, and the bound pair's build was refused): a generic build takes at most
        GATE_FRAMES - 1."""
        first = 0 if bound(self.account_id, job.arm_id) else 1
        with self.lock:
            if job.key not in self.vectors:
                cap = GATE_FRAMES if first == 0 else GATE_FRAMES - 1
                if job.key not in self.build_frames and len(self.build_frames) >= cap:
                    return False
                self.build_frames[job.key] = minutes
        with self.cv:
            heapq.heappush(self.builds, (first, job.deadline_ns, next(self._seq), job))
            self._builds_open += 1
            self.cv.notify_all()                           # a build waits for no scoring job's deferral
        return True

    def mark_pass(self, running: bool) -> None:
        """The engine's exploration pass started (True) or ended (False): the worker never runs during one (F1)."""
        with self.cv:
            self.in_pass = running
            if not running:
                self.pass_ends += 1
                self.cv.notify_all()

    def cached(self, tf: str, decision_ns: int) -> tuple[bool, Snapshot | None]:
        """(built, vector) of a (timeframe, decision): never builds."""
        with self.lock:
            key = (tf, decision_ns)
            return key in self.vectors, self.vectors.get(key)

    def prewarm(self, arm_id: str, tf: str, decision: pd.Timestamp, minutes: pd.DataFrame,
                deadline: pd.Timestamp | None = None, *, geo: bool = False) -> bool:
        """True while the gate must wait for this decision's vector: the models are not loaded yet, or the arm has a
        gating model and its vector is not built. Queues the build once (a job with no candidate id), ordered by
        `deadline` (the signal's bar close + GATE_WAIT_S; default the decision + GATE_WAIT_S). `geo`: the GEO vector
        build lane (geo-v1 S3 carry-over: a GEO row needs its base arm's vector whether or not a filter gates the
        base, else every decision is `geo_off:no_vector`); the same queue, frame budget and deadline order."""
        key = (tf, int(decision.value))
        with self.lock:
            if key in self.vectors:
                return False
            if not geo and self.loaded_at is not None and not self.gating(arm_id, self.models.get(arm_id, ())):
                return False
            if key in self.warming:
                return True
            self.warming.add(key)
        due = deadline if deadline is not None else decision + pd.Timedelta(seconds=GATE_WAIT_S)
        job = Job(candidate_id="", arm_id=arm_id, tf=tf, side=1, decision=decision, deadline_ns=int(due.value))
        if self.submit(job, minutes):
            return True
        # refused (no frame free): keep waiting with the key unmarked, so a later pass retries it once a build ends;
        # gate_waits' deadline (bar close + GATE_WAIT_S) still bounds the wait (trading-safety C1 on d6ebf2cf)
        self._warmed(key)
        with self.lock:
            newly_refused = key not in self._refused
            self._refused[key] = None
            while len(self._refused) > VECTORS_KEPT:
                self._refused.popitem(last=False)
        if newly_refused:
            self.counts["gate_build_dropped"] += 1
            log.warning("model gate: vector build of %s %s at %s refused (%d gate frames pinned): retried on later "
                        "passes until its deadline", arm_id, tf, decision.isoformat(), len(self.build_frames))
        return True

    def drain(self, timeout: float = 30.0) -> bool:
        """Wait until every queued job of both lanes is done (tests and shutdown); False on timeout."""
        end = time.monotonic() + timeout
        while self.jobs.unfinished_tasks or self._builds_open:
            if time.monotonic() >= end:
                return False
            time.sleep(0.005)
        return True

    # ------------------------------------------------------------------------------------------ the worker
    def _loop(self) -> None:
        """The worker. Never dies (trading-safety L1 on 9dc69fe3): an error choosing the next job is logged, counted and
        retried after WORKER_RETRY_S; one job's error is logged and the job skipped."""
        while True:
            try:
                job = self._next()
            except Exception as exc:          # noqa: BLE001 - the worker goes on; `published` names it alive
                self.fail("worker", f"choosing the next job: {type(exc).__name__}: {exc}")
                time.sleep(WORKER_RETRY_S)
                continue
            try:
                if time.monotonic() - job.queued_at > _bar_s(job.tf) + DEFER_S:
                    self.counts["expired"] += 1
                    log.info("shadow scoring of %s expired (older than one %s bar): skipped", job.candidate_id, job.tf)
                else:
                    self.run(job)
            except Exception as exc:          # noqa: BLE001 - one job's failure is logged and skipped
                self.fail(job.candidate_id, f"{type(exc).__name__}: {exc}")
            finally:
                self._release(job)
                if job.candidate_id:
                    self.jobs.task_done()
                else:
                    self._built(job)

    def _next(self) -> Job:
        """The next job, at its turn (F1: nothing starts while an exploration pass runs). A gate's build first, as
        soon as no pass runs: a gated signal waits for it (GATE_WAIT_S). Else the oldest scoring job, DEFER_S after it
        was queued, one per pass end or per IDLE_S without one; a build queued while it waits goes before it."""
        with self.cv:
            while True:
                now = time.monotonic()
                if not self.in_pass and self.builds:
                    build = heapq.heappop(self.builds)[-1]
                    self._used_gap, self._last_turn = self.pass_ends, now
                    return build
                if self._held is None:
                    try:
                        self._held = self.jobs.get_nowait()
                    except queue.Empty:
                        pass
                wait = IDLE_S
                if self._held is not None and not self.in_pass:
                    gap = 0.0 if self.pass_ends != self._used_gap else self._last_turn + IDLE_S - now
                    wait = max(self._held.queued_at + DEFER_S - now, gap)
                    if wait <= 0:
                        job, self._held = self._held, None
                        self._used_gap, self._last_turn = self.pass_ends, now
                        return job
                self.cv.wait(timeout=wait)                 # a submit or a pass end wakes it

    def _built(self, job: Job) -> None:
        """A gate's build is done: its latency kept when it built the vector, its key no longer warming."""
        with self.lock:
            built = job.key in self.vectors
        if built:
            self.build_latency.append(time.monotonic() - job.queued_at)
            if job.deadline_ns and time.time_ns() > job.deadline_ns:
                self.counts["gate_build_late"] += 1
        self._warmed(job.key)
        with self.cv:
            self._builds_open -= 1

    def _release(self, job: Job) -> None:
        key = job.key
        with self.lock:
            if not job.candidate_id:
                self.build_frames.pop(key, None)
                return
            got = self.frames.get(key)
            if got is not None:
                if got[1] <= 1:
                    del self.frames[key]
                    self.tails.pop(key, None)
                else:
                    self.frames[key] = (got[0], got[1] - 1)

    def fail(self, candidate_id: str, why: str) -> None:
        self.counts["failed"] += 1
        self.error, self.error_at = f"{candidate_id}: {why}"[:300], time.time()
        log.warning("shadow scoring of %s failed (%s): skipped, nothing else changes", candidate_id, why)

    def count_only(self, arm_id: str) -> bool:
        """Whether sr-v2 reports this broker's `arm_id` with counts only (`count_only_for`, fixed at the engine's
        start): such a pair is never gated (`gate`). No disk read; never raises."""
        return arm_id in self.count_only_arms

    def _models(self) -> dict[str, tuple[ServedModel, ...]]:
        now = time.monotonic()
        if self.loaded_at is None or now - self.loaded_at >= RELOAD_S:
            models, problems = load_models(self.db, self.broker)   # raises: no models, retried at the next job
            self.models, self.loaded_at = models, now
            if problems and problems != self.problems:
                log.warning("shadow scoring: %d model row(s) refused: %s", len(problems), "; ".join(problems)[:800])
            self.problems = problems
        return self.models

    def _vector(self, job: Job) -> Snapshot | None:
        from goldbot.research import feature_snapshots as fs
        key = job.key
        built, snap = self.cached(*key)
        if not built:
            with self.lock:
                held = self.frames.get(key)
                frame = self.build_frames.get(key) if not job.candidate_id else None
                frame = frame if frame is not None else held[0] if held is not None else None
                tail = self.tails.get(key) if job.candidate_id else None
            if frame is None:
                raise RuntimeError("no 1m frame held for the decision")
            snap = fs.decision_features(with_tail(frame, tail), job.tf, job.decision)
            with self.lock:
                self.vectors[key] = snap
                while len(self.vectors) > VECTORS_KEPT:
                    self.vectors.popitem(last=False)
        return snap

    def run(self, job: Job) -> None:
        """Score one job (the worker; tests call it directly). Raises only to `_loop`, which logs and skips. A job
        without a candidate id only loads the models and builds the vector a gate waits for."""
        try:
            models = self._models().get(job.arm_id)
        except Exception as exc:              # noqa: BLE001 - an unreadable table scores nothing this round
            self.models = {}
            self.fail(job.candidate_id or job.arm_id, f"model table unreadable: {type(exc).__name__}")
            return
        if not job.candidate_id:
            if self.gating(job.arm_id, models or ()):
                self._vector(job)
            return
        if not models:
            self.counts["no_model"] += 1
            return
        decision_ns = int(job.decision.value)
        if all(decision_ns <= m.cutoff_ns for m in models):
            self.counts["not_scored"] += 1
            return
        snap = self._vector(job)
        if snap is None:
            self.fail(job.candidate_id, "no feature vector at the decision (too few bars)")
            return
        scored, skipped = score(models, snap, job.side, decision_ns, is_bound=bound(self.account_id, job.arm_id))
        if not scored:
            self.counts["not_scored"] += 1
            if skipped:
                log.info("shadow scoring of %s: no model scored (%s)", job.candidate_id, "; ".join(skipped)[:300])
            return
        try:
            write(self.db, job.candidate_id, decision_ns, snap, scored)
        except Exception:
            self.counts["write_failed"] += 1
            raise                                # `_loop` logs and counts it `failed`, as every job failure
        self.counts["scored"] += 1
        self.counts["scores"] += len(scored)

    def gating(self, arm_id: str, models: tuple[ServedModel, ...]) -> tuple[ServedModel, ...]:
        """The models a gate of this arm reads: sr-v4 only on a bound arm, else the generic `gating_models`."""
        return v4_models(models) if bound(self.account_id, arm_id) else gating_models(generic(models))

    def _warmed(self, key: tuple[str, int]) -> None:
        with self.lock:
            self.warming.discard(key)


def with_tail(minutes: pd.DataFrame, tail: pd.DataFrame | None) -> pd.DataFrame:
    """The engine's 1m frame joined with the minutes a 1m/5m arm decided on that it did not hold yet (a minute in
    both: the tail's, as the arm read it, `exploration._minutes`). A new frame; neither input is changed."""
    if tail is None or tail.empty:
        return minutes
    if minutes.empty:
        return tail.reset_index(drop=True)
    out = pd.concat([minutes, tail], ignore_index=True).drop_duplicates("ts_utc", keep="last")
    return out.sort_values("ts_utc", kind="stable").reset_index(drop=True)


def note_minutes(eng: Engine, ex: Exploration, through: pd.Timestamp, extra: list[pd.DataFrame]) -> None:
    """`exploration._minutes`: the minutes complete by `through` that its 1m/5m arms read beyond bars_1m (the unbuilt
    ticks' minutes, the fetched broker bars; later wins), kept for the candidates of that minute (`submit`). Feature
    parity 2026-12-07 (docs/data/feature-parity-2026-12-07.md): without them every 1m/5m vector missed the decision
    bar's last minute. Nothing is kept unless shadow scoring is on (trading-safety TS5: the tails are the scorer's
    only). At most TAILS_KEPT minutes are kept; never raises."""
    try:
        if not getattr(eng.cfg, "shadow_score", False):
            return
        frame = pd.concat(extra, ignore_index=True) if len(extra) > 1 else extra[0] if extra else pd.DataFrame()
        if not frame.empty:
            frame = frame.drop_duplicates("ts_utc", keep="last")
            frame = frame[frame["visible_at"] <= through].sort_values("ts_utc", kind="stable").reset_index(drop=True)
        ex.minute_tails[pd.Timestamp(through)] = frame
        while len(ex.minute_tails) > TAILS_KEPT:
            ex.minute_tails.pop(next(iter(ex.minute_tails)))
    except Exception as exc:                  # noqa: BLE001 - scoring never reaches the engine's path
        log.warning("shadow scoring: the minutes of %s not kept (%s)", through, type(exc).__name__)


def _bar_s(tf: str) -> float:
    from goldbot.config import tf_seconds
    try:
        return float(tf_seconds(tf))
    except Exception:                         # noqa: BLE001 - an unknown timeframe: a day
        return 86_400.0


def mark_pass(ex: Exploration | None, running: bool) -> None:
    """`exploration.on_pass` / `on_pass_slow` bracket their work with this (F1); never raises."""
    sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
    if sc is not None:
        try:
            sc.mark_pass(running)
        except Exception:                     # noqa: BLE001 - a mark never stops a pass
            log.warning("shadow scoring: pass mark failed")


def scorer(eng: Engine, ex: Exploration) -> ShadowScorer:
    """The block's scorer, started at first use."""
    sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
    if sc is None:
        sc = ShadowScorer(ex.db, ex.broker, account_id=str(eng.cfg.account_id),
                          count_only=frozenset(getattr(eng.cfg, "count_only_arms", None) or ()))
        ex.shadow_scorer = sc
    return sc


def submit(eng: Engine, ex: Exploration, arm: Arm, s: Pending, candidate_id: str, decision: pd.Timestamp) -> None:
    """The engine's one call (`exploration.candidate`, after the row is written): queue the candidate for scoring when
    shadow scoring is on and the arm trades gold. Returns nothing and never raises: no decision can depend on it."""
    try:
        if not eng.cfg.shadow_score or arm.instrument != GOLD:
            return
        from goldbot.engine.exploration import SUB_15M
        at = pd.Timestamp(decision).tz_convert("UTC")
        tail = ex.minute_tails.get(at) if arm.tf in SUB_15M else None
        sc = scorer(eng, ex)
        if arm.tf in SUB_15M and tail is None:
            sc.counts["tail_missing"] += 1
        sc.submit(Job(candidate_id=candidate_id, arm_id=arm.arm_id, tf=arm.tf, side=int(s.side),
                                   decision=at), eng.bars_1m, tail)
    except Exception as exc:                  # noqa: BLE001 - scoring never reaches the engine's path
        log.warning("shadow scoring: candidate %s not queued (%s)", candidate_id, type(exc).__name__)


# ---------------------------------------------------------------------------------------------- the demo gate
class GateVerdict(FrozenRecord):
    """The gate's answer for one candidate: kept by the model, or rejected and then sampled (sent anyway, propensity
    EXPLORE_P) or refused."""
    keep: bool
    sample: bool
    score: float
    model_version: str
    propensity: float | None = None          # EXPLORE_P on every rejected candidate
    u: float | None = None                   # the draw (`explore_u(candidate_id)`), journalled (F6)
    # the sr-v4 gate (`v4_gate`): a fail-closed refusal names why (refused `model_gate:stale:<why>`, propensity 0, no
    # draw); a decided one carries ĝ and cost(x) for the journal
    stale: str | None = None
    ghat: float | None = None
    cost_x: float | None = None


def may_gate(spec_version: str, oos_edge: float | None) -> bool:
    """One stored filter may gate: a spec in GATE_SPECS and its own walk-forward does not speak against it. No OOS
    read (None: too few rows) gates, "serve as soon as fitted", and model_watch judges it on its served scores
    (`self_retrain.watch_served`); an edge below 0 R, or one that cannot be parsed (NaN, trading-safety LOW 1 on #536:
    unverified is not unread), never gates. A spec in GATE_HOOK_PENDING never gates (sr-v4 until Phase B)."""
    return spec_version in GATE_SPECS and spec_version not in GATE_HOOK_PENDING and (oos_edge is None or oos_edge >= 0)


def gating_models(models: tuple[ServedModel, ...]) -> tuple[ServedModel, ...]:
    """The models that may gate (`may_gate`)."""
    return tuple(m for m in models if may_gate(m.spec_version, m.oos_edge))


def arm_gateable(arm: Arm) -> bool:
    """The arm-level half of `gate_applies` (no engine, no signal): a gold strategy or learning arm on a 15m+
    timeframe, not a control, replay_only or spec control, not under an open pre-registered read (GATE_EXEMPT)."""
    from goldbot.research.arm_rules_spec import SPEC_CONTROL
    spec = arm.spec
    # a DP arm's entries are the deep policy's (G5), an RL arm's rl-v1's (card 7), a GEO row's geo-v1's (S3 carry-over:
    # never gated, never in the gate-eligible count)
    return arm.instrument == GOLD and arm.tf not in GATE_EXCLUDED_TFS and spec.role in GATED_ROLES \
        and arm.control_share is None and spec.control_mode != "replay_only" and spec.rule != SPEC_CONTROL \
        and arm.arm_id not in GATE_EXEMPT and not spec.policy_row


def gate_eligible_arms(accounts: Any, *, sr_v4_bound: bool = False) -> dict[str, frozenset[str]]:
    """Per broker, the arms a filter can gate today (health's served count, quant C3 on #536): on an enabled demo
    account with `model_gate` and exploration, `arm_gateable` and able to send (not retired in the spec or
    entry-refused, unless the account's learning cohort names it). Every such account's broker is a key, so a broker
    with no eligible arm reads as an empty set, never as missing. By default the GENERIC gate's arms: a pair SR_V4_GATED
    binds is left out (sr-v2 never gates it, prereg rev 7 (1)); `sr_v4_bound=True` returns only those pairs' arms (the
    sr-v4 gate's). A count-only pair (`self_retrain.count_only_arms` over the same accounts) is never gated (`gate`),
    so it is left out too. Read-only (the spec and accounts files)."""
    from goldbot.engine import exploration
    from goldbot.research.self_retrain import count_only_arms
    accounts = list(accounts)
    counted = count_only_arms([a for a in accounts if a.enabled])
    out: dict[str, set[str]] = {}
    for acc in accounts:
        if not (acc.enabled and acc.model_gate and acc.mode == "demo" and acc.exploration.enabled):
            continue
        cfg = exploration.config_for(acc, demote_faults=True)
        mine = out.setdefault(str(acc.broker), set())
        if cfg is None:
            continue
        cohort = frozenset(cfg.cohort.arms) if cfg.cohort is not None else frozenset()
        blocked = set(exploration.spec_retired(cfg)) | set(exploration.entry_refused(cfg))
        never = counted.get(str(acc.broker), frozenset())
        mine |= {a.arm_id for a in cfg.arms if arm_gateable(a) and (a.arm_id not in blocked or a.arm_id in cohort)
                 and bound(str(acc.account_id), a.arm_id) is sr_v4_bound and a.arm_id not in never}
    return {b: frozenset(a) for b, a in out.items()}


def explore_u(candidate_id: str) -> float:
    """The candidate's seeded exploration draw in [0, 1): SHA-256 of a salted id (independent of `exploration.draw`)."""
    import hashlib
    return int(hashlib.sha256(f"model_explore|{candidate_id}".encode()).hexdigest()[:13], 16) / float(16 ** 13)


def count_only_for(accounts: Any, broker: str) -> frozenset[str]:
    """`broker`'s arms sr-v2 reports with counts only and never judges (`self_retrain.count_only_arms` over the
    enabled `accounts`, as the weekly job's), for EngineConfig.count_only_arms at the engine's start. An error is
    logged and gives the empty set: the gate then decides as before (no pair is let through unfiltered on a guess).
    Never raises."""
    try:
        from goldbot.research import self_retrain
        got = self_retrain.count_only_arms([a for a in accounts if a.enabled])
        return frozenset(got.get(broker, frozenset()))
    except Exception as exc:                  # noqa: BLE001 - fail safe: gated as before
        log.warning("model gate: count-only arms not read at start (%s): none, the gate decides as before",
                    type(exc).__name__)
        return frozenset()


def gate_applies(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Static eligibility (module docstring): the account's flag on a demo engine, a gold strategy or learning arm's
    first unit (`arm_gateable`); never a control, replay_only, an arm under an open pre-registered read or a pyramid
    add. The demo predicate is read again at the gate."""
    return bool(eng.cfg.model_gate) and eng.cfg.mode == "demo" and arm_gateable(arm) and s.group_id is None


def gate_waits(eng: Engine, ex: Exploration, s: Pending, now: pd.Timestamp) -> bool:
    """True while a gated signal should stay queued for its vector (at most GATE_WAIT_S after its bar close); never
    raises (an error: no wait, the gate then fails open)."""
    try:
        from goldbot.engine import long_bars
        arm = ex.arms[s.arm_id]
        if not gate_applies(eng, arm, s) or not GATE_SPECS or now >= s.bar_ts + pd.Timedelta(seconds=GATE_WAIT_S):
            return False
        if not v4_applies(eng, arm) and scorer(eng, ex).count_only(arm.arm_id):
            return False                      # never gated (`gate`): nothing to wait for
        decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
        return scorer(eng, ex).prewarm(arm.arm_id, arm.tf, decision, eng.bars_1m,
                                       deadline=s.bar_ts + pd.Timedelta(seconds=GATE_WAIT_S))
    except Exception as exc:                  # noqa: BLE001 - never holds an entry on an error
        log.warning("model gate: no wait for %s (%s)", s.arm_id, type(exc).__name__)
        return False


def gate(eng: Engine, ex: Exploration, arm: Arm, s: Pending, candidate_id: str) -> GateVerdict | None:
    """The candidate's verdict from its arm's gating model, or None: not gated (off, not eligible, a count-only pair,
    no gating model, not demo) or a fail-open (no vector in time, an error). Never raises; reads only the cached vector.

    A count-only pair (`ShadowScorer.count_only`, `self_retrain.count_only_arms`) is never gated
    (prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5, quant C7: "sr-v2 reports vantage pairs of the
    seven with counts only and never judges them while this cohort or rl-v1 C runs"; trading-safety ruling on the
    config PR): a filter of a pair that is never judged does not decide its entries. Its candidates are still scored
    and logged (`load_models` and `score` are unchanged)."""
    if v4_applies(eng, arm):
        return v4_gate(eng, ex, arm, s, candidate_id)
    sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
    try:
        if sc is None or not GATE_SPECS or not gate_applies(eng, arm, s) or sc.count_only(arm.arm_id):
            return None
        models = gating_models(generic(sc.models.get(arm.arm_id, ())))
        if not models:
            return None
        from goldbot.engine import cost_probe, long_bars
        if not cost_probe.demo_now(eng):
            return None
        decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
        _built, snap = sc.cached(arm.tf, int(decision.value))
        if snap is None:
            return _open(sc, candidate_id, "no feature vector in time")
        scored, _skipped = score(models, snap, s.side, int(decision.value))
        head = next((x for x in scored if x.primary), None)
        if head is None:
            return _open(sc, candidate_id, "no gating model could score it")
        model = next(m for m in models if m.model_version == head.model_version).model
        if head.score >= float(model.tau):
            sc.counts["gate_kept"] += 1
            return GateVerdict(keep=True, sample=False, score=head.score, model_version=head.model_version)
        u = explore_u(candidate_id)
        sample = u < EXPLORE_P
        sc.counts["gate_sampled" if sample else "gate_refused"] += 1
        return GateVerdict(keep=False, sample=sample, score=head.score, model_version=head.model_version,
                           propensity=EXPLORE_P, u=u)
    except Exception as exc:                  # noqa: BLE001 - fail open: the existing rule decides
        return _open(sc, candidate_id, f"{type(exc).__name__}: {exc}") if sc is not None else None


# ---------------------------------------------------------------------------------------------- the sr-v4 gate
def v4_applies(eng: Engine, arm: Arm) -> bool:
    """The sr-v4 gate decides this arm's entries: the account's `model_gate` flag on a demo engine (the same three-layer
    demo-only switch as the generic gate) and (account, arm) in SR_V4_GATED. Pyramid adds and everything else are
    then refused inside `v4_gate` unless it keeps them."""
    return bool(eng.cfg.model_gate) and eng.cfg.mode == "demo" and bound(str(eng.cfg.account_id), arm.arm_id)


def v4_gate(eng: Engine, ex: Exploration, arm: Arm, s: Pending, candidate_id: str) -> GateVerdict:
    """Phase B (prereg rev 7 (2), (3), (8); signed design 2026-11-30): keep iff "ĝ − cost(x) > 0 with the live cost(x)
    of §2", ĝ the linear predictor (`LogitModel.margin_row`), cost(x) = `sr_v4.live_cost_x` on the inputs of
    `sr_v4_inputs`. Refuse by default: "missing, stale or refused model, missing vector, missing or stale cost input,
    suspension: no entry, model_gate:stale", never the pre-model rule; any error refuses the same way. A refusal has
    propensity 0, no explore draw and never reaches the RiskGate. Only a model-rejected candidate of a LIVE gate is
    drawn: u < explore_p sends it as an explore sample (propensity explore_p). No pyramid add is sent while gated.

    The suspension is read FIRST, with the candidate's recorded decision (trading-safety L1): a candidate decided
    before a suspension is refused `stale:suspended` on any later pass, never replayed as kept, and its row is not
    written again. ĝ is computed as soon as the model is chosen, before the suspension and cost reads (quant R1), and
    every stale refusal records ĝ, cost(x) when it was computed and every cost input read so far, so the harm watch
    reads v0's decision on the recorded numbers (`sr_v4_harm.recorded_keep`). A candidate seen again (a later pass, a
    restart) otherwise gets its recorded decision. The priors cost(x) is priced with must be bit-equal to the fit's
    (`sr_v4.cost_priors_sha256` in sr_v4_serving_params, quant N1), else `stale:cost_model`. Never raises; never
    counts `gate_fail_open`."""
    from goldbot.engine import sr_v4_inputs as V
    sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
    account, arm_id = str(eng.cfg.account_id), arm.arm_id
    decision_ns = 0
    model_version: str | None = None
    seen: dict[str, Any] = {}                 # the cost inputs (and ĝ, cost(x)) read so far: a stale row records them
    held = {"suspended": False}               # the pair's suspension, read first: every refusal of it says so

    def stale(why: str, detail: str = "", *, record: bool = True) -> GateVerdict:
        if held["suspended"] and why != "suspended":
            why, detail = "suspended", f"(and {why} {detail})"
        if sc is not None:
            sc.counts["gate_stale"] += 1
            sc.error, sc.error_at = f"sr-v4 gate {candidate_id}: {why} {detail}"[:300], time.time()
        log.warning("sr-v4 gate refused %s (%s %s): stale %s %s", candidate_id, account, arm_id, why, detail[:200])
        try:
            if record and sc is not None and decision_ns:
                V.record(sc.db, V.Decision(candidate_id=candidate_id, account=account, arm=arm_id,
                                           model_version=model_version, decision_ns=decision_ns, outcome="stale",
                                           reason=why, keep=False, propensity=0.0, **seen))
        except Exception as exc:              # noqa: BLE001 - the refusal stands whether or not it is recorded
            log.warning("sr-v4 gate: stale refusal of %s not recorded (%s)", candidate_id, type(exc).__name__)
        return GateVerdict(keep=False, sample=False, score=math.nan, model_version=model_version or "",
                           propensity=0.0, stale=why, ghat=seen.get("ghat"), cost_x=seen.get("cost_x"))

    try:
        from goldbot.engine import cost_probe, long_bars
        decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
        decision_ns = int(decision.value)
        if sc is None:
            return stale("no_scorer")
        with sc.db.read() as conn:
            before = V.recorded(conn, candidate_id)
            held["suspended"] = V.suspended(conn, account, arm_id)
        if before is not None:
            if held["suspended"]:
                model_version = before.model_version
                return stale("suspended", "decided before the suspension: not replayed", record=False)
            return _replayed(sc, before)
        if s.group_id is not None:
            return stale("pyramid_add")                   # no adds on the arm while gated
        if not arm_gateable(arm):
            return stale("not_gateable")
        if not cost_probe.demo_now(eng):
            return stale("not_demo")
        if sc.loaded_at is None:
            return stale("models_not_loaded")
        snap_built, snap = sc.cached(arm.tf, decision_ns)
        served = v4_models(sc.models.get(arm_id, ()))
        if not served:
            return stale("no_model")
        if snap is None:
            return stale("no_vector", "built, too few bars" if snap_built else "not built in time")
        usable = tuple(m for m in served if decision_ns > m.cutoff_ns and snap.feature_version in m.feature_versions)
        head = primary(usable, is_bound=True)
        if head is None:
            return stale("model_refused", "in sample or feature version not trained on")
        model_version = head.model_version
        from goldbot.config import load_settings
        from goldbot.research import self_retrain as sr
        from goldbot.research import sr_v4
        from goldbot.research.sr_v4_live import engine_hold_s
        ghat = float(head.model.margin_row(sr.design_row(snap.features, int(s.side))))
        hold_s = float(engine_hold_s(np.array([int(s.hold_bars) - 1]), arm.tf)[0])   # = hold_bars x tf (_pending)
        seen.update(ghat=ghat if math.isfinite(ghat) else None, side=int(s.side), stop_dist=float(s.stop_usd),
                    max_hold_s=hold_s)
        explore_p = float(load_settings().research.self_retrain_v4.explore_p)
        dc = sr_v4.DecisionCost()
        with sc.db.read() as conn:
            params = V.serving_params(conn, head.model_version, decision_ns)
            seen.update(night_share=params.night_share_v0)
            slip = V.live_slip(conn, sc.broker, decision)
            seen.update(slip_row_ids=",".join(str(i) for i in slip.row_ids), slip_per_leg=slip.per_leg_usd)
            rate = V.dtb3(conn, decision)
            seen.update(dtb3_value_date=rate.value_date, dtb3_pct=rate.rate_pct)
        quote = V.decision_quote(eng.bars_1m, decision)
        seen.update(spread_dec=quote.spread_usd, price_dec=quote.mid, quote_age_s=quote.age_s)
        row = pd.DataFrame({"side": [float(s.side)], "stop_dist": [float(s.stop_usd)],
                            "spread_dec_usd": [quote.spread_usd], "price_dec": [quote.mid],
                            "dtb3_pct": [rate.rate_pct], "max_hold_s": [hold_s], "decision_utc": [decision]})
        cost = float(sr_v4.live_cost_x(row, night_share=params.night_share_v0, slip_ub95_usd=slip.per_leg_usd,
                                       dc=dc)[0])
        seen.update(cost_x=cost if math.isfinite(cost) else None)
        if held["suspended"]:
            return stale("suspended")                     # ĝ and cost(x) recorded: v0 keeps scoring (K2)
        if params.cost_priors_sha != sr_v4.cost_priors_sha256(dc):
            return stale("cost_model", "the gate's DecisionCost priors are not the fit's")
        if not (math.isfinite(ghat) and math.isfinite(cost)):
            return stale("non_finite", f"ghat {ghat}, cost {cost}")
        if cost < 0:
            return stale("cost_negative", f"{cost}")      # cost(x) >= 0, never a credit
        m = ghat - cost
        keep = math.isfinite(m) and m > 0
        u = None if keep else explore_u(candidate_id)
        sample = u is not None and u < explore_p
        d = V.Decision(candidate_id=candidate_id, account=account, arm=arm_id, model_version=head.model_version,
                       decision_ns=decision_ns, outcome="kept" if keep else "explore" if sample else "rejected",
                       **seen, keep=keep, propensity=1.0 if keep else explore_p, explore_u=u)
        got = V.record(sc.db, d)
        try:
            V.keep_rate_breaker(sc.db, account=account, arm=arm_id, model_version=head.model_version,
                                keep_share_2017_v0=params.keep_share_2017_v0)
        except Exception as exc:              # noqa: BLE001 - this decision stands; the next one reads the table
            log.warning("sr-v4 keep-rate breaker not evaluated (%s)", type(exc).__name__)
        return _replayed(sc, got)
    except V.InputStale as exc:
        return stale(exc.why, str(exc))
    except Exception as exc:                  # noqa: BLE001 - refuse by default, never fail open
        return stale("error", f"{type(exc).__name__}: {exc}")


def _replayed(sc: ShadowScorer, d: Any) -> GateVerdict:
    """The verdict of a recorded decision (`sr_v4_inputs.Decision`), counted like a fresh one."""
    if d.outcome == "stale":
        sc.counts["gate_stale"] += 1
        return GateVerdict(keep=False, sample=False, score=math.nan, model_version=d.model_version or "",
                           propensity=0.0, stale=str(d.reason or "recorded"))
    p = 1.0 / (1.0 + math.exp(-float(d.ghat)))
    if d.outcome == "kept":
        sc.counts["gate_kept"] += 1
        return GateVerdict(keep=True, sample=False, score=p, model_version=str(d.model_version), propensity=1.0,
                           ghat=d.ghat, cost_x=d.cost_x)
    sample = d.outcome == "explore"
    sc.counts["gate_sampled" if sample else "gate_refused"] += 1
    return GateVerdict(keep=False, sample=sample, score=p, model_version=str(d.model_version),
                       propensity=float(d.propensity), u=d.explore_u, ghat=d.ghat, cost_x=d.cost_x)


def cap_refused(eng: Engine, ex: Exploration, gv: GateVerdict, candidate_id: str, why: str) -> None:
    """Rev 7 (3): an sr-v4 kept or explore candidate that a later check (a cohort cap, a room, the RiskGate) refused
    is logged `cap_refused` with its propensity (already on its decision row). Never raises."""
    sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
    try:
        if sc is not None and gv.stale is None and (gv.keep or gv.sample):
            from goldbot.engine import sr_v4_inputs as V
            V.mark_cap_refused(sc.db, candidate_id, why)
    except Exception as exc:                  # noqa: BLE001 - logging only
        log.warning("sr-v4 gate: cap_refused of %s not recorded (%s)", candidate_id, type(exc).__name__)


def _open(sc: ShadowScorer, candidate_id: str, why: str) -> GateVerdict | None:
    """A fail-open: counted, published and logged; None (the existing rule decides)."""
    sc.counts["gate_fail_open"] += 1
    sc.error, sc.error_at = f"gate {candidate_id}: {why}"[:300], time.time()
    log.warning("model gate failed open for %s (%s): the existing rule decides", candidate_id, why)
    return None


def published(eng: Engine) -> dict[str, Any]:
    """For the engine state file: the gold book's scoring counts, the models served and refused, and the last failure
    while it is recent. Nothing until a candidate was queued. Never raises (trading-safety L1 of #463): a failure
    publishes `error`, like `_throttle_state`, and never skips the state, risk or orders write."""
    try:
        ex = getattr(getattr(eng, "primary", None), "exploration", None) or getattr(eng, "exploration", None)
        sc: ShadowScorer | None = getattr(ex, "shadow_scorer", None)
        if sc is None:
            return {}
        # queued: the scoring jobs waiting, the one the worker holds through its deferral included (+1)
        # today: the DAILY counts of the current UTC day (`Counts`), the ones health sr_v4_gate judges as rates
        out: dict[str, Any] = {**sc.counts, "today": {"day": sc.counts.day, **sc.counts.today},
                               "queued": sc.jobs.qsize() + (sc._held is not None),
                               "gate_builds": len(sc.builds), "frames": len(sc.frames),
                               "build_frames": len(sc.build_frames), "worker_alive": sc.thread.is_alive(),
                               "models": sum(len(m) for m in sc.models.values()), "refused_models": len(sc.problems)}
        lat = sorted(sc.build_latency.copy())   # one C-level copy: the worker may append meanwhile (TS-N1)
        if lat:
            out |= {"gate_build_n": len(lat), "gate_build_p50_s": round(lat[len(lat) // 2], 3),
                    "gate_build_p95_s": round(lat[min(len(lat) - 1, math.ceil(0.95 * len(lat)) - 1)], 3)}
        if sc.error is not None and sc.error_at is not None and time.time() - sc.error_at <= ERROR_WINDOW_S:
            out |= {"last_error": sc.error, "last_error_at": float(sc.error_at)}
        return {"shadow_scoring": out}
    except Exception as exc:                  # noqa: BLE001 - reporting only
        log.exception("shadow scoring state not published")
        return {"shadow_scoring": {"error": type(exc).__name__}}
