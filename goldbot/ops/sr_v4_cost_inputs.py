"""sr-v4 Phase B live cost inputs: the brain's writers of the aux.db tables the Phase B gate reads (signed design
2026-11-30; card docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md §2 "Live cost(x)" and rev 7 item (8);
the reader side is goldbot/engine/sr_v4_inputs.py; both take their CREATE statements from goldbot/db/sr_v4_tables.py).

Tables (append-only: INSERT OR IGNORE in one transaction per write, UPDATE/DELETE refused by triggers, so a first
written value is never overwritten and a re-run inserts nothing; times are epoch nanoseconds, `timeutil.epoch_ns`):

  sr_v4_live_slip(broker, session_day, session_leg, charge_usd, n_fills, computed_utc, input_sha)
      PK (broker, session_day, session_leg). Per broker of an ENABLED account in `research.self_retrain_v4.
      gated_accounts` (Phase B: icm-probe -> icm; `gated_brokers`), plus the DESCRIBED brokers of the enabled accounts in
      `slip_accounts` (vantage-demo -> vantage, for rl-v1 variant C; `slip_brokers`), and NEXT session day: `exploration_data.replay_costs_v2` of the
      broker's ledger legs strictly before that day's start (the labeller's own path, `sr_v4_live.live_slip`, the same
      function the `--live-costs` export uses). Two kinds of `session_leg`:
        "<session>:<leg>"     each r2 cell as `replay_costs_v2` charges it ($/oz, never a credit), with its fills;
        "<session>:per_leg"   THE rule the gate reads: max(0.15, (entry + the dearest exit leg) / 2) of the session's
                              cells (sr-v4-live-costs.md "live per-leg slippage"); n_fills = the thinner of the two
                              cells it rests on.
      input_sha = "sr-v4-live-slip-1:<sha256 of the legs and parameters>" (`legs_sha`; the spec id is
      sr_v4_tables.SLIP_SPEC, which the gate requires). Written in the hour before the day's 17:00 New York roll (22:00 UTC in winter, 21:00 UTC in US summer; the
      brief's "between the 21:00 cutoff and the 22:00 roll" is the winter case), so computed_utc < session start <= any
      decision of the day. A broker whose day holds any non-finite or out-of-range charge writes no row (refused,
      counted; the gate then fails closed on the missing row and `cost_feed_stale` goes FAIL).
  sr_v4_dtb3(rate_pct, value_date, available_utc, fetched_utc)
      PK value_date. FRED DTB3 through the public fredgraph CSV (`macro.fetch_fred_csv`, free, no key). available_utc
      = max(`macro.fred_available_utc`, fetched_utc): never earlier than the instant this system first held the value.
      Values dated in the sealed holdout are cut. rate_pct outside [0, 20] or non-finite: that row refused, counted.
  sr_v4_serving_params(model_version, night_share_v0, live_costs_sha, fit_record_sha256, cost_priors_sha, written_ns)
      PK model_version. Insert-only, from the fit record (`<arm>.json` night_share_v0, bit for bit; `manifest.json`
      live_costs_sha256; fit_record_sha256 = sha256 of `<arm>.json`'s bytes; cost_priors_sha = the fit's
      `sr_v4.cost_priors_sha256`, `fit_cost_priors_sha`; the arm id a plain name whose record resolves under the fit
      dir) for each REGISTERED sr-v4 v0 row of
      self_retrain_models (never registers a model). A row already present with other values raises. The same
      transaction inserts the gate's `sr_v4_ceiling_baseline` row (`<arm>.json` keep_share_2017_v0, bit for bit, the
      same fit_record_sha256; prereg rev 7 (7)) under the same rules.

Health `cost_feed_stale` (FAIL = RED): once the slip table exists, FAIL when a trading session day has started and a
gated broker (`gated_brokers`; none: ok) has no "<session>:per_leg" row for it (a described broker without one: WARN), or the newest DTB3 public by now is dated more than 7 days before
that session day's start (or none is). No order path; reads aux.db read-only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import re
import sqlite3
import struct
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from goldbot.data import holdout_guard
from goldbot.data.timeutil import epoch_ns
from goldbot.db.sr_v4_tables import COST_DDL, SCHEMA, SLIP_SPEC
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.db.connection import Database
    from goldbot.ops.health import HealthContext
    from goldbot.ops.jobs import JobContext

log = logging.getLogger(__name__)

SLIP_TABLE = "sr_v4_live_slip"
DTB3_TABLE = "sr_v4_dtb3"
SERVING_TABLE = "sr_v4_serving_params"
SLIP_COLUMNS = ("broker", "session_day", "session_leg", "charge_usd", "n_fills", "computed_utc", "input_sha")
DTB3_COLUMNS = ("rate_pct", "value_date", "available_utc", "fetched_utc")
SERVING_COLUMNS = ("model_version", "night_share_v0", "live_costs_sha", "fit_record_sha256", "cost_priors_sha",
                   "written_ns")

# the one CREATE source, shared with the gate's reader (engine/sr_v4_inputs.py): never redeclared here
DDL: tuple[str, ...] = COST_DDL

PER_LEG = "per_leg"
SLIP_FLOOR_USD = 0.15                     # LIVE_UB95: max(0.15, the measured per-leg ub95)
SLIP_CEILING_USD = 5.0                    # write-side sanity bound per leg ($/oz); the gate applies its own ceiling
DTB3_RANGE = (0.0, 20.0)                  # % a year (brief guard)
DTB3_STALE = pd.Timedelta(days=7)         # stale when dated more than 7 days before the session start
DTB3_LOOKBACK = pd.Timedelta(days=30)     # each run asks FRED for this much (holidays, a missed week)
WRITE_WINDOW = pd.Timedelta(hours=1)      # the writer runs in [start - 1 h, start) of the session day it writes
SHA_RE_LEN = 64
ARM_ID_RE = re.compile(r"[A-Za-z0-9_.-]+")   # a registered arm id names its fit record file: never a path (security)


class Refused(ValueError):
    """An input this module will not write (non-finite, out of range, outside its window, conflicting)."""


def ensure_tables(conn: sqlite3.Connection) -> None:
    for stmt in DDL:
        conn.execute(stmt)


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def _utc(ts: pd.Timestamp) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        raise ValueError("a naive timestamp: UTC must be explicit")
    return t.tz_convert("UTC")


# ---------------------------------------------------------------------------------------------- session days
def session_start(day: str) -> pd.Timestamp:
    """The UTC start of session day `day` (17:00 New York the evening before; DST resolved per day)."""
    from goldbot.research.exploration_data import session_start as start
    return pd.Timestamp(start(day))


def session_day_of(now: pd.Timestamp) -> str:
    from goldbot.research.history_replay import session_day
    return str(session_day(pd.DatetimeIndex([_utc(now)]))[0])


def _weekday(day: str) -> bool:
    return pd.Timestamp(day).dayofweek < 5


def next_session_day(now: pd.Timestamp) -> str:
    """The first trading (Mon-Fri) session day starting after `now`."""
    d = pd.Timestamp(session_day_of(now)) + pd.Timedelta(days=1)
    while d.dayofweek >= 5:
        d += pd.Timedelta(days=1)
    return str(d.date())


def current_trading_day(now: pd.Timestamp) -> str | None:
    """The trading session day `now` falls in, None on a weekend session day (no decisions, no row due)."""
    day = session_day_of(now)
    return day if _weekday(day) else None


def in_write_window(day: str, now: pd.Timestamp) -> bool:
    start = session_start(day)
    return bool(start - WRITE_WINDOW <= _utc(now) < start)


def gated_brokers(gated_accounts: Iterable[str], accounts: Iterable[Any]) -> tuple[str, ...]:
    """The brokers of the ENABLED accounts in the sr-v4 gated set (`research.self_retrain_v4.gated_accounts`), sorted.
    A broker with no enabled gated account gets no slip row and is never required by cost_feed_stale."""
    want = set(gated_accounts)
    return tuple(sorted({str(a.broker) for a in accounts
                         if str(a.account_id) in want and bool(getattr(a, "enabled", False))}))


def slip_brokers(gated_accounts: Iterable[str], slip_accounts: Iterable[str],
                 accounts: Iterable[Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(gated brokers, described brokers): the brokers whose slip rows are written. Described ones come from the
    ENABLED accounts in `research.self_retrain_v4.slip_accounts` (vantage-demo: rl-v1 variant C prices on vantage's own
    cells) less any gated broker. Their rows are the same rule on the broker's own ledger legs; no gate requires them
    (cost_feed_stale only warns)."""
    accts = list(accounts)
    gated = gated_brokers(gated_accounts, accts)
    return gated, tuple(b for b in gated_brokers(slip_accounts, accts) if b not in gated)


# ---------------------------------------------------------------------------------------------- live slip
def legs_sha(legs: pd.DataFrame, *, before: pd.Timestamp, min_fills: int, prior_usd: float, broker: str,
             day: str) -> str:
    """sha256 of exactly what a broker-day's cells rest on: the legs strictly before the day's start (every broker's:
    a synthetic-exit broker reads ICM's cells), the r2 parameters and the key."""
    h = hashlib.sha256()
    h.update(json.dumps({"spec": "sr-v4-live-slip-1", "broker": broker, "session_day": day, "min_fills": min_fills,
                         "prior_usd": repr(float(prior_usd))}, sort_keys=True).encode())
    if len(legs):
        t = pd.DatetimeIndex(pd.to_datetime(legs["ts_utc"], utc=True))
        f = legs[np.asarray(t < before)].copy()
        if len(f):
            f["ts_utc"] = epoch_ns(pd.DatetimeIndex(pd.to_datetime(f["ts_utc"], utc=True)))
            cols = sorted(f.columns)
            f = f[cols].sort_values(cols, kind="stable").reset_index(drop=True)
            h.update(f.to_csv(index=False, float_format="%.17g").encode())
    return h.hexdigest()


def per_leg_rows(charges: Mapping[str, float], fills: Mapping[str, int]) -> dict[str, tuple[float, int]]:
    """{"<session>:per_leg": (max(0.15, (entry + dearest exit) / 2), min fills of the two cells)} per session; a
    session cell the table lacks is refused (never defaulted)."""
    from goldbot.execution.costs import EXIT_LEGS, SESSIONS
    out: dict[str, tuple[float, int]] = {}
    for s in SESSIONS:
        keys = [f"{s}:entry", *(f"{s}:{leg}" for leg in EXIT_LEGS)]
        missing = [k for k in keys if k not in charges]
        if missing:
            raise Refused(f"r2 cells {missing} missing")
        dear = max(EXIT_LEGS, key=lambda leg: (float(charges[f"{s}:{leg}"]), leg))
        value = max(SLIP_FLOOR_USD, (float(charges[f"{s}:entry"]) + float(charges[f"{s}:{dear}"])) / 2.0)
        out[f"{s}:{PER_LEG}"] = (value, min(int(fills.get(f"{s}:entry", 0)), int(fills.get(f"{s}:{dear}", 0))))
    return out


def _check_charge(key: str, v: float) -> float:
    x = float(v)
    if not math.isfinite(x) or not 0.0 <= x <= SLIP_CEILING_USD:
        raise Refused(f"{key}: charge {v!r} not finite in [0, {SLIP_CEILING_USD}]")
    return x


def slip_rows(legs: pd.DataFrame, *, brokers: Sequence[str], day: str, computed_utc: pd.Timestamp, min_fills: int,
              prior_usd: float, legs_cut_holdout: int = 0) -> tuple[list[tuple[Any, ...]], dict[str, str]]:
    """The rows of `day` per broker (SLIP_COLUMNS order) and {broker: why refused}. `legs` is the labeller's path
    (`ledger_legs` -> `cut_holdout_legs` -> `bar_implied_stop_legs`); a holdout leg left in is cut here too."""
    from goldbot.research import sr_v4_live as L
    start = session_start(day)
    computed = _utc(computed_utc)
    if not computed < start:
        raise Refused(f"computed {computed} is not before the start of session day {day} ({start})")
    legs, _ = L.cut_holdout_legs(legs)
    empty = pd.DataFrame({"available_utc": pd.DatetimeIndex([], tz="UTC"), "rate_pct": []})
    slip = L.live_slip(legs, brokers=brokers, days=[day], min_fills=min_fills, prior_usd=prior_usd, dtb3=empty,
                       legs_cut_holdout=legs_cut_holdout, built_utc=computed)
    rows: list[tuple[Any, ...]] = []
    refused: dict[str, str] = {}
    cns = _ns(computed)
    for b in sorted(brokers):
        try:
            charges = slip.charges[b][day]
            fills = slip.fills[b][day]
            sha = legs_sha(legs, before=start, min_fills=min_fills, prior_usd=prior_usd, broker=b, day=day)
            cells = {k: (_check_charge(k, v), int(fills.get(k, 0))) for k, v in sorted(charges.items())}
            combined = {k: (_check_charge(k, v), n) for k, (v, n) in per_leg_rows(charges, fills).items()}
        except (Refused, KeyError, TypeError, ValueError) as exc:
            refused[b] = f"{type(exc).__name__}: {exc}"
            log.warning("sr-v4 live slip %s %s refused: %s", b, day, exc)
            continue
        rows.extend((b, day, k, v, n, cns, f"{SLIP_SPEC}:{sha}") for k, (v, n) in {**cells, **combined}.items())
    return rows, refused


def write_rows(db: Database, table: str, columns: Sequence[str], rows: Iterable[Sequence[Any]],
               *, on_row: Callable[[int], None] | None = None) -> int:
    """INSERT OR IGNORE every row in ONE transaction (tables created if missing); returns the rows inserted. Any
    exception rolls the whole batch back: no torn day. `on_row` (tests) runs after each row's insert."""
    sql = f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"
    n = 0
    with db.write() as conn:
        ensure_tables(conn)
        for i, r in enumerate(rows):
            n += conn.execute(sql, tuple(r)).rowcount
            if on_row is not None:
                on_row(i)
    return n


# ---------------------------------------------------------------------------------------------- DTB3
def dtb3_rows(obs: pd.DataFrame, *, fetched_utc: pd.Timestamp) -> tuple[list[tuple[Any, ...]], int]:
    """`obs` (value_date, value: `macro.parse_fredgraph_csv`) -> DTB3_COLUMNS rows and how many were refused
    (non-finite or outside DTB3_RANGE). Values dated in the holdout are cut; a publication in it is refused."""
    from goldbot.data.macro import fred_available_utc
    if not len(obs):
        return [], 0
    vd = pd.DatetimeIndex(pd.to_datetime(obs["value_date"])).tz_localize(None).normalize()
    keep = np.asarray(vd >= holdout_guard.HOLDOUT_END.tz_localize(None))
    obs, vd = obs[keep].reset_index(drop=True), vd[keep]
    if not len(obs):
        return [], 0
    avail = fred_available_utc("DTB3", vd)
    holdout_guard.refuse(avail, what="sr-v4 DTB3 publications")
    fetched = _utc(fetched_utc)
    avail_ns = np.maximum(epoch_ns(avail), _ns(fetched))
    rows: list[tuple[Any, ...]] = []
    refused = 0
    for v, d, a in zip(pd.to_numeric(obs["value"], errors="coerce").to_numpy(float), vd, avail_ns, strict=True):
        if not math.isfinite(v) or not DTB3_RANGE[0] <= v <= DTB3_RANGE[1]:
            refused += 1
            log.warning("sr-v4 DTB3 %s refused: %r not finite in %s", d.date(), v, DTB3_RANGE)
            continue
        rows.append((float(v), str(d.date()), int(a), _ns(fetched)))
    return rows, refused


def fetch_dtb3(now: pd.Timestamp) -> pd.DataFrame:
    from goldbot.data.macro import fetch_fred_csv
    start = max(_utc(now) - DTB3_LOOKBACK, holdout_guard.HOLDOUT_END)
    return fetch_fred_csv("DTB3", start=str(start.date()))


# ---------------------------------------------------------------------------------------------- serving params
def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _bits(x: float) -> bytes:
    return struct.pack("<d", float(x))


def serving_rows(conn: sqlite3.Connection, fit_dir: Path, *, written_ns: int,
                 rows_manifest: Path | None = None) -> list[tuple[Any, ...]]:
    """One SERVING_COLUMNS row per registered sr-v4 v0 row (self_retrain_models, spec sr-v4, run PHASE_A_RUN) whose
    arm's fit record names the same v0_sha. A registered row with no fit record, or a record that disagrees, raises."""
    return [r for r, _k in fit_rows(conn, fit_dir, written_ns=written_ns, rows_manifest=rows_manifest)]


def fit_cost_priors_sha(manifest: Mapping[str, Any], rows_manifest: Path | None) -> str:
    """Quant N1: the sha256 of the DecisionCost priors the fit priced cost(x) with (`sr_v4.cost_priors_sha256`). A fit
    manifest states them (`cost_priors` and their `cost_priors_sha256`, which must agree). A fit written before it did
    is read through its rows manifest (`rows_manifest`): that file's sha256 must be the fit's rows_sha256 and its
    cost_model the fit's, and its priors are taken exactly as the fit took them (`DecisionCost.from_manifest`). Neither:
    Refused (the gate cannot prove the priors it prices with are the fit's)."""
    from goldbot.research import sr_v4 as V4
    cp, sha = manifest.get("cost_priors"), manifest.get("cost_priors_sha256")
    if cp is not None or sha is not None:
        got = hashlib.sha256(json.dumps(cp, sort_keys=True).encode()).hexdigest()
        if not isinstance(cp, dict) or got != sha or sorted(cp) != sorted(V4.PRIOR_FIELDS):
            raise Refused(f"fit manifest cost_priors {cp!r} do not hash to its cost_priors_sha256 {sha!r}")
        return got
    if rows_manifest is None:
        raise Refused("fit manifest without cost_priors: give the rows manifest it was fitted on (--rows-manifest)")
    meta = json.loads(Path(rows_manifest).read_text())
    if not manifest.get("rows_sha256") or meta.get("sha256") != manifest.get("rows_sha256") \
            or meta.get("cost_model") != manifest.get("cost_model"):
        raise Refused(f"rows manifest {Path(rows_manifest).name} (sha256 {str(meta.get('sha256'))[:12]}, cost model "
                      f"{meta.get('cost_model')!r}) is not the fit's rows")
    try:
        return V4.cost_priors_sha256(V4.DecisionCost.from_manifest(meta))
    except (ValueError, V4.RowsRefused) as exc:
        raise Refused(f"rows manifest cost priors refused: {exc}") from exc


def _fit_record(fit_dir: Path, mv: str, arm: str) -> Path:
    """`<fit_dir>/<arm>.json`, refused unless the arm id is a plain name (ARM_ID_RE) and the file resolves under the
    fit dir (security: a registered arm id never names a path outside it)."""
    if not ARM_ID_RE.fullmatch(arm):
        raise Refused(f"{mv}: arm id {arm!r} is not [A-Za-z0-9_.-]+")
    root = fit_dir.resolve()
    path = (fit_dir / f"{arm}.json").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise Refused(f"{mv}: no fit record {arm}.json under {fit_dir.name}")
    return path


def fit_rows(conn: sqlite3.Connection, fit_dir: Path, *, written_ns: int,
             rows_manifest: Path | None = None) -> list[tuple[tuple[Any, ...], float]]:
    """(the SERVING_COLUMNS row, v0's 2017 keep share) per registered v0 row (`serving_rows`). The keep share is the fit
    record's `keep_share_2017_v0` (sr_v4.fit_arm), the gate's keep-rate ceiling baseline (prereg rev 7 (7)): a record
    without one, or with one not finite in [0, 1], raises (the gate refuses without it). cost_priors_sha: the fit's
    (`fit_cost_priors_sha`)."""
    from goldbot.research import sr_v4 as V4
    manifest = json.loads((fit_dir / "manifest.json").read_text())
    live_sha = str(manifest.get("live_costs_sha256", ""))
    if len(live_sha) != SHA_RE_LEN or any(c not in "0123456789abcdef" for c in live_sha):
        raise Refused(f"manifest live_costs_sha256 {live_sha!r} is not a sha256")
    reg = conn.execute("SELECT model_version, broker, arm_id, oos FROM self_retrain_models "
                       "WHERE spec_version = ? AND run_id = ? ORDER BY model_version",
                       (V4.SPEC_VERSION, V4.PHASE_A_RUN)).fetchall()
    priors_sha = fit_cost_priors_sha(manifest, rows_manifest) if reg else ""
    rows: list[tuple[tuple[Any, ...], float]] = []
    for mv, broker, arm, oos in reg:
        path = _fit_record(fit_dir, str(mv), str(arm))
        raw = path.read_bytes()
        rec = json.loads(raw)
        v0_sha = str(json.loads(oos or "{}").get("v0_sha", ""))
        if rec.get("v0_sha") != v0_sha or manifest.get("arms", {}).get(arm, {}).get("v0_sha") != v0_sha:
            raise Refused(f"{mv}: fit record v0_sha {rec.get('v0_sha')!r} is not the registered {v0_sha!r}")
        if V4.model_version_of(str(broker), str(arm), v0_sha) != mv:
            raise Refused(f"{mv}: not the version of ({broker}, {arm}, {v0_sha[:12]})")
        ns = rec.get("night_share_v0")
        if isinstance(ns, bool) or not isinstance(ns, (int, float)) or not math.isfinite(ns) or not 0 <= ns <= 1:
            raise Refused(f"{mv}: night_share_v0 {ns!r} not finite in [0, 1]")
        k17 = rec.get("keep_share_2017_v0")
        if isinstance(k17, bool) or not isinstance(k17, (int, float)) or not math.isfinite(k17) or not 0 <= k17 <= 1:
            raise Refused(f"{mv}: keep_share_2017_v0 {k17!r} not finite in [0, 1]")
        rows.append(((str(mv), float(ns), live_sha, _sha256(raw), priors_sha, int(written_ns)), float(k17)))
    return rows


def register_serving_params(db: Database, fit_dir: Path, *, dry_run: bool = False,
                            rows_manifest: Path | None = None) -> list[dict[str, Any]]:
    """Insert-only serving params and ceiling baselines (`sr_v4_inputs.insert_baseline`: v0's 2017 keep share, the
    same fit_record_sha256) for the registered v0 rows, in one transaction; a present row with other values raises
    Refused (never overwritten, nothing written). Returns what was (or would be) written and whether it was new."""
    from goldbot.db.connection import now_ns
    with db.connection() as conn:
        pairs = fit_rows(conn, fit_dir, written_ns=now_ns(), rows_manifest=rows_manifest)
    out: list[dict[str, Any]] = []
    if dry_run:
        return [dict(zip(SERVING_COLUMNS, r, strict=True)) | {"keep_share_2017_v0": k, "new": None} for r, k in pairs]
    from goldbot.engine.sr_v4_inputs import insert_baseline
    with db.write() as conn:
        for stmt in SCHEMA:                     # the baseline table is the gate's; its CREATE is the same one source
            conn.execute(stmt)
        for r, k17 in pairs:
            new = conn.execute(f"INSERT OR IGNORE INTO {SERVING_TABLE} ({', '.join(SERVING_COLUMNS)}) "
                               f"VALUES ({', '.join('?' * len(SERVING_COLUMNS))})", r).rowcount == 1
            have = conn.execute(f"SELECT night_share_v0, live_costs_sha, fit_record_sha256, cost_priors_sha "
                                f"FROM {SERVING_TABLE} WHERE model_version = ?", (r[0],)).fetchone()
            if _bits(have[0]) != _bits(r[1]) or tuple(have[1:]) != tuple(r[2:5]):
                raise Refused(f"{r[0]}: serving params already recorded with other values (insert-only)")
            try:
                base_new = insert_baseline(conn, model_version=str(r[0]), keep_share_2017_v0=k17,
                                           fit_record_sha256=str(r[3]), written_ns=int(r[5]))
            except ValueError as exc:
                raise Refused(str(exc)) from exc
            out.append(dict(zip(SERVING_COLUMNS, r, strict=True)) | {"keep_share_2017_v0": k17, "new": new,
                                                                      "baseline_new": base_new})
    return out


# ---------------------------------------------------------------------------------------------- the job
def job(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily (two slots, winter and US summer; each writes only inside its window): the next trading session day's
    slip rows per parity broker, then DTB3. Idempotent: a re-run inserts nothing."""
    from goldbot.data.account_bars import account_bars_1m
    from goldbot.db.connection import Database
    from goldbot.ops.jobs import gold_symbols
    from goldbot.research import exploration_data as EX
    from goldbot.research import sr_v4_live as L
    now = _utc(ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC"))
    day = next_session_day(now)
    out: dict[str, Any] = {"session_day": day, "session_start": session_start(day).isoformat()}
    db = Database.open(ctx.state_dir, "aux")
    v4 = ctx.settings.research.self_retrain_v4
    gated, described = slip_brokers(v4.gated_accounts, getattr(v4, "slip_accounts", ()), ctx.accounts)
    brokers = tuple(sorted((*gated, *described)))
    out["brokers"], out["described"] = list(gated), list(described)
    if not in_write_window(day, now):
        out["slip"] = "outside the write window (the other slot writes)"
    elif not brokers:
        out["slip"] = "no enabled sr-v4 gated or described account: nothing to write"
    else:
        broker_of = {str(a.account_id): str(a.broker) for a in ctx.accounts}
        start = session_start(day)
        legs, excluded = EX.ledger_legs(db, broker_of=broker_of, as_of=now)
        legs, cut = L.cut_holdout_legs(legs)
        bars_of: dict[str, pd.DataFrame] = {}
        symbols = gold_symbols(ctx.accounts)
        for acct in sorted(set(legs.loc[legs["leg"] == "stop", "account_id"].astype(str))) if len(legs) else []:
            bars_of[acct] = account_bars_1m(ctx.store, account_id=acct, broker=broker_of[acct],
                                            symbol=symbols.get(acct, "XAUUSD"), start=L.LEG_BARS_FROM, end=now,
                                            as_of=now)
        legs, stop_no_bar = EX.bar_implied_stop_legs(legs, bars_of)
        rows, refused = slip_rows(legs, brokers=brokers, day=day, computed_utc=now,
                                  min_fills=ctx.settings.research.min_fills_for_slippage,
                                  prior_usd=ctx.settings.costs.slippage_prior_usd, legs_cut_holdout=cut)
        out["slip"] = {"inserted": write_rows(db, SLIP_TABLE, SLIP_COLUMNS, rows), "rows": len(rows),
                       "refused": refused, "legs": len(legs), "legs_excluded": {**excluded, "stop_no_bar": stop_no_bar},
                       "before": start.isoformat()}
    try:
        drows, bad = dtb3_rows(fetch_dtb3(now), fetched_utc=now)
        out["dtb3"] = {"inserted": write_rows(db, DTB3_TABLE, DTB3_COLUMNS, drows), "rows": len(drows),
                       "refused": bad}
    except Exception as exc:       # noqa: BLE001 - recorded; cost_feed_stale FAILs once the newest value ages out
        log.warning("sr-v4 DTB3 fetch/write failed: %s", exc)
        out["dtb3"] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


# ---------------------------------------------------------------------------------------------- health
def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def feed_status(conn: sqlite3.Connection, now: pd.Timestamp, *, brokers: Sequence[str],
                described: Sequence[str] = ()) -> tuple[str, str] | None:
    """(status, reason) of the cost feed at `now`; None before the slip table exists (job:sr_v4_cost_inputs reports
    whether the job ran). A gated broker (`brokers`) missing its row FAILs; a described one (`slip_brokers`) only
    WARNs (rl-v1 then refuses its cost read as stale; no gate rests on it)."""
    from goldbot.execution.costs import SESSIONS
    if not _has_table(conn, SLIP_TABLE):
        return None
    if not brokers:
        return "ok", "no enabled sr-v4 gated account: no cost input is due"
    now = _utc(now)
    day = current_trading_day(now)
    ref_day = day if day is not None else next_session_day(now)
    problems: list[str] = []
    notes: list[str] = []
    if day is not None:
        want = {f"{s}:{PER_LEG}" for s in SESSIONS}
        for b in sorted({*brokers, *described}):
            have = {str(r[0]) for r in conn.execute(f"SELECT session_leg FROM {SLIP_TABLE} WHERE broker = ? AND "
                                                    "session_day = ? AND computed_utc <= ?", (b, day, _ns(now)))}
            if not want <= have:
                (problems if b in brokers else notes).append(f"no {b} slip row for session day {day}")
    dt = conn.execute(f"SELECT value_date, rate_pct FROM {DTB3_TABLE} WHERE available_utc <= ? "
                      "ORDER BY value_date DESC LIMIT 1", (_ns(now),)).fetchone() if _has_table(conn, DTB3_TABLE) \
        else None
    start = session_start(ref_day)
    if dt is None:
        problems.append("no DTB3 public yet")
    elif pd.Timestamp(str(dt[0]), tz="UTC") < start - DTB3_STALE:
        problems.append(f"DTB3 dated {dt[0]} is over {DTB3_STALE.days} d before {ref_day}'s start")
    if problems:
        return "fail", "; ".join(problems + notes) + " (the sr-v4 gate fails closed)"
    if notes:
        return "warn", "; ".join(notes) + " (described broker: rl-v1 refuses its cost read as stale; no gate rests on it)"
    return "ok", f"slip rows for {day or 'no trading day'}; DTB3 {dt[0] if dt else '-'} ({dt[1] if dt else '-'} %)"


def _health_brokers(ctx: HealthContext) -> tuple[tuple[str, ...], tuple[str, ...]]:
    from goldbot.ops.accounts import load_accounts
    assert ctx.settings is not None
    v4 = ctx.settings.research.self_retrain_v4
    return slip_brokers(v4.gated_accounts, v4.slip_accounts, load_accounts(logins=False).values())


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return ctx.settings is not None and db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=169, when=_brain)
def check_cost_feed_stale(ctx: HealthContext) -> Check | None:
    """FAIL when the sr-v4 Phase B cost inputs are missing or stale (module docstring)."""
    from goldbot.db.connection import db_path
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if not _has_table(con, SLIP_TABLE):
                return None
            try:
                brokers, described = _health_brokers(ctx)
            except Exception as exc:   # noqa: BLE001 - which brokers are due is unknown: the gate's inputs are unproven
                return Check(name="cost_feed_stale", status="fail",
                             reason=f"can't read the sr-v4 gated accounts: {type(exc).__name__}")
            res = feed_status(con, ctx.now, brokers=brokers, described=described)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name="cost_feed_stale", status="fail", reason=f"can't read the sr-v4 cost inputs: "
                                                                    f"{type(exc).__name__}")
    if res is None:
        return None
    return Check(name="cost_feed_stale", status=res[0], reason=res[1])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    """`register-serving`: one-off, on the brain, after the v0 rows are registered:
    python -m goldbot.ops.sr_v4_cost_inputs register-serving --fit-dir <fit dir> [--state-dir state] [--dry-run]
    [--rows-manifest <rows manifest json>]   (a fit manifest written before it carried cost_priors)"""
    from goldbot.db.connection import Database
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.sr_v4_cost_inputs", description=main.__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register-serving", help="insert-only sr_v4_serving_params from the fit record")
    r.add_argument("--fit-dir", required=True, help="the fit output (manifest.json, <arm>.json)")
    r.add_argument("--state-dir", default="state")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--rows-manifest", default=None,
                   help="the rows manifest the fit read: only for a fit manifest without cost_priors (quant N1)")
    a = ap.parse_args(argv)
    aux = Path(a.state_dir) / "aux.db"
    if not aux.is_file():
        print(f"{aux} not found: wrong --state-dir? (nothing created)", file=sys.stderr)
        return 2
    res = register_serving_params(Database.open(a.state_dir, "aux", migrate=False), Path(a.fit_dir).expanduser(),
                                  dry_run=a.dry_run,
                                  rows_manifest=Path(a.rows_manifest).expanduser() if a.rows_manifest else None)
    for row in res:
        print(json.dumps(row), flush=True)
    print(f"{len(res)} registered v0 row(s); new {sum(1 for x in res if x['new'])}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["DDL", "DTB3_COLUMNS", "DTB3_TABLE", "PER_LEG", "Refused", "SERVING_COLUMNS", "SERVING_TABLE",
           "SLIP_COLUMNS", "SLIP_TABLE", "check_cost_feed_stale", "current_trading_day", "dtb3_rows", "ensure_tables",
           "feed_status", "fit_cost_priors_sha", "fit_rows", "gated_brokers", "in_write_window", "job", "main", "next_session_day", "per_leg_rows",
           "register_serving_params", "serving_rows", "session_start", "slip_brokers", "slip_rows", "write_rows"]
