"""Cross-feed checks: the two price sources kept separate and compared, never blended (design: Data architecture).

* D12 daily reconciliation. "Bars are built locally from ticks ... a daily reconciliation against the broker's own M1
  logs any divergence." `reconcile_account` rebuilds the engine's 1m bars from its stored ticks (the engine's own code
  path, `ticks_to_1m`) over the last day and compares them minute by minute with the broker's M1 over the same window
  (`Broker.get_bars_range(symbol, "1m", start, end)`, MT5 copy_rates_range, direct or through the bridge; a broker or
  a v5 bridge without it falls back to the last RECONCILE_BARS bars, `get_bars`, reported as `broker_fetch`). A
  minute diverges when

      an engine bid high, low or close lies more than CLOSE_TOL_POINTS x point outside the broker's
      minute [low, high]: a price the broker never quoted that minute                        (close_mismatch)
      or it is on the broker but not in the engine's bars                                    (missing_engine)
      or it is in the engine's bars but not on the broker                                    (missing_broker)

  The engine polls `last_tick`, so its ticks are a sample of the broker's: its close is the last tick it SAW, often
  a few hundred ms before the broker's last tick of the minute. Comparing closes point for point graded that sampling
  lag as divergence (2026-10-23: 219 of 861 icm-demo minutes, max $0.82, every one inside the broker's range; no
  hour offset: shifting either feed by 60 minutes puts ~99% of closes $4-6 apart). A close more than the tolerance
  from the broker's but inside its range is counted as `close_lag` (reported, not graded). Two faults the range test
  alone misses, because a sampled minute's extremes sit $0.1-1 inside the broker's:
  - a constant price offset: `close_bias` is the median engine - broker close over compared minutes (exactly 0 on the
    brain: ~80% of closes are equal and the lag falls either way) and `close_bias_share` the larger one-sided share
    of compared minutes off by more than the tolerance. |bias| above the tolerance with a share of at least
    BIAS_SHARE is an "error" (a feed lagging on every minute has a share near one half, not a bias).
  - a frozen feed that still prints bars: `stale_minutes` counts compared minutes in runs of at least STALE_RUN
    consecutive minutes with one identical engine close while the broker's close moved more than the tolerance
    over the run. They count as divergence like close_mismatch (a minute is counted once).

  over in-session minutes of the window (`grade`; docs/proposals/2026-10-feed-reconcile-outage-minutes.md):
  - divergence = (close_mismatch + stale_minutes + missing_broker - missing_broker_short) / engine minutes: "ok" at or
    below WARN_FRACTION (0.5%), "warning" up to ERROR_FRACTION (5%), "error" above it.
  - Broker coverage (root-cause review 2026-10-27: icm-probe's terminal served 497 of the engine's 834 minutes, matched
    497, close_mismatch 0, graded "divergence 40.41%"): `missing_broker_short` counts the engine minutes outside the
    span the broker returned for the window (before its first bar or after its last; quarantined spans are already
    out of both feeds). The broker did not serve them, so they say nothing about prices: above WARN_FRACTION of the
    engine minutes they are a coverage "warning" of their own, never an error. Holes inside the returned span stay
    divergence (an engine minute the broker never printed while it served the minutes around it).
  - Edges: around a gap of at least two broker minutes the engine lacks (it was stopped: a deploy, a restart) the
    engine minute before the gap and the one after it are partial, so their closes are not compared (edge_excluded,
    at most one each side; a one-minute gap is no edge, so a flapping feed is still compared). edge_excluded /
    matched above EDGE_WARN (5%) is a "warning", above EDGE_ERROR (20%) an "error".
  - Quarantined spans (goldbot/data/quarantine.py: rows moved out of the store after the fact, e.g. ticks stamped
    with the wrong server clock) are left out of both feeds and the engine's runs, and counted as
    `quarantined_minutes`: a known, quarantined window is reported, not failed; above QUARANTINE_WARN (5%) of the
    window's broker minutes it is a "warning".
  - Fewer than MIN_COMPARED compared minutes cap a divergence or edge "error" at "warning".
  - Coverage: missing_engine above WARN_FRACTION of the broker minutes is a "warning" (the engine was stopped), an
    "error" when the engine was up (the loop heartbeat's runs of the window, `runs` and the current `started` to its
    last beat, cover at least
    MIN_COMPARED broker minutes and the engine lacks more than STALL_FRACTION of them: a stalled feed), and an
    "error" when the broker returned bars and the engine stored no tick in the window. Each kind with a non-zero count is one dq_events row (source = account) at
  that severity, the report is state/reconcile_<account>.json, and `check_reconciliation` turns it into a health check
  (warning -> warn, error -> fail, older than RECONCILE_MAX_AGE_HOURS -> warn). The broker's M1 is kept in the store
  table `bars_1m_broker` (source = account), so broker history accumulates for the survival check below.
  Back-fill (quant review of fix/arm-integrity-voids, M1): the 24 h pull alone left a permanent hole after a missed or
  late run or a short broker reply, and the nightly discovered-arm read (research/arm_integrity.py) needs the M1 to
  observe each decision's window (no hole over 2 h of open minutes). So each run also re-pulls, newest first, the
  UTC days from BACKFILL_MAX before the run up to its window whose stored M1 lacks more than BACKFILL_SLACK minutes
  the session table expects open (one get_bars_range call per day, at most 1,440 bars, within BACKFILL_BUDGET_S per
  account; a run more than BACKFILL_MAX late leaves the days before that to `m1-backfill`);
  `python -m goldbot.ops.run m1-backfill` does the same by hand over READ_DAYS (goldbot/ops/m1_backfill.py). Every
  write of `bars_1m_broker` keeps the first stored copy of a minute (only minutes not stored yet are written, with
  their write time as `available_utc`), so a re-pull never overwrites a stored minute. The back-fill is never graded
  and emits no divergence event: the report, its counts and its dq_events are the 24 h window's, as before; a failed
  back-fill call is one `reconcile_backfill_failed` warning and a note.

* D20 spike confirmation. The same run screens both feeds with check_bars and keeps a spike warning only when the
  other feed shows no matching move (quality.confirm_spikes).

* D23/F10 survival. "Every signal must survive on both feeds"; "a signal that only works on broker-fed bars is treated
  as a feed artefact and dropped." `survival_check` runs the rule-only screen (research.screen) of one specialist
  configuration on Dukascopy bars and on broker bars over their common period outside the holdout, each feed on its
  own bars (same code, same windows). With D = Dukascopy's gross rule-only result and B = the broker's:

      survives      <=>  D: mean R > 0 and t >= SURVIVE_DUKA_T (2.0, the screen's MIN_T)
                         B: mean R > 0 and t >= SURVIVE_BROKER_T (1.0)
      insufficient  <=>  overlap < MIN_OVERLAP_DAYS (90) calendar days, or fewer than MIN_OVERLAP_EVENTS (100)
                         gross events on either feed
      broker_only   <=>  B passes its band (mean R > 0, t >= 2.0) and D does not: a feed artefact, dropped
      fails         <=>  D passes its band and B does not (wrong sign or t < 1.0)
      no_signal     <=>  neither feed shows the signal on the overlap

  Only "survives" passes. The check can only discard a configuration that was already screened (and recorded as a
  trial), never select one, so it is not charged to the trial budget; the holdout window is cut out of the overlap.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from goldbot.base import Record, UtcTimestamp, load_record_json, write_atomic
from goldbot.data.calendar import DEFAULT_SESSIONS, SessionTable
from goldbot.data.quality import DQEvent, check_bars, confirm_spikes, events_frame
from goldbot.data.resample import BAR_COLUMNS, ticks_to_1m
from goldbot.data.store import Store
from goldbot.data.timeutil import epoch_ns

if TYPE_CHECKING:
    from goldbot.ops.health import Check, HealthContext, Status

# ------------------------------------------------------------------------------------------- D12 reconciliation
POINT_DEFAULT = 0.01              # XAUUSD point on both brokers when the terminal's symbol_info is unavailable
CLOSE_TOL_POINTS = 2.0            # a close more than 2 points away from the broker's is a mismatch
WARN_FRACTION = 0.005             # diverging minutes / broker minutes above this: warning
ERROR_FRACTION = 0.05             # ... above this: error
MIN_COMPARED = 60                 # fewer engine minutes compared than this: divergence is at most a warning
EDGE_WARN, EDGE_ERROR = 0.05, 0.20  # skipped edge minutes / matched minutes above these: warning, error
BIAS_SHARE = 0.6                  # one-sided share of compared minutes beyond the tolerance: an offset, not lag
STALE_RUN = 5                     # consecutive engine minutes with one identical close while the broker moves: frozen
QUARANTINE_WARN = 0.05            # quarantined minutes / the window's broker minutes above this: at least a warning
STALL_FRACTION = 0.5              # broker minutes the engine lacks while its heartbeat shows it up: above this, error
_COUNTS = ("broker_minutes", "engine_minutes", "matched", "edge_excluded", "close_mismatch", "missing_engine",
           "missing_broker", "missing_engine_up", "up_minutes", "stale_minutes", "quarantined_minutes",
           "missing_broker_short")
_RANK = {"ok": 0, "warning": 1, "error": 2}
RECONCILE_WINDOW = pd.Timedelta(days=1)
RECONCILE_BARS = 1500             # M1 bars asked of a broker without get_bars_range (a day is at most 1,440)
RECONCILE_MAX_AGE_HOURS = 96      # the job runs Mon-Fri: an older report (a missed weekday) warns
BROKER_TABLE = "bars_1m_broker"
BACKFILL_MAX = pd.Timedelta(days=7)       # each run re-pulls holes in the broker's M1 back to this far before it
BACKFILL_CHUNK = pd.Timedelta(days=1)     # one get_bars_range call: one UTC day, at most 1,440 M1 bars (as the window)
BACKFILL_SLACK = 5                        # open minutes a day's stored M1 may lack (quiet minutes) before a re-pull
BACKFILL_BUDGET_S = 120.0                 # per account per run: the scheduler is single-threaded (23:25 broker_ledger)
BACKFILL_PAUSE_S = 0.5                    # between the nightly back-fill's bridge calls (the bridge serves the engine)


def reconcile_file(state_dir: Path, account_id: str) -> Path:
    return Path(state_dir) / f"reconcile_{account_id}.json"


class ReconcileReport(Record):
    account_id: str
    ts_utc: UtcTimestamp
    window_from: UtcTimestamp
    window_to: UtcTimestamp
    tolerance: float                       # price units (CLOSE_TOL_POINTS x point)
    broker_minutes: int
    engine_minutes: int
    matched: int                           # minutes on both feeds
    close_mismatch: int
    missing_engine: int
    missing_broker: int
    max_close_diff: float
    divergence: float                      # (close_mismatch + stale + missing_broker - short) / engine minutes
    severity: str                          # "ok" | "warning" | "error"
    spikes_flagged: int = 0                # spikes check_bars flagged on either feed
    spikes_unconfirmed: int = 0            # ... of which the other feed shows no matching move (kept as warnings)
    note: str = ""
    edge_excluded: int = 0                 # partial minutes either side of an engine gap (>= 2 minutes), not compared
    quarantined_minutes: int = 0           # broker minutes inside quarantined spans (data/quarantine.py), not compared
    up_minutes: int = 0                    # broker minutes inside the engine's current run (loop heartbeat)
    missing_engine_up: int = 0             # ... of which the engine has no bar (a stalled feed, not a stop)
    close_lag: int = 0                     # closes off the broker's by > tolerance but inside its range (sampling lag)
    close_bias: float = 0.0                # median engine - broker close over compared minutes
    close_bias_share: float = 0.0          # larger one-sided share of compared minutes off by > tolerance
    stale_minutes: int = 0                 # minutes in frozen engine-close runs while the broker moved
    missing_broker_short: int = 0          # missing_broker outside the span the broker returned: coverage, not price
    broker_fetch: str = ""                 # "range" (get_bars_range over the window) | "last_n" (get_bars fallback)
    backfill: dict[str, Any] = {}          # BackfillResult of the days before the window (never graded)

    def save(self, state_dir: Path) -> None:
        write_atomic(reconcile_file(state_dir, self.account_id), self.model_dump_json(indent=1), durable=False)


def broker_m1_bars(raw: pd.DataFrame, point: float = POINT_DEFAULT) -> pd.DataFrame:
    """The broker's M1 (MT5 rates: bid OHLC, tick volume, spread in points) in the store's bar columns: ask = bid +
    spread x point, spread_mean = spread_max = spread x point, visible at minute close."""
    if raw is None or raw.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)
    r = raw.copy()
    ts = pd.to_datetime(r["ts_utc"], utc=True)
    spread = r["spread"].astype(float) * point if "spread" in r.columns else pd.Series(0.0, index=r.index)
    out = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(seconds=60)})
    for f in ("open", "high", "low", "close"):
        out[f"bid_{f}"] = r[f].astype(float)
        out[f"ask_{f}"] = r[f].astype(float) + spread
    out["tick_count"] = r["tick_count"].astype(float) if "tick_count" in r.columns else 0.0
    out["spread_mean"], out["spread_max"] = spread, spread
    return out.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc").reset_index(drop=True)[BAR_COLUMNS]


def _severity(fraction: float) -> str:
    return "error" if fraction > ERROR_FRACTION else ("warning" if fraction > WARN_FRACTION else "ok")


def stalled(missing_engine_up: int, up_minutes: int) -> bool:
    """The engine was up (loop heartbeat) for enough broker minutes and stored no bar for most of them."""
    return up_minutes >= MIN_COMPARED and missing_engine_up / up_minutes > STALL_FRACTION


def biased(close_bias: float, close_bias_share: float, tolerance: float) -> bool:
    """A one-sided close offset beyond the tolerance on most compared minutes (module docstring)."""
    return abs(close_bias) > tolerance + 1e-9 and close_bias_share >= BIAS_SHARE


def stale_mask(engine_close: pd.Series, broker_close: pd.Series, tolerance: float) -> np.ndarray:
    """Compared minutes (time-ordered, same index) in runs of >= STALE_RUN consecutive minutes with one identical
    engine close while the broker's close moved more than `tolerance` over the run."""
    out = np.zeros(len(engine_close), dtype=bool)
    if len(engine_close) < STALE_RUN:
        return out
    idx = pd.DatetimeIndex(engine_close.index)
    ec, bc = engine_close.to_numpy(), broker_close.to_numpy()
    new = np.ones(len(ec), dtype=bool)
    new[1:] = (ec[1:] != ec[:-1]) | (np.diff(idx.to_numpy()) != np.timedelta64(60, "s"))
    starts = np.flatnonzero(new)
    for a, z in zip(starts, [*starts[1:], len(ec)]):
        if z - a >= STALE_RUN and bc[a:z].max() - bc[a:z].min() > tolerance + 1e-9:
            out[a:z] = True
    return out


def grade(*, broker_minutes: int, engine_minutes: int, matched: int, edge_excluded: int, close_mismatch: int,
          missing_engine: int, missing_broker: int, missing_engine_up: int = 0, up_minutes: int = 0,
          stale_minutes: int = 0, quarantined_minutes: int = 0, close_bias: float = 0.0, close_bias_share: float = 0.0,
          tolerance: float = CLOSE_TOL_POINTS * POINT_DEFAULT, missing_broker_short: int = 0) -> tuple[float, str]:
    """(divergence, severity) from a reconciliation's counts (module docstring). Health grades a stored report with
    it too, so a rule change applies to the last report at once (an older report lacks the newer counts: 0)."""
    short = min(max(missing_broker_short, 0), missing_broker)
    missing_broker -= short                # the broker did not serve those minutes: coverage, graded below
    div = (close_mismatch + stale_minutes + missing_broker) / engine_minutes if engine_minutes else 0.0
    edges = edge_excluded / matched if matched else 0.0
    sev = max(_severity(div), "error" if edges > EDGE_ERROR else "warning" if edges > EDGE_WARN else "ok",
              key=_RANK.__getitem__)
    if quarantined_minutes / max(broker_minutes + quarantined_minutes, 1) > QUARANTINE_WARN and sev == "ok":
        sev = "warning"                    # a quarantined window is reported, never silently ok
    if biased(close_bias, close_bias_share, tolerance):
        sev = "error"                      # another price stream: capped below when too few minutes were compared
    if sev == "error" and matched - edge_excluded + missing_broker < MIN_COMPARED:
        sev = "warning"                    # a handful of minutes cannot show a price fault
    if broker_minutes and missing_engine / broker_minutes > WARN_FRACTION and sev == "ok":
        sev = "warning"                    # a coverage gap: the engine was stopped or not collecting
    if engine_minutes and short / engine_minutes > WARN_FRACTION and sev == "ok":
        sev = "warning"                    # a short broker return: the terminal served less than the window
    if stalled(missing_engine_up, up_minutes) or (broker_minutes and not engine_minutes):
        sev = "error"
    return div, sev


def reconcile(engine: pd.DataFrame, broker: pd.DataFrame, *, start: pd.Timestamp, end: pd.Timestamp,
              tolerance: float, sessions: SessionTable = DEFAULT_SESSIONS,
              engine_up: list[tuple[pd.Timestamp, pd.Timestamp]] | None = None,
              quarantined: list[tuple[pd.Timestamp, pd.Timestamp]] | None = None) -> dict[str, Any]:
    """Minute-by-minute comparison over in-session minutes in [start, end) (see the module docstring). `engine_up`:
    the engine's runs [started, last beat] per its loop heartbeat (None or []: no evidence it was up)."""
    def frame(b: pd.DataFrame) -> pd.DataFrame:
        cols = ["bid_close", "bid_high", "bid_low"]
        if b.empty:
            return pd.DataFrame(columns=cols, index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
        ts = pd.DatetimeIndex(pd.to_datetime(b["ts_utc"], utc=True)).as_unit("ns")
        # a frame with closes only has no range: its minute range is the close itself
        b = b.assign(**{c: b[c] if c in b.columns else b["bid_close"] for c in cols[1:]})
        f = pd.DataFrame(b[cols].astype(float).to_numpy(), index=ts, columns=cols)
        f = f[~f.index.duplicated(keep="last")]
        f = f[(f.index >= start) & (f.index < end)]
        for qa, qb in quarantined or []:          # quarantined spans (data/quarantine.py): reported, not compared
            f = f[(f.index < qa) | (f.index >= qb)]
        return f[sessions.is_open(pd.DatetimeIndex(f.index))] if len(f) else f
    ef, bf = frame(engine).sort_index(), frame(broker).sort_index()
    n_quarantined = 0
    if quarantined and not broker.empty:
        bts = pd.DatetimeIndex(pd.to_datetime(broker["ts_utc"], utc=True))
        bts = bts[(bts >= start) & (bts < end)]
        bts = bts[sessions.is_open(bts)] if len(bts) else bts
        n_quarantined = len(bts) - len(bf)
    e, b = ef["bid_close"], bf["bid_close"]
    both = e.index.intersection(b.index)
    # either side of a gap of >= 2 broker minutes the engine lacks, its minute is partial (stopped or started inside
    # it): that close is not compared. A one-minute gap is no edge, so a flapping feed is still compared in full
    miss = ~b.index.isin(e.index)
    gap_next, gap_prev = np.zeros(len(b), dtype=bool), np.zeros(len(b), dtype=bool)
    if len(b) >= 3:
        gap_next[:-2] = miss[1:-1] & miss[2:]
        gap_prev[2:] = miss[1:-1] & miss[:-2]
    edge = both.intersection(b.index[gap_next | gap_prev])
    cmp = both.difference(edge)
    ec, bc = ef.reindex(cmp), bf.reindex(cmp)
    signed = ec["bid_close"] - bc["bid_close"]
    diff = signed.abs()
    lo, hi = bc["bid_low"] - tolerance - 1e-9, bc["bid_high"] + tolerance + 1e-9
    # the engine's ticks are a sample of the broker's: each engine price lies inside the broker's minute range
    outside = ((ec["bid_close"] < lo) | (ec["bid_close"] > hi) | (ec["bid_high"] > hi) | (ec["bid_low"] < lo))
    stale = stale_mask(ec["bid_close"], bc["bid_close"], tolerance) & ~outside.to_numpy()
    over = diff > tolerance + 1e-9
    in_run = np.zeros(len(b), dtype=bool)
    for frm, to in engine_up or []:
        in_run |= (b.index >= frm.ceil("min")) & (b.index < to)
    up = b.index[in_run]
    # the span the broker returned for the window (before the session and quarantine filters): engine minutes outside
    # it were not served, so they are coverage, not divergence. No broker bar at all: every engine minute is outside
    bts_all = pd.DatetimeIndex(pd.to_datetime(broker["ts_utc"], utc=True)) if not broker.empty else \
        pd.DatetimeIndex([], tz="UTC")
    bts_all = bts_all[(bts_all >= start) & (bts_all < end)]
    no_broker = e.index.difference(b.index)
    if len(bts_all):
        short = no_broker[(no_broker < bts_all.min()) | (no_broker > bts_all.max())]
    else:
        short = no_broker
    n: dict[str, Any] = {"broker_minutes": len(b), "engine_minutes": len(e), "matched": len(both),
         "close_mismatch": int(outside.sum()), "edge_excluded": len(edge),
         "close_lag": int((over & ~outside & ~stale).sum()), "stale_minutes": int(stale.sum()),
         "close_bias": float(signed.median()) if len(signed) else 0.0,
         "close_bias_share": float(max((over & (signed > 0)).mean(), (over & (signed < 0)).mean())) if len(signed) else 0.0,

         "missing_engine": len(b.index.difference(e.index)), "missing_broker": len(e.index.difference(b.index)),
         "max_close_diff": float(diff.max()) if len(diff) else 0.0, "up_minutes": len(up),
         "missing_engine_up": len(up.difference(e.index)), "quarantined_minutes": int(n_quarantined),
         "missing_broker_short": len(short)}
    n["divergence"], n["severity"] = grade(**{k: n[k] for k in _COUNTS}, close_bias=n["close_bias"],
                                           close_bias_share=n["close_bias_share"], tolerance=tolerance)
    first = {"close_mismatch": outside.index[outside.to_numpy()],
             "missing_engine": b.index.difference(e.index), "missing_broker": no_broker.difference(short),
             "broker_short": short}
    n["first"] = {k: (pd.Timestamp(v[0]) if len(v) else None) for k, v in first.items()}
    return n


def _point(broker: Any, symbol: str) -> float:
    try:
        p = float(broker.symbol_info(symbol).point)
        return p if p > 0 else POINT_DEFAULT
    except Exception:            # an unreachable terminal is reported by get_bars below; the default point suffices
        return POINT_DEFAULT


def _broker_window(broker: Any, symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> tuple[pd.DataFrame, str, str]:
    """(raw M1, fetch, note): the broker's M1 over [start, end) by range (get_bars_range, MT5 copy_rates_range over
    [start, last minute]), else the last RECONCILE_BARS bars (get_bars): a broker without the method, or a v5 bridge
    refusing it. Read-only both ways; a failing get_bars raises as before."""
    note = ""
    if callable(getattr(broker, "get_bars_range", None)):
        try:
            return broker.get_bars_range(symbol, "1m", start, end - pd.Timedelta(minutes=1)), "range", ""
        except Exception as exc:          # an older bridge (HTTP 403) or a terminal error: the last-N read still works
            note = f"get_bars_range failed ({type(exc).__name__}: {str(exc)[:120]}); read the last {RECONCILE_BARS} bars"
    return broker.get_bars(symbol, "1m", RECONCILE_BARS), "last_n", note


def _engine_runs(state_dir: Path | None, account_id: str) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """[started, last beat] of the engine's runs from its loop heartbeat (goldbot.ops.watchdog loop_heartbeat_path,
    read here without importing ops): the earlier runs it keeps (`runs`) and the current one; [] without one."""
    if state_dir is None:
        return []
    try:
        hb = json.loads((Path(state_dir) / f"heartbeat_engine-{account_id}.json").read_text())
        spans = [*(hb.get("runs") or []), (hb["started"], hb["ts"])]
        return [(pd.Timestamp(float(a), unit="s", tz="UTC"), pd.Timestamp(float(b), unit="s", tz="UTC"))
                for a, b in spans]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


class BackfillResult(Record):
    """One back-fill of an account's broker M1 over [window_from, window_to)."""
    account_id: str
    window_from: UtcTimestamp
    window_to: UtcTimestamp
    chunks: int = 0                        # UTC days in the window
    chunks_needed: int = 0                 # ... whose stored M1 lacked more than BACKFILL_SLACK open minutes
    chunks_pulled: int = 0                 # ... asked of the broker
    minutes_added: int = 0                 # minutes not stored before, written
    open_missing: int = 0                  # open minutes still without a stored M1 bar after the run
    max_open_hole: int = 0                 # the longest run of them (minutes); the arm read needs <= 120
    first_stored: UtcTimestamp | None = None
    stopped: str = ""                      # "" | "budget" | "no_range" | "errors"
    errors: list[str] = []


def _stored_m1(store: Store, account_id: str, symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> np.ndarray:
    got = store.read(BROKER_TABLE, source=account_id, symbol=symbol, start=start, end=end, columns=["ts_utc"])
    if got is None or got.empty:
        return np.zeros(0, dtype=np.int64)
    return np.unique(epoch_ns(pd.DatetimeIndex(pd.to_datetime(got["ts_utc"], utc=True))))


def store_new_m1(store: Store, bb: pd.DataFrame, account_id: str, symbol: str) -> int:
    """Append the broker's M1 rows `bb` (broker_m1_bars) to BROKER_TABLE, only the minutes not stored yet: the first
    copy of a minute and its write time are kept (point in time: a re-pull never overwrites a stored minute). The check
    and the write are one step under the partition lock (Store.append keep="first"), so a by-hand m1-backfill
    overlapping the nightly reconcile never lets a later copy win. Returns the minutes written; `available_utc` is the
    write time (wall clock)."""
    if bb.empty:
        return 0
    return store.append(BROKER_TABLE, bb.assign(available_utc=pd.Timestamp.now("UTC")), source=account_id,
                        symbol=symbol, keep="first")


def _open_holes(stored: np.ndarray, start: pd.Timestamp, end: pd.Timestamp,
                sessions: SessionTable) -> tuple[int, int]:
    """(open minutes in [start, end) without a stored bar, the longest consecutive run of them)."""
    grid = pd.date_range(start, end, freq="min", inclusive="left")
    if not len(grid):
        return 0, 0
    miss = np.asarray(sessions.expected_open(grid), dtype=bool) & ~np.isin(epoch_ns(grid), stored)
    if not miss.any():
        return 0, 0
    edges = np.diff(np.concatenate(([0], miss.astype(np.int8), [0])))
    runs = np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)
    return int(miss.sum()), int(runs.max())


def backfill_broker_m1(store: Store, broker: Any, account_id: str, symbol: str, *, start: pd.Timestamp,
                       end: pd.Timestamp, sessions: SessionTable = DEFAULT_SESSIONS, budget_s: float | None = None,
                       pause_s: float = 0.0, clock: Callable[[], float] | None = None) -> BackfillResult:
    """Re-pull the broker's M1 over [start, end), newest UTC day first, for each day whose stored M1 lacks more than
    BACKFILL_SLACK minutes the session table expects open: one get_bars_range call per day, only new minutes written
    (store_new_m1). Read-only on the broker; idempotent (a complete day is never asked again). Stops at `budget_s`
    (clock seconds since the start), on a broker without get_bars_range, or after two failed calls in a row; a failed
    call is reported in `errors`, never raised. `pause_s` paces the calls (a by-hand run next to the live engine)."""
    tick = clock or time.monotonic
    start = pd.Timestamp(start).tz_convert("UTC").floor("min")
    end = pd.Timestamp(end).tz_convert("UTC").floor("min")
    out = BackfillResult(account_id=account_id, window_from=start, window_to=end)
    if start >= end:
        return out
    days = list(pd.date_range(start.floor("D"), end, freq=BACKFILL_CHUNK, inclusive="left"))
    chunks = [(max(d, start), min(d + BACKFILL_CHUNK, end)) for d in reversed(days)]
    chunks = [(a, b) for a, b in chunks if a < b]
    out.chunks = len(chunks)
    stored = _stored_m1(store, account_id, symbol, start, end)
    needed = [(a, b) for a, b in chunks if _open_holes(stored, a, b, sessions)[0] > BACKFILL_SLACK]
    out.chunks_needed = len(needed)
    can_range = callable(getattr(broker, "get_bars_range", None))
    if needed and not can_range:
        out.stopped = "no_range"
    point = _point(broker, symbol) if needed and can_range else POINT_DEFAULT
    t0, failed_in_row = tick(), 0
    for i, (a, b) in enumerate(needed if can_range else []):
        if budget_s is not None and tick() - t0 > budget_s:
            out.stopped = "budget"
            break
        if i and pause_s > 0:
            time.sleep(pause_s)
        out.chunks_pulled += 1
        try:
            raw = broker.get_bars_range(symbol, "1m", a, b - pd.Timedelta(minutes=1))
        except Exception as exc:          # a busy bridge or a terminal error: told, the next run tries again
            out.errors.append(f"{a:%Y-%m-%d}: {type(exc).__name__}: {str(exc)[:120]}")
            failed_in_row += 1
            if failed_in_row >= 2:
                out.stopped = "errors"
                break
            continue
        failed_in_row = 0
        bb = broker_m1_bars(raw, point)
        bb = bb[(bb["ts_utc"] >= a) & (bb["ts_utc"] < b)].reset_index(drop=True)
        out.minutes_added += store_new_m1(store, bb, account_id, symbol)
    stored = _stored_m1(store, account_id, symbol, start, end)
    out.open_missing, out.max_open_hole = _open_holes(stored, start, end, sessions)
    out.first_stored = pd.Timestamp(int(stored[0]), tz="UTC") if len(stored) else None
    return out


def reconcile_account(store: Store, broker: Any, account_id: str, symbol: str, now: pd.Timestamp, *,
                      state_dir: Path | None = None, sessions: SessionTable = DEFAULT_SESSIONS,
                      backfill: pd.Timedelta = BACKFILL_MAX,
                      backfill_budget_s: float = BACKFILL_BUDGET_S) -> ReconcileReport:
    """D12 for one account over the day before `now` (the current, incomplete minute excluded): engine bars from the
    account's stored ticks against the broker's M1; writes the broker's M1 to `bars_1m_broker`, the divergence and
    unconfirmed-spike events to dq_events (source = account) and, with `state_dir`, the report file. Then back-fills
    the broker's M1 holes from `backfill` before `now` up to the window (module docstring; never graded)."""
    end = pd.Timestamp(now).tz_convert("UTC").floor("min")
    start = end - RECONCILE_WINDOW
    point = _point(broker, symbol)
    tol = CLOSE_TOL_POINTS * point
    raw, fetch, fetch_note = _broker_window(broker, symbol, start, end)
    bb = broker_m1_bars(raw, point)
    bb = bb[(bb["ts_utc"] >= start) & (bb["ts_utc"] < end)].reset_index(drop=True)
    ticks = store.read("ticks", source=account_id, symbol=symbol, start=start, end=end)
    eb = ticks_to_1m(ticks[["ts_utc", "bid", "ask"]], sessions) if not ticks.empty else pd.DataFrame(columns=BAR_COLUMNS)
    from goldbot.data.quarantine import spans
    n = reconcile(eb, bb, start=start, end=end, tolerance=tol, sessions=sessions,
                  engine_up=_engine_runs(state_dir, account_id),
                  quarantined=spans(store, source=account_id, symbol=symbol, start=start, end=end))
    events: list[DQEvent] = []
    for kind, label in (("close_mismatch", f"engine prices more than {tol:.2f} outside the broker's M1 range (max close "
                                           f"difference {n['max_close_diff']:.2f})"),
                        ("missing_engine", "broker M1 minutes with no engine bar"),
                        ("missing_broker", "engine bars with no broker M1 minute inside the span the broker returned"),
                        ("stale_minutes", "minutes with a frozen engine close while the broker moved")):
        count = n[kind] - n["missing_broker_short"] if kind == "missing_broker" else n[kind]
        if count:
            gap_only = (kind == "missing_engine" and n["engine_minutes"] > 0          # an outage, not a price fault
                        and not stalled(n["missing_engine_up"], n["up_minutes"]))
            events.append(DQEvent(ts_utc=n["first"][kind], check=f"reconcile_{kind}",
                                  severity="error" if n["severity"] == "error" and not gap_only else "warning",
                                  detail=f"{count} {label} of {n['broker_minutes']} ({n['divergence']:.2%} diverging)"))
    if n["missing_broker_short"]:             # the broker served less than the window: coverage, never a price fault
        events.append(DQEvent(ts_utc=n["first"]["broker_short"], check="reconcile_broker_short", severity="warning",
                              detail=f"broker coverage: {n['missing_broker_short']} of {n['engine_minutes']} engine "
                                     f"minutes outside the {n['broker_minutes']} M1 minutes the broker returned "
                                     f"({fetch})"))
    # D20: a spike on one feed is a warning only with no matching move on the other
    flagged = unconfirmed = 0
    for mine, other, name in ((eb, bb, "broker M1"), (bb, eb, "engine bars")):
        if len(mine) < 2:
            continue
        checked, ev = check_bars(mine.assign(dq_flag="")[BAR_COLUMNS], sessions=sessions)
        _, kept = confirm_spikes(checked, ev, other)
        flagged += sum(e.check == "spike" for e in ev)
        for e in kept:
            if e.check == "spike":
                unconfirmed += 1
                events.append(DQEvent(ts_utc=e.ts_utc, check="spike", severity="warning",
                                      detail=f"{'broker' if mine is bb else 'engine'} feed: {e.detail}; no match on the {name}"))
    note = ""
    if n["broker_minutes"] and not n["engine_minutes"]:
        note = "the engine stored no ticks in the window (engine down or not collecting)"
    elif not n["broker_minutes"]:
        note = "the broker returned no M1 bars in the window (market closed or terminal disconnected)"
    # available_utc = the write time (wall clock, not `now`): point in time for every reader of these minutes; a
    # minute already stored (a re-run, a late run overlapping the last) keeps its first copy
    store_new_m1(store, bb, account_id, symbol)
    filled: BackfillResult | None = None
    if backfill > pd.Timedelta(0):
        try:                                  # any failure in it (a store read across a month, the point, a write) is
            filled = backfill_broker_m1(      # a warning: the 24 h report and its events are still saved
                store, broker, account_id, symbol, start=end - backfill, end=start, sessions=sessions,
                budget_s=backfill_budget_s, pause_s=BACKFILL_PAUSE_S)
        except Exception as exc:              # noqa: BLE001 - told as reconcile_backfill_failed, tried again next run
            filled = BackfillResult(account_id=account_id, window_from=end - backfill, window_to=start,
                                    stopped="errors", errors=[f"{type(exc).__name__}: {str(exc)[:120]}"])
        if filled.errors:
            events.append(DQEvent(ts_utc=filled.window_to, check="reconcile_backfill_failed", severity="warning",
                                  detail=f"broker M1 back-fill: {len(filled.errors)} failed calls "
                                         f"({filled.errors[0]}); {filled.max_open_hole} open minutes in the longest "
                                         "hole left, tried again next run"))
    fill_note = ""
    if filled is not None and (filled.errors or filled.stopped):
        fill_note = (f"broker M1 back-fill {filled.stopped or 'partial'}: {filled.chunks_pulled} of "
                     f"{filled.chunks_needed} days pulled" + (f", {filled.errors[0]}" if filled.errors else ""))
    note = "; ".join(x for x in (note, fetch_note, fill_note) if x)
    if events:
        store.append("dq_events", events_frame(events), source=account_id, symbol=symbol, dedupe=False)
    rep = ReconcileReport(account_id=account_id, ts_utc=pd.Timestamp(now), window_from=start, window_to=end,
                          tolerance=tol, spikes_flagged=flagged, spikes_unconfirmed=unconfirmed, note=note,
                          broker_fetch=fetch,
                          backfill=filled.model_dump(mode="json") if filled is not None else {},
                          **{k: v for k, v in n.items() if k != "first"})
    if state_dir is not None:
        rep.save(state_dir)
    return rep


def _feed_status(ctx: "HealthContext", account_id: str) -> "tuple[Status, str]":
    """The D12 half of reconcile:<account>, over state/reconcile_<account>.json (the daily feed_reconcile job)."""
    f = reconcile_file(ctx.state_dir, account_id)
    if not f.exists():
        return "ok", "no reconciliation yet (feed_reconcile has not run)"
    try:
        r = load_record_json(ReconcileReport, f.read_text(), source="reconcile_<account>.json")
    except (ValueError, OSError) as exc:
        return "warn", f"reconcile file unreadable: {exc}"
    age_h = (ctx.now - r.ts_utc).total_seconds() / 3600
    edges = f", {r.edge_excluded} stop/restart-edge minutes not compared" if r.edge_excluded else ""
    short = min(r.missing_broker_short, r.missing_broker)
    msg = (f"divergence {r.divergence:.2%} over {r.engine_minutes} engine minutes (outside the broker's range "
           f"{r.close_mismatch}, missing broker {r.missing_broker - short}{edges}); {r.spikes_unconfirmed} unconfirmed "
           "spikes")
    if short:
        msg += (f"; broker coverage short: the broker returned {r.broker_minutes} M1 minutes, {short} engine minutes "
                "outside them not compared (a coverage gap on the broker's side, not a price fault)")
    if r.stale_minutes:
        msg += f"; {r.stale_minutes} minutes with a frozen engine close while the broker moved"
    if biased(r.close_bias, r.close_bias_share, r.tolerance):
        msg += (f"; median close difference {r.close_bias:+.2f}, {r.close_bias_share:.0%} of minutes off one way: a "
                "systematic price offset, check the price source")
    if stalled(r.missing_engine_up, r.up_minutes):
        msg += (f"; engine bars missing for {r.missing_engine_up} of {r.up_minutes} broker minutes while the engine was "
                "up (loop heartbeat): a stalled feed, check the bridge and the terminal")
    elif r.missing_engine_up:
        # SRE 2026-12-10 (icm-probe 12-09): three ~4-minute bridge outages with the engine up read as "engine stopped"
        msg += (f"; {r.missing_engine} of {r.broker_minutes} broker minutes missing while the engine was up (loop "
                f"heartbeat): a bridge or feed outage, a coverage gap, not a price fault (dq_events "
                "reconcile_missing_engine has the first; read the engine journal around it)")
    elif r.missing_engine:
        msg += (f"; engine bars missing for {r.missing_engine} of {r.broker_minutes} broker minutes (engine stopped or "
                "not collecting: a coverage gap, not a price fault)")
    if r.quarantined_minutes:
        msg += (f"; {r.quarantined_minutes} broker minutes in a quarantined span not compared (rows in "
                "ticks_quarantine/bars_quarantine, span in dq_events)")
    if r.close_lag:                        # reported after every graded item: it never moves the grade
        msg += (f"; {r.close_lag} closes inside the broker's minute range but off its close (sampling, not graded; max "
                f"{r.max_close_diff:.2f}): the engine samples last_tick and misses the minute's last ticks")
    msg += f"; {r.note}" if r.note else ""
    if age_h > RECONCILE_MAX_AGE_HOURS:
        return "warn", f"last reconciliation {age_h:.0f} h ago: {msg}"
    _, severity = grade(**{k: getattr(r, k) for k in _COUNTS}, close_bias=r.close_bias,
                        close_bias_share=r.close_bias_share, tolerance=r.tolerance)
    status: Status = "fail" if severity == "error" else "warn" if severity == "warning" else "ok"
    return status, msg


def check_reconciliation(ctx: "HealthContext", account_id: str) -> "Check":
    """reconcile:<account>: the system against its broker, one check per account and the worse of two reports. The
    feed (D12, state/reconcile_<account>.json: warning warn, error fail) and the broker ledger (goldbot/ops/ledger.py,
    aux.db: any trade difference warns, a balance change its deals do not explain fails; GAP-07/GAP-08)."""
    from goldbot.ops.health import Check, _worst
    from goldbot.ops.ledger import ledger_status
    feed_status, feed_msg = _feed_status(ctx, account_id)
    ledger = ledger_status(ctx, account_id)
    if ledger is None:
        return Check(name=f"reconcile:{account_id}", status=feed_status, reason=feed_msg)
    return Check(name=f"reconcile:{account_id}", status=_worst([feed_status, ledger[0]]),
                 reason=f"feed: {feed_msg} | ledger: {ledger[1]}")


# ------------------------------------------------------------------------------------------- D23/F10 survival
SURVIVE_DUKA_T = 2.0              # = research.screen.MIN_T: the significance band a signal must reach on Dukascopy
SURVIVE_BROKER_T = 1.0            # the broker feed must agree in sign with at least this t
MIN_OVERLAP_DAYS = 90
MIN_OVERLAP_EVENTS = 100
SURVIVAL_RULE = (f"Dukascopy gross mean R > 0 with t >= {SURVIVE_DUKA_T} and broker gross mean R > 0 with t >= "
                 f"{SURVIVE_BROKER_T}, on the common period outside the holdout (>= {MIN_OVERLAP_DAYS} days, "
                 f">= {MIN_OVERLAP_EVENTS} events per feed)")


class SurvivalResult(Record):
    verdict: str                      # survives | fails | broker_only | no_signal | insufficient_overlap
    passed: bool
    rule: str = SURVIVAL_RULE
    overlap_from: UtcTimestamp | None = None
    overlap_to: UtcTimestamp | None = None
    overlap_days: float = 0.0
    dukascopy: dict[str, Any] = {}    # {"n", "mean_r", "t"} gross rule-only on the overlap
    broker: dict[str, Any] = {}
    detail: str = ""


def _band(r: dict[str, Any], t_min: float) -> bool:
    return int(r.get("n", 0)) > 0 and float(r.get("mean_r", 0.0)) > 0 and float(r.get("t", 0.0)) >= t_min


def survival_verdict(duka: dict[str, Any], broker: dict[str, Any], overlap_days: float) -> tuple[str, str]:
    """(verdict, detail) from the two feeds' gross rule-only results ({"n", "mean_r", "t"}) on their overlap."""
    nd, nb = int(duka.get("n", 0)), int(broker.get("n", 0))
    if overlap_days < MIN_OVERLAP_DAYS or nd < MIN_OVERLAP_EVENTS or nb < MIN_OVERLAP_EVENTS:
        return "insufficient_overlap", (f"{overlap_days:.0f} days, {nd} Dukascopy / {nb} broker events (need "
                                        f"{MIN_OVERLAP_DAYS} days and {MIN_OVERLAP_EVENTS} events each); broker history "
                                        "accumulates on the VPS (bars_1m_broker)")
    d_sig, b_sig = _band(duka, SURVIVE_DUKA_T), _band(broker, SURVIVE_DUKA_T)
    if d_sig and _band(broker, SURVIVE_BROKER_T):
        return "survives", "both feeds agree in sign and significance"
    if d_sig:
        return "fails", (f"Dukascopy t {float(duka.get('t', 0)):.2f}, broker mean R {float(broker.get('mean_r', 0)):+.3f} "
                         f"t {float(broker.get('t', 0)):.2f} (need > 0 and >= {SURVIVE_BROKER_T})")
    if b_sig:
        return "broker_only", "significant on broker bars only: a feed artefact, dropped (design F10)"
    return "no_signal", "neither feed shows the signal on the overlap"


def overlap_segments(duka: pd.DataFrame, broker: pd.DataFrame,
                     holdout: tuple[pd.Timestamp, pd.Timestamp] | None) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """[start, end) pieces of the common period of the two 1m frames, with the holdout window cut out."""
    if duka.empty or broker.empty:
        return []
    td, tb = pd.to_datetime(duka["ts_utc"], utc=True), pd.to_datetime(broker["ts_utc"], utc=True)
    s, e = max(td.min(), tb.min()), min(td.max(), tb.max()) + pd.Timedelta(minutes=1)
    if s >= e:
        return []
    if holdout is None or holdout[1] <= s or holdout[0] >= e:
        return [(s, e)]
    return [(a, b) for a, b in ((s, min(e, holdout[0])), (max(s, holdout[1]), e)) if a < b]


def _rule_on(spec: Any, b1: pd.DataFrame, segments: list[tuple[pd.Timestamp, pd.Timestamp]],
             extra_cost_usd: float) -> dict[str, Any]:
    """Gross rule-only result (the screen's numbers) of `spec` on `b1` restricted to `segments`, each prepared alone."""
    from goldbot.data.resample import resample_bars
    from goldbot.features.mtf import TF_LABEL, context_tfs
    from goldbot.research.pipeline import prepare, rule_only
    from goldbot.research.screen import screen_verdict
    ts = pd.to_datetime(b1["ts_utc"], utc=True)
    gross, net = [], []
    for a, b in segments:
        part = b1[(ts >= a) & (ts < b)].reset_index(drop=True)
        if len(part) < 2:
            continue
        tf = spec.timeframe
        b_dec = resample_bars(part, tf, drop_late=True)   # decide only where the bar was visible at its close
        context = {TF_LABEL[x]: resample_bars(part, x) for x in context_tfs(tf)}
        p = prepare(spec, b_dec, context, extra_cost_usd=extra_cost_usd)
        gross += [p.gross] if not p.gross.empty else []
        net += [p.labels] if not p.labels.empty else []
    g = pd.concat(gross, ignore_index=True) if gross else pd.DataFrame()
    n = pd.concat(net, ignore_index=True) if net else pd.DataFrame()
    v = screen_verdict(rule_only(g, n))
    return {"n": v["n"], "mean_r": v["gross_mean_r"], "t": v["gross_t"], "screen_passed": v["passed"]}


def survival_check(spec: Any, duka_1m: pd.DataFrame, broker_1m: pd.DataFrame, *,
                   holdout: tuple[pd.Timestamp, pd.Timestamp] | None, extra_cost_usd: float = 0.0) -> SurvivalResult:
    """D23/F10: the rule-only screen of one configuration on each feed over their common period (module docstring)."""
    segs = overlap_segments(duka_1m, broker_1m, holdout)
    days = float(sum((b - a).total_seconds() for a, b in segs) / 86400)
    frm = segs[0][0] if segs else None
    to = segs[-1][1] if segs else None
    if days < MIN_OVERLAP_DAYS:           # not worth labelling: the verdict cannot be a pass
        verdict, detail = survival_verdict({}, {}, days)
        return SurvivalResult(verdict=verdict, passed=False, overlap_from=frm, overlap_to=to, overlap_days=days,
                              detail=detail)
    d = _rule_on(spec, duka_1m, segs, extra_cost_usd)
    b = _rule_on(spec, broker_1m, segs, extra_cost_usd)
    verdict, detail = survival_verdict(d, b, days)
    return SurvivalResult(verdict=verdict, passed=verdict == "survives", overlap_from=frm, overlap_to=to,
                          overlap_days=days, dukascopy=d, broker=b, detail=detail)


def survival_lines(spec_label: str, r: SurvivalResult) -> list[str]:
    """Markdown for a report."""
    head = "**SURVIVES**" if r.passed else f"**{r.verdict.upper().replace('_', ' ')}**"
    out = [f"### Cross-feed survival ({spec_label}): {head}", "", f"- rule: {r.rule}"]
    if r.overlap_from is not None:
        out.append(f"- overlap {r.overlap_from:%Y-%m-%d} .. {r.overlap_to:%Y-%m-%d} ({r.overlap_days:.0f} days outside the holdout)")
    for name, x in (("Dukascopy", r.dukascopy), ("broker", r.broker)):
        if x:
            out.append(f"- {name}: {int(x['n']):,} events, gross mean R {float(x['mean_r']):+.3f}, t {float(x['t']):.2f}")
    return out + [f"- {r.detail}", ""]
