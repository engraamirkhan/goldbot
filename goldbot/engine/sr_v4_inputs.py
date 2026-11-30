"""sr-v4 Phase B: the gate's aux.db tables and their readers (signed design 2026-11-30, quant + trading-safety;
docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md rev 7 items (2), (7), (8), (9)).

The gate (`shadow_scoring.v4_gate`) keeps a candidate of a bound (account, arm) iff "ĝ − cost(x) > 0 with the live
cost(x) of §2", and "a missing or stale input fails closed (§6)": no entry, `model_gate:stale:<why>`, never the
pre-model rule. This module holds what the gate reads besides the model and the vector, and nothing else decides
here:

* Tables (append-only, created with CREATE TABLE IF NOT EXISTS by `ensure_schema`; every write is one transaction of
  INSERT OR IGNORE, so a row once written is never changed):
  - `sr_v4_gate_suspended(account, arm, model_version, reason, trigger, written_ns)`: "any row for (account, arm) =>
    refuse ... Cleared only by manual config + restart" (UPDATE/DELETE refused by triggers, trading-safety L3).
    Written by the H-v0 harm watch (another lane) and by the keep-rate ceiling breaker here (`suspend`). The gate reads
    it before it replays a recorded decision (trading-safety L1).
  - `sr_v4_serving_params`, `sr_v4_live_slip`, `sr_v4_dtb3`: the cost lane's tables (goldbot/ops/sr_v4_cost_inputs.py
    writes them, from the fit record, `replay_costs_v2(before=session_start)` and FRED); the CREATE statements here are
    character for character its `DDL` (UPDATE/DELETE triggers included), so either side may create them first. The gate
    reads v0's night_share from serving_params ("an insert-only sidecar equal to the fit record"); from the slip table
    ONLY the "<session>:per_leg" row of the decision's own session day (max(0.15, (entry + the dearest exit leg) / 2),
    "<session>:<leg>" rows are audit); DTB3 "by asof_join on available_utc <= decision", "stale when its value_date is
    more than 7 days before session start".
  - `sr_v4_ceiling_baseline(model_version PK, keep_share_2017_v0, fit_record_sha256, written_ns)`: v0's 2017 keep
    share from the fit record (`<arm>.json` keep_share_2017_v0), the keep-rate ceiling's baseline (rev 7 (7)). Missing
    => refuse (the breaker cannot run without it). Insert-only (`write_baseline`).
  - `sr_v4_gate_decisions(candidate_id PK, ...)`: every bound candidate's decision with its recorded cost inputs
    ("Every scored candidate records its cost inputs, and the forward read and harm tests use the recorded values"),
    its side, stop and hold (quant N4); a stale row keeps ĝ and every input read before the refusal (quant R1).
    Keyed by candidate id, so a candidate is decided once, across restarts (`recorded`); `cap_refused` is the one
    column written after the row (once, where NULL): a kept or explore candidate a cap later refused (rev 7 (3)).
* Readers raise `InputStale(why)` on anything they cannot vouch for: a missing row, a value out of range or not
  finite, two rows naming different fit records, a row computed after the decision, an unreadable table. Staleness is evaluated at each
  decision (no cache). No defaults and no fallbacks: no previous-day slippage, no default rate, no prior in place of
  a missing cell.

Timestamps are int64 epoch ns (`written_ns`, `computed_utc`, `available_utc`, `fetched_utc`, `decision_ns`); days are
"YYYY-MM-DD" text (`session_day`, `value_date`).
"""
from __future__ import annotations

import math
import re
import sqlite3
import struct
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord, load_record
from goldbot.db.connection import now_ns
from goldbot.db.sr_v4_tables import COST_DDL, SCHEMA, SLIP_SPEC  # the one CREATE source, re-exported

if TYPE_CHECKING:
    from goldbot.db import Database

TABLES: tuple[str, ...] = ("sr_v4_gate_suspended", "sr_v4_serving_params", "sr_v4_live_slip", "sr_v4_dtb3",
                           "sr_v4_ceiling_baseline", "sr_v4_gate_decisions")
PER_LEG = "per_leg"                         # the slip row the gate reads: "<session>:per_leg"
SLIP_FLOOR_USD = 0.15                       # the r2 prior: the per_leg row is max(0.15, ...), so a lower one is corrupt

STALE_QUOTE = pd.Timedelta(minutes=5)       # ruling 1 (sr_v4.STALE_QUOTE): "quote <= 5 min"
DTB3_MAX_AGE = pd.Timedelta(days=7)         # rev 7 (8): value_date more than 7 d before session start is stale
DTB3_RANGE = (0.0, 20.0)                    # signed design guard: a 3-month bill rate in [0, 20] %
# signed design guard "slip in [0, cost-model ceiling]": the r2 leg table charges max(0, ub95) per leg in USD/oz
# (execution/costs.leg_slippage_table); a per-leg charge above this is a corrupt row, refused. The floor ("and >= the
# history-fit pooled value", the r2 prior) is applied by `sr_v4.live_cost_x` as max(prior, charge), never a refusal
SLIP_CEILING_USD = 5.0
CEILING_WINDOW = 50                         # rev 7 (7): kept share over the trailing 50 decisions
CEILING_MULT, CEILING_FLOOR = 10.0, 0.10    # ... > max(10 x v0's 2017 keep share, 0.10) fails closed (K5)
_SHA = re.compile(r"[0-9a-f]{64}")
Outcome = Literal["kept", "rejected", "explore", "stale"]
LIVE_OUTCOMES: tuple[str, ...] = ("kept", "rejected", "explore")   # a decision the model made (the ceiling's count)


class InputStale(RuntimeError):
    """An input the gate cannot vouch for: the candidate is refused `model_gate:stale:<why>`."""

    def __init__(self, why: str, detail: str = "") -> None:
        super().__init__(f"{why}: {detail}" if detail else why)
        self.why = why


class ServingParams(FrozenRecord):
    model_version: str
    night_share_v0: float
    live_costs_sha: str
    fit_record_sha256: str
    cost_priors_sha: str                # the fit's sr_v4.cost_priors_sha256 (quant N1): the gate's own must equal it
    keep_share_2017_v0: float           # from sr_v4_ceiling_baseline
    written_ns: int


class SlipRead(FrozenRecord):
    """The decision's per-leg slippage: its broker's "<session>:per_leg" row of its own session day (the cost lane's
    max(0.15, (entry + the dearest exit leg) / 2), `sr_v4_live.LiveSlip.per_leg`'s rule), with its rowid."""
    broker: str
    session_day: str
    session: str
    per_leg_usd: float
    row_ids: tuple[int, ...]


class Dtb3Read(FrozenRecord):
    rate_pct: float
    value_date: str


class Quote(FrozenRecord):
    spread_usd: float
    mid: float
    age_s: float


class Decision(FrozenRecord):
    """One bound candidate's decision and the inputs it was taken on (a row of `sr_v4_gate_decisions`)."""
    candidate_id: str
    account: str
    arm: str
    model_version: str | None
    decision_ns: int
    outcome: Outcome
    reason: str | None = None
    side: int | None = None             # the candidate's own cost(x) inputs (quant N4): side, stop (USD), hold (s)
    stop_dist: float | None = None
    max_hold_s: float | None = None
    spread_dec: float | None = None
    price_dec: float | None = None
    quote_age_s: float | None = None
    slip_row_ids: str | None = None
    slip_per_leg: float | None = None
    dtb3_value_date: str | None = None
    dtb3_pct: float | None = None
    night_share: float | None = None
    cost_x: float | None = None
    ghat: float | None = None
    keep: bool = False
    propensity: float = 0.0
    explore_u: float | None = None
    cap_refused: str | None = None


_DECISION_COLS = tuple(Decision.model_fields)


# ---------------------------------------------------------------------------------------------- schema
def ensure_schema(db: Database) -> None:
    """Create the tables (idempotent). Readers never create: a missing table reads as unreadable (refuse)."""
    with db.write() as conn:
        for stmt in SCHEMA:
            conn.execute(stmt)


def guard_ready(con: sqlite3.Connection) -> bool:
    """The sr-v4 gate's fail-closed guard is in place on this aux.db: every table it reads and writes exists (the
    engine creates them when its scorer starts). ops/checks/learning.gating_sr_models counts it as the coverage of a
    bound sr-v4 filter, which model_watch never reads (rev 7 (9))."""
    try:
        have = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return False
    return set(TABLES) <= have


def _finite(v: Any, what: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError) as exc:
        raise InputStale(what, f"not a number ({v!r})") from exc
    if not math.isfinite(f):
        raise InputStale(what, f"not finite ({f})")
    return f


def _q(conn: sqlite3.Connection, sql: str, args: tuple[object, ...]) -> list[tuple[Any, ...]]:
    try:
        return [tuple(r) for r in conn.execute(sql, args).fetchall()]
    except sqlite3.Error as exc:
        raise InputStale("unreadable", f"{type(exc).__name__}: {exc}") from exc


# ---------------------------------------------------------------------------------------------- readers
def suspended(conn: sqlite3.Connection, account: str, arm: str) -> bool:
    """Any `sr_v4_gate_suspended` row for (account, arm), whatever its model version. Unreadable raises InputStale
    (the caller refuses)."""
    return bool(_q(conn, "SELECT 1 FROM sr_v4_gate_suspended WHERE account = ? AND arm = ? LIMIT 1", (account, arm)))


def serving_params(conn: sqlite3.Connection, model_version: str, decision_ns: int) -> ServingParams:
    """The model's serving params and ceiling baseline, both written at or before the decision and from the same fit
    record (equal fit_record_sha256), every value in range: night_share and the 2017 keep share in [0, 1], the shas 64
    hex. Missing => InputStale("no_serving_params" / "no_ceiling_baseline")."""
    rows = _q(conn, "SELECT model_version, night_share_v0, live_costs_sha, fit_record_sha256, cost_priors_sha, "
                    "written_ns FROM sr_v4_serving_params WHERE model_version = ?", (model_version,))
    if not rows:
        raise InputStale("no_serving_params", model_version)
    mv, ns, lsha, fsha, csha, wns = rows[0]
    base = _q(conn, "SELECT keep_share_2017_v0, fit_record_sha256, written_ns FROM sr_v4_ceiling_baseline "
                    "WHERE model_version = ?", (model_version,))
    if not base:
        raise InputStale("no_ceiling_baseline", model_version)
    k17, bsha, bns = base[0]
    night, keep17 = _finite(ns, "serving_params_night_share"), _finite(k17, "ceiling_baseline_value")
    if not (0.0 <= night <= 1.0 and 0.0 <= keep17 <= 1.0):
        raise InputStale("serving_params_range", f"night_share {night}, keep_share_2017 {keep17}")
    if not (_SHA.fullmatch(str(lsha)) and _SHA.fullmatch(str(fsha)) and _SHA.fullmatch(str(csha))):
        raise InputStale("serving_params_sha", "live_costs_sha / fit_record_sha256 / cost_priors_sha not 64 hex")
    if str(bsha) != str(fsha):
        raise InputStale("ceiling_baseline_fit_record", "baseline and serving params name other fit records")
    if int(wns) > decision_ns or int(bns) > decision_ns:
        raise InputStale("serving_params_after_decision", model_version)
    return ServingParams(model_version=str(mv), night_share_v0=night, live_costs_sha=str(lsha),
                         fit_record_sha256=str(fsha), cost_priors_sha=str(csha), keep_share_2017_v0=keep17,
                         written_ns=int(wns))


def insert_baseline(conn: sqlite3.Connection, *, model_version: str, keep_share_2017_v0: float,
                    fit_record_sha256: str, written_ns: int) -> bool:
    """Insert v0's 2017 keep share from its fit record (`<arm>.json` keep_share_2017_v0; fit_record_sha256 the sha256
    of that file's bytes, as in sr_v4_serving_params) on the caller's transaction. Insert-only: a row already present
    is never changed, and one with other values (bit for bit) raises ValueError; a value not finite in [0, 1] or a
    malformed sha raises. True when the row is new."""
    k = keep_share_2017_v0
    if isinstance(k, bool) or not isinstance(k, (int, float)) or not (math.isfinite(k) and 0.0 <= k <= 1.0) \
            or not _SHA.fullmatch(str(fit_record_sha256)):
        raise ValueError(f"ceiling baseline {model_version}: keep share {k!r} / sha {fit_record_sha256!r} refused")
    new = conn.execute("INSERT OR IGNORE INTO sr_v4_ceiling_baseline VALUES (?, ?, ?, ?)",
                       (model_version, float(k), fit_record_sha256, int(written_ns))).rowcount == 1
    got = conn.execute("SELECT keep_share_2017_v0, fit_record_sha256 FROM sr_v4_ceiling_baseline "
                       "WHERE model_version = ?", (model_version,)).fetchone()
    if got is None or struct.pack("<d", float(got[0])) != struct.pack("<d", float(k)) \
            or str(got[1]) != fit_record_sha256:
        raise ValueError(f"ceiling baseline {model_version}: already recorded with other values (insert-only)")
    return new


def write_baseline(db: Database, *, model_version: str, keep_share_2017_v0: float, fit_record_sha256: str) -> bool:
    """`insert_baseline` in its own transaction (a refusal rolls it back)."""
    with db.write() as conn:
        return insert_baseline(conn, model_version=model_version, keep_share_2017_v0=keep_share_2017_v0,
                               fit_record_sha256=fit_record_sha256, written_ns=now_ns())


def session_of(decision: pd.Timestamp) -> tuple[str, str]:
    """(session day, session) of a decision: the r2 labeller's day (`exploration_data.session_day`, the 17:00 New
    York roll) and the leg table's session label (`calendar.DEFAULT_SESSIONS`)."""
    from goldbot.data.calendar import DEFAULT_SESSIONS
    from goldbot.research.exploration_data import session_day
    day = str(session_day(decision))
    return day, str(np.asarray(DEFAULT_SESSIONS.session_label(pd.DatetimeIndex([decision])))[0])


def live_slip(conn: sqlite3.Connection, broker: str, decision: pd.Timestamp) -> SlipRead:
    """The broker's "<session>:per_leg" row of the decision's own session day (never another day's, never an audit
    leg row): finite in [SLIP_FLOOR_USD, SLIP_CEILING_USD] (the history-fit prior is its floor), n_fills >= 0,
    computed at or before the decision, its input sha "<SLIP_SPEC>:<sha256>" (a row of another cost spec is never
    read as this one, trading-safety L2). Anything else raises InputStale."""
    day, session = session_of(decision)
    key = f"{session}:{PER_LEG}"
    rows = _q(conn, "SELECT rowid, charge_usd, n_fills, computed_utc, input_sha FROM sr_v4_live_slip "
                    "WHERE broker = ? AND session_day = ? AND session_leg = ?", (broker, day, key))
    if not rows:
        raise InputStale("no_slip", f"{broker} {day} {key}")
    rid, charge, n, computed, sha = rows[0]
    c = _finite(charge, "slip_value")
    if not SLIP_FLOOR_USD <= c <= SLIP_CEILING_USD:
        raise InputStale("slip_range", f"{key} {c}")
    if n is None or int(n) < 0:
        raise InputStale("slip_range", f"{key} n_fills {n}")
    if int(computed) > int(decision.value):
        raise InputStale("slip_after_decision", f"{broker} {day} {key}")
    if not sha:
        raise InputStale("slip_no_input_sha", key)
    spec, _, digest = str(sha).partition(":")
    if spec != SLIP_SPEC or not _SHA.fullmatch(digest):
        raise InputStale("slip_spec", f"{key} input_sha is not {SLIP_SPEC}:<sha256>")
    return SlipRead(broker=broker, session_day=day, session=session, per_leg_usd=c, row_ids=(int(rid),))


def dtb3(conn: sqlite3.Connection, decision: pd.Timestamp) -> Dtb3Read:
    """The DTB3 rate public at the decision: `asof_join` on available_utc <= decision (and fetched at or before it),
    finite in DTB3_RANGE, its value_date at most DTB3_MAX_AGE before the decision's session start."""
    from goldbot.data.store import asof_join
    from goldbot.research.exploration_data import session_start
    dns = int(decision.value)
    rows = _q(conn, "SELECT rate_pct, value_date, available_utc FROM sr_v4_dtb3 WHERE available_utc <= ? "
                    "AND fetched_utc <= ?", (dns, dns))
    if not rows:
        raise InputStale("no_dtb3", f"none public at {decision}")
    right = pd.DataFrame({"available_utc": pd.to_datetime([int(r[2]) for r in rows], unit="ns", utc=True),
                          "rate_pct": [r[0] for r in rows], "value_date": [str(r[1]) for r in rows]})
    got = asof_join(pd.DataFrame({"ts_utc": [decision]}), right).iloc[0]
    rate = _finite(got["rate_pct"], "dtb3_value")
    if not DTB3_RANGE[0] <= rate <= DTB3_RANGE[1]:
        raise InputStale("dtb3_range", f"{rate}")
    vd = str(got["value_date"])
    start = session_start(session_of(decision)[0])
    if pd.Timestamp(vd, tz="UTC") < start - DTB3_MAX_AGE:
        raise InputStale("dtb3_stale", f"value_date {vd} before {start - DTB3_MAX_AGE}")
    return Dtb3Read(rate_pct=rate, value_date=vd)


def quote_minutes(bars_1m: pd.DataFrame, decision: pd.Timestamp) -> pd.DataFrame:
    """The minutes a decision's quote is read from (code review round 2 M2): `account_bars.as_of_minutes` at the
    decision on each version's availability max(visible_at, available_utc), i.e. of the versions visible by then one
    per minute, the first feed's (lowest `rank`; no `rank` column: one feed) latest. Sorted by ts_utc. The engine's
    bars_1m (one row per minute) and `minute_versions` (every version of every feed) give the same cut."""
    from goldbot.data.account_bars import as_of_minutes
    from goldbot.data.timeutil import epoch_ns, utc_index
    if bars_1m is None or not len(bars_1m):
        return pd.DataFrame(columns=["ts_utc", "visible_at", "ask_close", "bid_close", "rank"])
    eff = utc_index(bars_1m["visible_at"])
    if "available_utc" in bars_1m.columns:
        eff = pd.DatetimeIndex(np.maximum(epoch_ns(eff), epoch_ns(utc_index(bars_1m["available_utc"]))), tz="UTC")
    b = bars_1m.assign(visible_at=eff.to_numpy(), ts_utc=utc_index(bars_1m["ts_utc"]).to_numpy())
    if "rank" not in b.columns:
        b = b.assign(rank=0)
    b = b[b["ts_utc"].notna() & b["visible_at"].notna()]
    return as_of_minutes(b, decision)


def decision_quote(bars_1m: pd.DataFrame, decision: pd.Timestamp) -> Quote:
    """The latest minute visible at the decision (`quote_minutes`: one version per minute, the first feed's): spread
    ask_close − bid_close >= 0, mid, and its age from the minute's close (ts_utc + 1 min), at most STALE_QUOTE. Never
    the last minute to become visible: a minute back-filled just before the decision is old, not fresh (code review
    round 2 M2). The live gate and the harm watch's offline scorer read the quote through this one function."""
    cut = quote_minutes(bars_1m, decision)
    if not len(cut):
        raise InputStale("no_quote", f"no bar visible at {decision}")
    last = cut.iloc[-1]
    age = (decision - (pd.Timestamp(last["ts_utc"]) + pd.Timedelta(minutes=1))).total_seconds()
    if not math.isfinite(age) or age < 0.0:
        # visible_at >= close (open + 1 min) for every sound row, so a negative or NaN age is a broken row (an
        # unconverted broker-time stamp, a minute visible before its close, a NaT stamp): refuse, never price it
        # (trading-safety r2 F1/F2, code review r2 L2).
        raise InputStale("quote_time", f"age {age} s")
    if age > STALE_QUOTE.total_seconds():
        raise InputStale("stale_quote", f"{age:.0f} s old")
    ask, bid = _finite(last["ask_close"], "quote_value"), _finite(last["bid_close"], "quote_value")
    spread, mid = _finite(ask - bid, "quote_value"), _finite((ask + bid) / 2, "quote_value")
    if spread < 0 or mid <= 0:
        raise InputStale("quote_value", f"spread {spread}, mid {mid}")
    return Quote(spread_usd=spread, mid=mid, age_s=float(age))


# ---------------------------------------------------------------------------------------------- decisions
def recorded(conn: sqlite3.Connection, candidate_id: str) -> Decision | None:
    """The candidate's recorded decision, if it was decided before (decided once, across restarts)."""
    rows = _q(conn, f"SELECT {', '.join(_DECISION_COLS)} FROM sr_v4_gate_decisions WHERE candidate_id = ?",
              (candidate_id,))
    if not rows:
        return None
    d = dict(zip(_DECISION_COLS, rows[0], strict=True))
    d["keep"] = bool(d["keep"])
    return load_record(Decision, d, source="sr_v4_gate_decisions")     # ADR 0010: read tolerantly


def record(db: Database, d: Decision) -> Decision:
    """Write the decision once (INSERT OR IGNORE) and return the row that stands: an earlier decision of the same
    candidate wins. Raises on a failed write (the caller refuses)."""
    vals = d.model_dump()
    vals["keep"] = int(d.keep)
    with db.write() as conn:
        conn.execute(f"INSERT OR IGNORE INTO sr_v4_gate_decisions ({', '.join(_DECISION_COLS)}, written_ns) "
                     f"VALUES ({', '.join('?' for _ in _DECISION_COLS)}, ?)",
                     (*(vals[c] for c in _DECISION_COLS), now_ns()))
        got = recorded(conn, d.candidate_id)
    if got is None:
        raise InputStale("record_unwritable", d.candidate_id)
    return got


def mark_cap_refused(db: Database, candidate_id: str, why: str) -> None:
    """Rev 7 (3): a kept or explore candidate that a later cap refused, logged with its (already recorded)
    propensity and left out of the P4 fills. Written once."""
    with db.write() as conn:
        conn.execute("UPDATE sr_v4_gate_decisions SET cap_refused = ? WHERE candidate_id = ? AND cap_refused IS NULL "
                     "AND outcome IN ('kept', 'explore')", (why, candidate_id))


def suspend(db: Database, *, account: str, arm: str, model_version: str, reason: str, trigger: str) -> None:
    """Persist a suspension (INSERT OR IGNORE, one transaction): from the next decision on the gate refuses every
    candidate of (account, arm) until a manual config change and restart clear it. The H-v0 harm watch and the
    keep-rate ceiling breaker write here; nothing ever deletes a row."""
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO sr_v4_gate_suspended (account, arm, model_version, reason, trigger, "
                     "written_ns) VALUES (?, ?, ?, ?, ?, ?)", (account, arm, model_version, reason, trigger, now_ns()))


def ceiling(keep_share_2017_v0: float) -> float:
    """Rev 7 (7): max(10 x v0's 2017 keep share, 0.10)."""
    return max(CEILING_MULT * float(keep_share_2017_v0), CEILING_FLOOR)


def keep_rate_breaker(db: Database, *, account: str, arm: str, model_version: str, keep_share_2017_v0: float) -> bool:
    """Rev 7 (7), label-free: the kept share over the trailing CEILING_WINDOW live decisions of this model on (account,
    arm) above `ceiling` suspends the gate (`suspend`, trigger K5). Never before CEILING_WINDOW decisions. True when it
    tripped."""
    with db.connection() as conn:
        q = ", ".join("?" for _ in LIVE_OUTCOMES)
        rows = _q(conn, "SELECT keep FROM sr_v4_gate_decisions WHERE account = ? AND arm = ? AND model_version = ? "
                        f"AND outcome IN ({q}) ORDER BY decision_ns DESC, candidate_id DESC LIMIT ?",
                  (account, arm, model_version, *LIVE_OUTCOMES, CEILING_WINDOW))
    if len(rows) < CEILING_WINDOW:
        return False
    share = sum(int(r[0]) for r in rows) / len(rows)
    limit = ceiling(keep_share_2017_v0)
    if share <= limit:
        return False
    suspend(db, account=account, arm=arm, model_version=model_version, reason="keep_rate_ceiling",
            trigger=f"K5: kept {share:.3f} of the last {CEILING_WINDOW} decisions > {limit:.3f}")
    return True


__all__ = ["CEILING_FLOOR", "CEILING_MULT", "CEILING_WINDOW", "DTB3_MAX_AGE", "DTB3_RANGE", "Decision", "Dtb3Read",
           "InputStale", "LIVE_OUTCOMES", "PER_LEG", "SLIP_FLOOR_USD", "Quote", "SCHEMA", "SLIP_CEILING_USD", "STALE_QUOTE", "ServingParams", "COST_DDL", "insert_baseline",
           "SlipRead", "TABLES", "ceiling", "decision_quote", "dtb3", "ensure_schema", "guard_ready",
           "keep_rate_breaker", "live_slip", "mark_cap_refused", "quote_minutes", "record", "recorded", "serving_params", "session_of",
           "suspend", "suspended", "write_baseline"]
