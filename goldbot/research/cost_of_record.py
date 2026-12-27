"""Build the cost of record (config/cost_of_record.yaml, docs/research/cost-of-record-2026-10-31.md) from the
exploration ledger: per broker x session, spread, entry and exit slippage, commission, the round trip and the
stop-exit overshoot, each with n and a 90% interval. Read-only on aux.db; writes aggregates only (no trade row, no
account, no host).

    python -m goldbot.research.cost_of_record --state-dir state --data-root <store> \
        --from-day 2026-10-26 --to-day 2026-10-30 --host icm-demo=icm --host vantage-demo=vantage \
        --version cor-2026-10-31.2 --out config/cost_of_record_<version>.yaml

Definitions (every one in USD per oz, adverse positive):
* population: filled exploration market orders sent in the window; order ids void for `cost_cells`
  (`evidence_exclusions`) are dropped from the entries, the closes, the stop exits and the exit legs alike;
* spread = ask - bid at send; entry slip = side x (fill - requested); exit slip = side x (requested - filled) on exit
  legs other than target fills and the stop exits charged as overshoot (the store's `exit_fills` legs of exploration
  agents; a stop exit at the INITIAL stop is charged once, as overshoot, so its leg is dropped and counted; a moved-stop
  exit keeps its leg; `read_frames(stop_legs=True)`, its default, keeps the old definition for like-for-like reads
  against cor-2026-10-31.2, and the builder passes False); a broker with no exit leg in a session reads its own scheduled probes (`cost_probes`, purpose
  cost_measurement): side x (exit touch - exit price) (ADR 0043: never another broker);
* non-positive spread (quant F4, 2026-12-02): an entry recorded with spread <= 0 (bid = ask at send) or a probe whose
  exit ask <= exit bid is a quote error, not a free cost: quarantined from the frames and counted in `source`;
* commission = |booked commission| / (lots x contract x account-per-USD rate), on the window's closes (XAUUSD: 100 oz);
* round trip = spread + max(0, entry slip) + max(0, exit slip) + commission, pooled first and floored after;
* overshoot = side x ((requested - side x stop_usd) - exit price) on stop exits at the INITIAL stop: exits of an arm
  that trails its stop (`TRAILING_ARM_PREFIXES`) and exits more than `MOVED_STOP_USD` better than the initial stop
  (a moved stop: break-even or trailed) are counted apart, never in the mean. A cell whose stop exits fill at the stop
  price (|overshoot| < `EXACT_STOP_USD` on `EXACT_STOP_SHARE` or more of the broker's pooled stop exits, at least
  `MIN_STOPS_FOR_TRUST`) is a demo artefact: `trusted` false on every cell of that broker;
* intervals: 5th-95th percentile of a bootstrap that resamples whole minutes (fills on the same bar are correlated):
  entries cluster on their send minute, closes, stop exits and exit legs on their exit minute; spread and entry slip
  share their resample. `cluster="day"` resamples whole opportunity days instead (a sensitivity, not the charge);
* sparse (quant F2, 2026-12-02): a cell with fewer than FTB_MIN_FILLS fills or FTB_MIN_DAYS opportunity days of entries
  is `sparse`: `arms.ArmCosts` refuses to price a trade in it (the session is excluded, never priced on noise).
* per instrument (multi-instrument plan 2026-11-02: "costs per (account, symbol)", never pooled with XAUUSD): a fill's
  instrument is its ledger row's `symbol` (a row before it is XAUUSD) and an exit leg's the store's `symbol` column when
  it has one; XAUUSD cells keep their broker key (`brk`), another instrument's are `brk:<instrument>`, in units of its
  own price (USD per oz reads "profit currency per unit" there) and its own contract.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.data.timeutil import ROLLOVER_UTC_H, epoch_ns
from goldbot.instruments import GOLD, contract_size, registry

SESSIONS = tuple(DEFAULT_SESSIONS.sessions_local)
ALL = "all"
STOP_EXITS = frozenset({"stop", "engine_stop_close"})
TRAILING_ARM_PREFIXES = ("BXR",)      # H-80 runners: break-even at +1 R, then trailed (engine.exploration.trail)
MOVED_STOP_USD = 0.50                 # an exit this far better than the initial stop was at a moved stop
EXACT_STOP_USD = 0.005
EXACT_STOP_SHARE = 0.95
MIN_STOPS_FOR_TRUST = 20
RESAMPLES = 4000
SEED = 20261031
MINUTE_NS = 60_000_000_000
DAY_SHIFT_MIN = (24 - ROLLOVER_UTC_H) * 60     # minute + this, // 1440 = the opportunity day (22:00 UTC)
CLUSTERS = ("minute", "day")
COLUMNS = {"entries": ["broker", "symbol", "session", "minute", "spread", "slip"],
           "closes": ["broker", "symbol", "session", "minute", "comm", "stop", "over", "moved"],
           "legs": ["broker", "symbol", "session", "minute", "xslip"],
           "probes": ["broker", "symbol", "session", "minute", "xslip"]}


def cell_key(broker: str, symbol: str) -> str:
    """The table's key of one broker's cells of one instrument: the broker for XAUUSD (unchanged), else broker:key."""
    return broker if symbol == GOLD else f"{broker}:{symbol}"


def _contract(symbol: str) -> float:
    """The instrument's units per lot; NaN for one the registry no longer lists (its commission is then unread, never
    spread over another instrument's contract, and the build goes on)."""
    try:
        return contract_size(symbol)
    except KeyError:
        return float("nan")


def _leg_symbols(df: pd.DataFrame, broker: str) -> list[str]:
    """Each exit leg's instrument key: the store's `symbol` column resolved on the broker, XAUUSD without one; a name
    the registry does not know stays as it is (its own cell, never another instrument's)."""
    if "symbol" not in df.columns:
        return [GOLD] * len(df)
    reg = registry()
    return [(spec.key if (spec := reg.resolve(str(x), broker) or reg.resolve(str(x))) is not None else str(x))
            for x in df["symbol"]]


@dataclass(frozen=True)
class Frames:
    entries: pd.DataFrame
    closes: pd.DataFrame
    legs: pd.DataFrame
    probes: pd.DataFrame
    n_void: int
    n_market_state: int = 0      # ADR 0097 (quant F1): unlimited-epoch market-state fills left out, counted
    n_stop_legs: int = 0         # quant F1 2026-12-02: exit legs of initial-stop exits (charged as overshoot) dropped
    n_bad_spread: int = 0        # quant F4 2026-12-02: entries / probes with a non-positive spread quarantined
    stale_quote_s: float | None = None   # quant option (b), 2026-12-02: the stale decision-quote threshold (s)
    n_stale_quote: int = 0       # exit legs whose close attempt came more than stale_quote_s after their quote: dropped
    n_no_decision: int = 0       # exit legs with no successful close-attempt row to join: kept, counted
    n_negative_age: int = 0      # joined legs whose quote age is below -NEGATIVE_AGE_S (join or clock error): kept
    n_aged: int = 0              # exit legs joined to a close attempt (the quote-age gate's denominator)
    quote_ages: pd.DataFrame | None = None   # broker, quote_age_s of every joined leg kept (the gate's distribution)


def _labels(ts: Sequence[pd.Timestamp]) -> list[str]:
    if not ts:
        return []
    idx = pd.DatetimeIndex(pd.to_datetime(list(ts), utc=True))
    return [str(x) if o else "" for x, o in zip(DEFAULT_SESSIONS.session_label(idx), DEFAULT_SESSIONS.is_open(idx),
                                                 strict=True)]


def _minute(ts: Sequence[pd.Timestamp]) -> list[int]:
    if not ts:
        return []
    return [int(x) // MINUTE_NS for x in epoch_ns(pd.DatetimeIndex(pd.to_datetime(list(ts), utc=True)))]


def _frame(rows: dict[str, list[Any]], kind: str) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=COLUMNS[kind])


def read_frames(conn: sqlite3.Connection, exit_legs: Mapping[str, pd.DataFrame], hosts: Mapping[str, str],
                lo: pd.Timestamp, hi: pd.Timestamp, *, stop_legs: bool = True,
                stale_quote_s: float | None = None,
                close_attempts: Mapping[str, pd.DataFrame] | None = None) -> Frames:
    """The window [lo, hi) of `hosts` (account -> broker): entries by send time, closes and exit legs by exit time.

    `stop_legs` (quant F1, 2026-12-02): True (the default) keeps the exit legs of initial-stop exits in the exit slip,
    the definition `cor-2026-10-31.2` was built on, so a like-for-like read against it (and every existing caller) is
    unchanged. False drops them (their slip is charged once, as overshoot; counted in `Frames.n_stop_legs`); the
    builder of a new table (`main`) passes False explicitly; a reader checking against cor-2026-10-31.2 passes True
    explicitly (ops/cost_refresh.py, quant C3 on dd029008). Moved-stop exits keep their legs either way.

    `stale_quote_s` with `close_attempts` (quant option (b), 2026-12-02; the QuoteFeed backlog defect fixed in aa9a046f
    on 2026-11-19): a leg's requested price and its `ts_utc` are the engine's held quote and its tick stamp; the close
    attempt that produced it is journalled on the wall clock (store `decisions`, account -> rows; a row with a
    `position`, `ok` true and a retcode). Each leg (after the F1 and target filters) is joined to the successful close
    attempt of its position (or client order id) nearest its stamp, and quote_age_s = attempt_utc - leg ts_utc. A leg
    with quote_age_s > stale_quote_s was priced on a stale quote and is dropped, whatever its sign, broker or kind
    (`Frames.n_stale_quote`); a leg with no attempt row is kept and counted (`n_no_decision`); an age below
    -NEGATIVE_AGE_S is a join or clock error, kept and counted (`n_negative_age`; `quote_age_gate` fails a build where
    they pass NEGATIVE_AGE_MAX_SHARE). None (the default) applies no such rule; the builder passes
    `risk.stale_tick_seconds` and the accounts' decision rows."""
    from goldbot.engine import cost_probe
    from goldbot.engine.exploration import LEDGER
    from goldbot.research.evidence_exclusions import excluded, unlimited_market_state
    void = excluded(conn, "cost_cells")
    a, b = int(lo.value), int(hi.value)
    marks = ",".join("?" * len(hosts))
    sent = [t for t in LEDGER.select(conn, f"account_id IN ({marks}) AND ts_ns >= ? AND ts_ns < ?", (*hosts, a, b))
            if t.fill_price is not None and t.requested_price is not None]
    n_void = sum(t.client_order_id in void for t in sent)
    closed_all = [t for t in LEDGER.select(conn, f"account_id IN ({marks}) AND closed = 1 AND exit_ns >= ? AND "
                                                 "exit_ns < ?", (*hosts, a, b)) if t.fill_price is not None]
    # ADR 0097 (quant F1): an unlimited-epoch market-state fill enters no frame (entries, closes, exit legs), counted
    shock = {t.client_order_id for t in (*sent, *closed_all) if unlimited_market_state(t)}
    n_market = sum(t.client_order_id in shock for t in sent)
    sent = [t for t in sent if t.client_order_id not in void and t.client_order_id not in shock]
    void = void | shock
    # quant F4: bid = ask at send is a quote error, never a free spread
    ok = [t for t in sent if t.spread_usd is None or float(t.spread_usd) > 0]
    n_bad = len(sent) - len(ok)
    sent = ok
    closed = [t for t in closed_all if t.client_order_id not in void]
    entries = _frame({"broker": [hosts[t.account_id] for t in sent], "symbol": [t.symbol for t in sent],
                      "session": _labels([t.sent_utc for t in sent]),
                      "minute": _minute([t.sent_utc for t in sent]),
                      "spread": [np.nan if t.spread_usd is None else float(t.spread_usd) for t in sent],
                      "slip": [t.side * (float(t.fill_price or 0.0) - float(t.requested_price or 0.0)) for t in sent]},
                     "entries")
    comm, over, moved = [], [], []
    for t in closed:
        contract = _contract(t.symbol)
        per_oz = t.lots * contract * float(t.fx_acct_per_usd) if t.fx_acct_per_usd and t.lots > 0 else np.nan
        comm.append(abs(float(t.commission)) / per_oz if t.commission is not None else np.nan)
        o, m = np.nan, False
        if t.exit_reason in STOP_EXITS and t.requested_price is not None and t.exit_price is not None and t.stop_usd:
            o = t.side * ((float(t.requested_price) - t.side * float(t.stop_usd)) - float(t.exit_price))
            m = t.arm_id.startswith(TRAILING_ARM_PREFIXES) or o < -MOVED_STOP_USD
        over.append(np.nan if m else o)
        moved.append(m)
    ex_ts = [t.exit_utc or t.sent_utc for t in closed]
    closes = _frame({"broker": [hosts[t.account_id] for t in closed], "symbol": [t.symbol for t in closed],
                     "session": _labels(ex_ts), "minute": _minute(ex_ts),
                     "comm": comm, "stop": [t.exit_reason in STOP_EXITS for t in closed], "over": over, "moved": moved},
                    "closes")
    # quant F1: an exit at the initial stop is charged once, as overshoot; its leg would charge the same slip again
    over_ids = {t.client_order_id for t, m in zip(closed, moved, strict=True)
                if not stop_legs and t.exit_reason in STOP_EXITS and not m}
    n_stop_legs = 0
    n_stale = n_nodec = n_neg = n_aged = 0
    ages: dict[str, list[Any]] = {"broker": [], "quote_age_s": []}
    leg_rows: dict[str, list[Any]] = {k: [] for k in COLUMNS["legs"]}
    for host, df in exit_legs.items():
        if host not in hosts or df is None or df.empty:
            continue
        df = df[df["agent_id"].astype(str).str.startswith("explore:")].dropna(subset=["requested", "filled"])
        if "kind" in df.columns:
            df = df[df["kind"].astype(str) != "target"]    # a target is a limit fill: it never offsets a stop's cost
        ts = pd.to_datetime(df["ts_utc"], utc=True)
        df = df[((ts >= lo) & (ts < hi)).to_numpy()]
        if "client_order_id" in df.columns:
            cid = df["client_order_id"].astype(str)
            n_stop_legs += int((cid.isin(over_ids) & ~cid.isin(void)).sum())
            df = df[~cid.isin(void | over_ids)]
        elif not stop_legs and "kind" in df.columns:          # no order id to match: every stop leg is taken as charged as overshoot
            stop_leg = df["kind"].astype(str).isin(STOP_EXITS)
            n_stop_legs += int(stop_leg.sum())
            df = df[~stop_leg]
        if stale_quote_s is not None:
            age = _quote_ages(df, (close_attempts or {}).get(host))
            stale = (age > stale_quote_s).to_numpy()
            n_stale += int(stale.sum())
            n_nodec += int(age.isna().sum())
            n_aged += int(age.notna().sum())
            n_neg += int((age < -NEGATIVE_AGE_S).sum())
            kept = age[~stale].dropna()
            ages["broker"] += [hosts[host]] * len(kept)
            ages["quote_age_s"] += [float(x) for x in kept]
            df = df[~stale]
        stamps = list(pd.to_datetime(df["ts_utc"], utc=True))
        leg_rows["broker"] += [hosts[host]] * len(df)
        leg_rows["symbol"] += _leg_symbols(df, hosts[host])
        leg_rows["session"] += _labels(stamps)
        leg_rows["minute"] += _minute(stamps)
        leg_rows["xslip"] += list(df["side"].to_numpy(dtype=float) * (df["requested"].to_numpy(dtype=float)
                                                                       - df["filled"].to_numpy(dtype=float)))
    probes = [p for p in cost_probe.LEDGER.select(conn, f"account_id IN ({marks}) AND ts_ns >= ? AND ts_ns < ?",
                                                  (*hosts, a, b))
              if p.purpose == "cost_measurement" and p.client_order_id not in void and p.exit_price is not None
              and p.exit_bid is not None and p.exit_ask is not None and not unlimited_market_state(p)]
    n_bad += sum(float(p.exit_ask or 0.0) <= float(p.exit_bid or 0.0) for p in probes)     # quant F4
    probes = [p for p in probes if float(p.exit_ask or 0.0) > float(p.exit_bid or 0.0)]
    pr = _frame({"broker": [hosts[p.account_id] for p in probes], "symbol": [GOLD] * len(probes),   # gold probes only
                 "session": _labels([p.sent_utc for p in probes]),
                 "minute": _minute([p.sent_utc for p in probes]),
                 "xslip": [p.side * ((float(p.exit_bid or 0.0) if p.side > 0 else float(p.exit_ask or 0.0)) - float(p.exit_price or 0.0))
                           for p in probes]}, "probes")
    return Frames(entries=entries, closes=closes, legs=_frame(leg_rows, "legs"), probes=pr, n_void=n_void,
                  n_market_state=n_market, n_stop_legs=n_stop_legs, n_bad_spread=n_bad, stale_quote_s=stale_quote_s,
                  n_stale_quote=n_stale, n_no_decision=n_nodec, n_negative_age=n_neg, n_aged=n_aged,
                  quote_ages=pd.DataFrame(ages) if stale_quote_s is not None else None)


NEGATIVE_AGE_S = 2.0              # an attempt this far BEFORE its leg's quote stamp is a join or clock error
NEGATIVE_AGE_MAX_SHARE = 0.05     # more joined legs than this below -NEGATIVE_AGE_S fails the build (quote_age_gate)


def _close_attempts(rows: pd.DataFrame | None) -> pd.DataFrame:
    """The successful close attempts in an account's decision rows: ts_utc, position, client_order_id."""
    out = pd.DataFrame(columns=["ts_utc", "position", "client_order_id"])
    if rows is None or rows.empty or "detail" not in rows.columns:
        return out
    rows = rows[rows["detail"].astype(str).str.contains('"position"', regex=False)]    # cheap pre-filter
    got = []
    for ts, action, detail in zip(rows["ts_utc"], rows.get("action", pd.Series([""] * len(rows))), rows["detail"],
                                  strict=True):
        try:
            d = json.loads(detail) if isinstance(detail, str) else {}
        except ValueError:
            continue
        if str(action) == "order" or d.get("ok") is not True or d.get("retcode") is None:
            continue           # an entry, a refusal or a row that is not a close attempt
        pos, cid = d.get("position"), d.get("client_order_id")
        if (pos is None or pos != pos) and not cid:
            continue
        got.append({"ts_utc": pd.Timestamp(ts), "position": None if pos is None or pos != pos else int(float(pos)),
                    "client_order_id": None if not cid else str(cid)})
    return pd.DataFrame(got, columns=out.columns) if got else out


def _quote_ages(legs: pd.DataFrame, rows: pd.DataFrame | None) -> pd.Series:
    """Per leg: the successful close attempt of its position (else client order id) nearest its stamp among those at
    or after stamp - NEGATIVE_AGE_S (an earlier scale-out of the same position never stands in for the close that
    produced the leg; quant hardening on 92027a61), less the stamp, in seconds; NaN without one. A leg whose only
    attempts are earlier than that reads the nearest of them, a negative age the quote-age gate counts as a join or
    clock error (never a silent "no decision row")."""
    att = _close_attempts(rows)
    out = pd.Series(np.nan, index=legs.index, dtype=float)
    if att.empty or legs.empty:
        return out
    at_ns = epoch_ns(pd.DatetimeIndex(pd.to_datetime(att["ts_utc"], utc=True)))
    by_pos: dict[int, list[int]] = {}
    by_cid: dict[str, list[int]] = {}
    for i, (p, c) in enumerate(zip(att["position"], att["client_order_id"], strict=True)):
        if p is not None and p == p:
            by_pos.setdefault(int(p), []).append(i)
        if c:
            by_cid.setdefault(str(c), []).append(i)
    leg_ns = epoch_ns(pd.DatetimeIndex(pd.to_datetime(legs["ts_utc"], utc=True)))
    pos = legs["position_id"] if "position_id" in legs.columns else pd.Series([None] * len(legs), index=legs.index)
    cid = legs["client_order_id"] if "client_order_id" in legs.columns else pd.Series([None] * len(legs),
                                                                                      index=legs.index)
    floor_ns = int(NEGATIVE_AGE_S * 1e9)
    for k, (ix, p, c) in enumerate(zip(legs.index, pos, cid, strict=True)):
        lo_ns = int(leg_ns[k]) - floor_ns
        every = by_pos.get(int(float(p)), []) if p is not None and p == p else []
        if not every and c is not None and c == c:
            every = by_cid.get(str(c), [])
        # only an attempt before stamp - NEGATIVE_AGE_S: kept as the (negative) join or clock error the gate counts
        cand = [i for i in every if int(at_ns[i]) >= lo_ns] or every
        if cand:
            j = min(cand, key=lambda i: abs(int(at_ns[i]) - int(leg_ns[k])))
            out[ix] = (int(at_ns[j]) - int(leg_ns[k])) / 1e9
    return out


def quote_age_gate(fr: Frames) -> list[str]:
    """The quote-age sanity gate (quant option (b)): p50 / p95 / max quote_age_s per broker over the joined legs kept,
    and a SystemExit when more than NEGATIVE_AGE_MAX_SHARE of the joined legs sit below -NEGATIVE_AGE_S (a join or
    clock error, never a cost)."""
    lines: list[str] = []
    qa = fr.quote_ages
    if qa is not None and not qa.empty:
        for broker, g in qa.groupby("broker"):
            v = g["quote_age_s"].to_numpy(dtype=float)
            lines.append(f"quote_age_s {broker}: n {len(v)} p50 {np.percentile(v, 50):.2f} p95 "
                         f"{np.percentile(v, 95):.2f} max {v.max():.2f}")
    _refuse_negative_ages(fr.n_negative_age, fr.n_aged)
    return lines


def _refuse_negative_ages(n_negative: int, n_aged: int) -> None:
    if n_aged and n_negative / n_aged > NEGATIVE_AGE_MAX_SHARE:
        raise SystemExit(f"negative quote age on {n_negative} of {n_aged} joined exit legs (> "
                         f"{NEGATIVE_AGE_MAX_SHARE:.0%} below -{NEGATIVE_AGE_S:g} s): a join or clock error; not built")


def clustered_means(values: np.ndarray, clusters: np.ndarray, rng: np.random.Generator, resamples: int = RESAMPLES,
                    idx: np.ndarray | None = None) -> np.ndarray:
    """`resamples` bootstrap means of `values`, resampling whole clusters (sum over drawn clusters / their count).
    `idx` (resamples x n_clusters, into the sorted unique clusters) shares one draw between columns of one table."""
    v = np.asarray(values, dtype=float)
    keep = ~np.isnan(v)
    v, c = v[keep], np.asarray(clusters)[keep]
    if len(v) == 0:
        return np.full(resamples, np.nan)
    keys, inv = np.unique(c, return_inverse=True)
    sums = np.bincount(inv, weights=v, minlength=len(keys))
    counts = np.bincount(inv, minlength=len(keys)).astype(float)
    draw = idx if idx is not None else rng.integers(0, len(keys), size=(resamples, len(keys)))
    n = counts[draw].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.asarray(sums[draw].sum(axis=1) / n)


def _stat(values: pd.Series, boot: np.ndarray) -> dict[str, Any]:
    v = values.dropna().to_numpy(dtype=float)
    ok = boot[~np.isnan(boot)]
    lo, hi = (float(np.percentile(ok, 5)), float(np.percentile(ok, 95))) if len(v) > 1 and len(ok) else \
        ((float(v.mean()),) * 2 if len(v) else (0.0, 0.0))
    return {"n": int(len(v)), "mean": float(v.mean()) if len(v) else 0.0,
            "p90": float(np.percentile(v, 90)) if len(v) else 0.0, "ci90": (lo, hi)}


def _cell(fr: Frames, broker: str, session: str, rng: np.random.Generator, resamples: int,
          symbol: str = GOLD) -> dict[str, Any] | None:
    def sel(df: pd.DataFrame) -> pd.DataFrame:
        m = (df["broker"] == broker) & (df["symbol"] == symbol)
        return df[m if session == ALL else m & (df["session"] == session)]
    e, c, x, p = sel(fr.entries), sel(fr.closes), sel(fr.legs), sel(fr.probes)
    if e.empty:
        return None
    keys = np.unique(e["minute"].to_numpy())
    draw = rng.integers(0, len(keys), size=(resamples, len(keys)))
    sp_b = clustered_means(e["spread"].to_numpy(), e["minute"].to_numpy(), rng, resamples, draw)
    en_b = clustered_means(e["slip"].to_numpy(), e["minute"].to_numpy(), rng, resamples, draw)
    if len(x):
        src, legs = "strategy_exit_legs", x
    elif len(p):
        src, legs = "scheduled_probes", p
    else:
        src, legs = "none", x
    ex_b = clustered_means(legs["xslip"].to_numpy(), legs["minute"].to_numpy(), rng, resamples) if len(legs) \
        else np.zeros(resamples)
    cm_b = clustered_means(c["comm"].to_numpy(), c["minute"].to_numpy(), rng, resamples) if len(c) \
        else np.zeros(resamples)
    stops = c[c["stop"].astype(bool) & ~c["moved"].astype(bool)]
    ov_b = clustered_means(stops["over"].to_numpy(), stops["minute"].to_numpy(), rng, resamples) if len(stops) \
        else np.zeros(resamples)
    sp, en, ex = _stat(e["spread"], sp_b), _stat(e["slip"], en_b), _stat(legs["xslip"], ex_b)
    cm, ov = _stat(c["comm"], cm_b), _stat(stops["over"], ov_b)
    rt_b = sp_b + np.maximum(en_b, 0.0) + np.maximum(ex_b, 0.0) + cm_b
    rt_b = rt_b[~np.isnan(rt_b)]
    rt = sp["mean"] + max(en["mean"], 0.0) + max(ex["mean"], 0.0) + cm["mean"]
    o = stops["over"].dropna().to_numpy(dtype=float)
    n_days = int(len(np.unique((e["minute"].to_numpy(dtype=np.int64) + DAY_SHIFT_MIN) // 1440)))
    exact = len(o) >= MIN_STOPS_FOR_TRUST and float(np.mean(np.abs(o) < EXACT_STOP_USD)) >= EXACT_STOP_SHARE
    return {"n_fills": sp["n"], "n_minutes": int(len(keys)), "spread_usd": sp["mean"], "spread_p90_usd": sp["p90"],
            "spread_ci90": sp["ci90"], "entry_slip_usd": en["mean"], "entry_slip_ci90": en["ci90"],
            "n_exit_legs": ex["n"], "exit_slip_usd": ex["mean"], "exit_slip_ci90": ex["ci90"], "exit_slip_source": src,
            "commission_usd": cm["mean"], "round_trip_usd": rt,
            "round_trip_ci90": (min(float(np.percentile(rt_b, 5)), rt), max(float(np.percentile(rt_b, 95)), rt))
            if len(rt_b) else (rt, rt),
            "n_stop_exits": ov["n"], "n_moved_stop_exits": int(c["moved"].astype(bool).sum()),
            "overshoot_usd": ov["mean"], "overshoot_ci90": ov["ci90"], "overshoot_trusted": not exact,
            "sparse": sp["n"] < FTB_MIN_FILLS or n_days < FTB_MIN_DAYS}


def cell_days(fr: Frames) -> dict[str, dict[str, dict[str, int]]]:
    """Cell key -> session (and `all`) -> the opportunity days (22:00 UTC) its fills cover: `n_days` of the entries (what
    `sparse` counts) and `n_stop_days` of the initial-stop exits its overshoot averages. Not part of a table: the
    refresh check's FTB_MIN_DAYS floor (ADR 0084 amendment 2026-12-02; COST-TRIGGER-SELF-CLEARS)."""
    fr = _gold_by_default(fr)
    c = fr.closes
    stops = c[c["stop"].astype(bool) & ~c["moved"].astype(bool) & c["over"].notna()]
    out: dict[str, dict[str, dict[str, int]]] = {}
    for name, df in (("n_days", fr.entries), ("n_stop_days", stops)):
        if df.empty:
            continue
        day = (df["minute"].astype("int64") + DAY_SHIFT_MIN) // 1440
        for (broker, symbol), g in df.assign(day=day).groupby(["broker", "symbol"]):
            row = out.setdefault(cell_key(str(broker), str(symbol)), {})
            for session in (*SESSIONS, ALL):
                x = g if session == ALL else g[g["session"] == session]
                row.setdefault(session, {"n_days": 0, "n_stop_days": 0})[name] = int(x["day"].nunique())
    return out


def _gold_by_default(fr: Frames) -> Frames:
    """Frames built without a `symbol` column (before the multi-instrument plan) are XAUUSD's."""
    def tag(df: pd.DataFrame) -> pd.DataFrame:
        return df if "symbol" in df.columns else df.assign(symbol=GOLD)
    return replace(fr, entries=tag(fr.entries), closes=tag(fr.closes), legs=tag(fr.legs), probes=tag(fr.probes))


def _by_day(fr: Frames) -> Frames:
    """The frames with every cluster key (`minute`) replaced by its opportunity day: the day-clustered sensitivity."""
    def day(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        day = (df["minute"].astype("int64") + DAY_SHIFT_MIN) // 1440
        return df.assign(minute=day * 1440 - DAY_SHIFT_MIN)       # the day's first minute: still its own day
    return replace(fr, entries=day(fr.entries), closes=day(fr.closes), legs=day(fr.legs), probes=day(fr.probes))


def build_table(fr: Frames, *, version: str, window_utc: tuple[str, str], seed: int = SEED,
                resamples: int = RESAMPLES, cluster: str = "minute") -> dict[str, Any]:
    """The table from `fr`. `cluster` "minute" (the charge) or "day" (quant F5: the bootstrap resamples whole
    opportunity days; a sensitivity, not the charge; `n_minutes` then counts days)."""
    if cluster not in CLUSTERS:
        raise ValueError(f"cluster {cluster!r}: one of {CLUSTERS}")
    rng = np.random.default_rng(seed)
    fr = _gold_by_default(fr)
    if cluster == "day":
        fr = _by_day(fr)
    cells: dict[str, dict[str, Any]] = {}
    pairs = sorted(set(zip(fr.entries["broker"], fr.entries["symbol"], strict=True)),
                   key=lambda bs: (bs[1] != GOLD, bs[0], bs[1]))    # every gold cell first: its draws as before
    for broker, symbol in pairs:
        row = {s: c for s in (*SESSIONS, ALL) if (c := _cell(fr, broker, s, rng, resamples, symbol)) is not None}
        if ALL in row:
            # stops filled at the stop price are the broker's demo server, not a session: the pooled cell decides
            for c in row.values():
                c["overshoot_trusted"] = row[ALL]["overshoot_trusted"]
            cells[cell_key(broker, symbol)] = row
    return {"version": version, "window_utc": list(window_utc),
            "source": f"exploration fills (aux.db exploration_trades), market orders, evidence exclusions removed "
                      f"({fr.n_void} fills); stop-exit legs charged as overshoot dropped ({fr.n_stop_legs}); "
                      f"non-positive spread quarantined ({fr.n_bad_spread})"
                      + ("" if fr.stale_quote_s is None else
                         f"; stale decision quote quarantined ({fr.n_stale_quote}); threshold {fr.stale_quote_s:g} s "
                         f"from the leg's quote stamp to its close attempt; legs without a decision row kept "
                         f"({fr.n_no_decision}); negative quote age ({fr.n_negative_age})"),
            "interval": ("bootstrap clustered by minute (entries: send minute; closes and exit legs: exit minute), "
                         if cluster == "minute" else "bootstrap clustered by opportunity day (22:00 UTC), ")
                        + f"{resamples} resamples, seed {seed}; sparse: < {FTB_MIN_FILLS} fills or < {FTB_MIN_DAYS} "
                          f"opportunity days, unpriceable",
            "cells": cells}


HEADER = """# The cost of record (docs/research/cost-of-record-2026-10-31.md): what one 0.01-lot market round trip costs per oz on
# each broker's demo, by session, from its own fills. Every research screen reads it through
# goldbot.research.arms.load_costs (arm_costs.yaml `cost_of_record`); a pre-registration pins `version`.
# GENERATED by `python -m goldbot.research.cost_of_record` (definitions in its docstring); do not edit by hand.
# USD per oz (= per 0.01 lot), adverse positive. Aggregates only: no trade row, account or host.
"""


def _num(x: float) -> str:
    """A table number: 4 significant figures, never fewer than 3 decimals (diagnostics 2026-12-02: 3 decimals rounded
    an FX spread such as EURUSD's 0.00012 to 0, a free cost), positional (a YAML 1.1 reader takes "1e-05" for a
    string); integers exact, nan / inf as before."""
    v = float(x)
    if not np.isfinite(v):
        return f"{v:g}"
    if v.is_integer():
        return str(int(v))
    digits = max(3, 3 - int(np.floor(np.log10(abs(v)))))
    return np.format_float_positional(round(v, digits) + 0.0, trim="-")


def render_yaml(table: dict[str, Any]) -> str:
    out = [HEADER.rstrip("\n"), f"version: {table['version']}",
           f"window_utc: [\"{table['window_utc'][0]}\", \"{table['window_utc'][1]}\"]",
           f"source: {json.dumps(table['source'])}", f"interval: {json.dumps(table['interval'])}", "cells:"]
    for broker, row in table["cells"].items():
        out.append(f"  {broker}:")
        for session, c in row.items():
            parts = []
            for k, v in c.items():
                if isinstance(v, bool):
                    parts.append(f"{k}: {'true' if v else 'false'}")
                elif isinstance(v, tuple):
                    parts.append(f"{k}: [{_num(v[0])}, {_num(v[1])}]")
                elif isinstance(v, int):
                    parts.append(f"{k}: {v}")
                elif isinstance(v, float):
                    parts.append(f"{k}: {_num(v)}")
                else:
                    parts.append(f"{k}: {v}")
            out.append(f"    {session}: {{{', '.join(parts)}}}")
    return "\n".join(out) + "\n"


def _day_bounds(first: str, last: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    from goldbot.ops.report_days import day_bounds
    return day_bounds(first)[0], day_bounds(last)[1]


# ---------------------------------------------------------------- v3: the fill-to-research-bar cost (ADR 0064 amended)
# What a screen must charge is what the broker took BEYOND the research replay: research P&L is measured on Dukascopy 1m
# mid bars, so the cost of a fill is the replay's gross less the broker's booked net, not spread + floored slippage on
# the broker's own quote (v2). why-strategies-fail-2026-11-15 section 1: v2 charges ICM $0.30-0.32/oz where the replay
# measures $0.116 [0.093, 0.140] on 993 random-control fills.
#
#     python -m goldbot.research.cost_of_record fill-to-bar --state-dir state --bars <xauusd_1m_dukascopy_2026.parquet> \
#         --from-day 2026-10-26 --to-day 2026-11-06 --host <account>=icm ... --host <account>=vantage \
#         --version cor-2026-11-15.3 --out config/cost_of_record_<version>.yaml
#
# Definitions (USD per oz, adverse positive):
# * population: closed gold exploration fills sent in the window (pyramid adds and `cost_cells` exclusions dropped)
#   whose send minute has a bar within FTB_MATCH_S and whose exit is before the bars end, plus closed scheduled cost
#   probes (`cost_measurement`: a market round trip, priced as a time exit);
# * replay (the research mechanics): entry at the send minute's mid open; stop and target on mid high/low, stop first; a
#   minute opening through the stop fills at its open; a time exit at the mid close of the minute before the cut (the
#   arm's signal + hold, or the broker's exit minute when the broker closed by hold/time/weekend). A probe exits at the
#   nearest minute boundary of its own exit;
# * cost = replay gross - broker net + swap (the screen charges swap per rollover itself, never twice);
#   cost_with_swap = replay gross - broker net (the parity table's definition, kept for the acceptance check);
# * EVERY replayed fill is priced in the cell of its RESEARCH barrier (stop / target / time), whatever the broker's
#   exit: pricing only agreeing fills selects on the outcome (quant review of 89e69db3). `n_unmatched` counts the
#   fills whose broker exit disagreed, for information;
# * target exits: favourable slippage against the order's own level is not bankable for real money and is floored per
#   fill at 0: cost += max(0, side x (exit - anchor) - target_usd), anchor = the quote the bracket was priced from
#   (requested price; the fill when none). The demo evidence for that anchor: Vantage target exits sit at exactly
#   requested + target, ICM's 5-95% band against it is 4x narrower than against the fill. A real-money target exit then
#   costs commission + entry slippage against that quote + any adverse fill at the level;
# * stale decision quote (option (b), from `.7` on: ADR 0084 amendment 2026-12-02 (b)): a fill whose close was priced on
#   a quote more than `risk.stale_tick_seconds` old at its close attempt is quarantined, `drop_stale_closes`, the join
#   of `read_frames`. Applied when the build is given --data-root (exit legs and decision rows); without it the table is
#   built as `.5` and `.6` were, which is also how `.7` is reported "without that rule". A probe has no strategy leg;
# * interval: mean +/- t(G-1, 0.975) x the wider of the CR1 and CR2 day-clustered (opportunity day, 22:00 UTC)
#   standard errors; the charge is max(commission, the upper bound over every fill in the research barrier, the upper
#   bound over the fills whose broker exit agreed): a favourable disagreement is never credited, an adverse one is
#   always charged; a cell with fewer than FTB_MIN_FILLS
#   fills or FTB_MIN_DAYS days is `sparse` and charges at least its broker's pooled cell of that exit;
# * stops_trusted: false when FTB_EXACT_SHARE or more of a broker's stop exits fill within EXACT_STOP_USD of the stop
#   level (a demo artefact: Vantage); the screen then adds the 0.70 stress (arms.OVERSHOOT_STRESS_USD) to stop exits;
# * geometry: the window's median ATR14 at 1m / 5m / 15m, so a pre-registration sees what a 1-ATR stop pays in R.
FTB_EXITS = ("stop", "target", "time")
FTB_MIN_FILLS = 30
FTB_MIN_DAYS = 5
FTB_EXACT_SHARE = 0.95
FTB_SHORT_TFS = ("1m", "5m", "15m")
FTB_MATCH_S = 120
FTB_TAIL_MIN = 5
OZ_PER_LOT = 100.0
FTB_COLUMNS = ["cid", "broker", "sent", "exit", "broker_exit", "matched", "probe", "control", "cost_usd", "raw_cost_usd",
               "cost_with_swap_usd", "commission_usd", "stop_exact"]


@dataclass(frozen=True)
class MidBars:
    ts: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray


def mid_bars(b1: pd.DataFrame) -> MidBars:
    """Dukascopy 1m bid/ask bars as mid OHLC (the research price)."""
    def mid(k: str) -> np.ndarray:
        return np.asarray(((b1[f"bid_{k}"] + b1[f"ask_{k}"]) / 2).to_numpy(dtype=float))
    return MidBars(ts=pd.DatetimeIndex(pd.to_datetime(b1["ts_utc"], utc=True)), open=mid("open"), high=mid("high"),
                   low=mid("low"), close=mid("close"))


def replay(b: MidBars, k0: int, side: int, stop: float, target: float | None,
           t_end: pd.Timestamp) -> tuple[float, float, str]:
    """(entry, exit, barrier) of one fill under the research mechanics from minute `k0`; barrier "open" when the bars
    end first."""
    e = float(b.open[k0])
    sl = e - side * stop
    tp = e + side * target if target and np.isfinite(target) else None
    k1 = int(b.ts.searchsorted(t_end, side="left"))
    for k in range(k0, max(k1, k0 + 1)):
        if k >= len(b.open):
            return e, float("nan"), "open"
        lo, hi = b.low[k], b.high[k]
        if (lo <= sl) if side > 0 else (hi >= sl):
            o = float(b.open[k])
            return e, (o if side * (o - sl) < 0 else sl), "stop"
        if tp is not None and ((hi >= tp) if side > 0 else (lo <= tp)):
            return e, tp, "target"
    k = max(k0, min(k1, len(b.open)) - 1)     # a cut inside a bar gap: never a bar before the entry
    return e, float(b.close[k]), "time"


def _broker_exit(reason: str | None) -> str:
    return reason if reason in ("stop", "target") else "time"


def _days(ts: Sequence[pd.Timestamp]) -> list[str]:
    from goldbot.data.timeutil import opportunity_day
    if not ts:
        return []
    return [f"{d:%Y-%m-%d}" for d in opportunity_day(pd.DatetimeIndex(pd.to_datetime(list(ts), utc=True)))]


def read_fill_to_bar(conn: sqlite3.Connection, hosts: Mapping[str, str], lo: pd.Timestamp,
                     hi: pd.Timestamp) -> tuple[list[Any], list[Any]]:
    """The closed gold exploration fills and closed scheduled probes of `hosts` sent in [lo, hi): void (`cost_cells`)
    orders, pyramid adds and rows without the prices or P&L a replay needs are dropped."""
    from goldbot.engine import cost_probe
    from goldbot.engine.exploration import LEDGER
    from goldbot.research.evidence_exclusions import excluded, unlimited_market_state
    void = excluded(conn, "cost_cells")
    marks = ",".join("?" * len(hosts))
    args = (*hosts, int(lo.value), int(hi.value))
    fills = [t for t in LEDGER.select(conn, f"account_id IN ({marks}) AND closed = 1 AND ts_ns >= ? AND ts_ns < ?", args)
             if t.client_order_id not in void and not unlimited_market_state(t) and t.symbol == GOLD and not t.group_id and t.pnl is not None
             and t.fill_price is not None and t.exit_price is not None and t.exit_utc is not None and t.stop_usd
             and t.fx_acct_per_usd and t.lots > 0]
    probes = [p for p in cost_probe.LEDGER.select(conn, f"account_id IN ({marks}) AND ts_ns >= ? AND ts_ns < ?", args)
              if p.purpose == "cost_measurement" and p.client_order_id not in void and p.pnl is not None
              and not unlimited_market_state(p)
              and p.fill_price is not None and p.exit_price is not None and p.exit_utc is not None
              and p.fx_acct_per_usd and p.lots > 0 and (getattr(p, "symbol", None) or GOLD) == GOLD]
    return fills, probes


@dataclass(frozen=True)
class StaleCloses:
    """What option (b) did to a v3 build's fills (`drop_stale_closes`), stated in the table's `source`."""
    threshold_s: float
    n_stale: int
    n_legs: int              # exit legs (no target) matched to a fill of the build
    n_joined: int            # of them, joined to a close attempt: the ones the rule could judge
    n_no_decision: int       # closes with no close-attempt row (broker-side stops and targets): kept
    n_negative_age: int


def drop_stale_closes(fills: Sequence[Any], exit_legs: Mapping[str, pd.DataFrame],
                      close_attempts: Mapping[str, pd.DataFrame],
                      stale_quote_s: float) -> tuple[list[Any], StaleCloses]:
    """(fills kept, counts): `fills` without those whose own exit leg was priced on a quote more than `stale_quote_s`
    old at its close attempt. The legs are chosen and joined as `read_frames` does (exploration legs, no target, account
    by account, `_quote_ages`); too many attempts before their quotes fail the build (`quote_age_gate`'s rule), and so
    does a store with no exit leg of these fills or no decision row at all (a wrong --data-root: the rule would remove
    nothing while `source` claimed it; code review 2026-12-27)."""
    stale: set[str] = set()
    n_legs = n_nodec = n_neg = n_aged = 0
    for host, df in exit_legs.items():
        cids = {t.client_order_id for t in fills if t.account_id == host}
        if df is None or df.empty or not cids:
            continue
        df = df[df["agent_id"].astype(str).str.startswith("explore:")].dropna(subset=["requested", "filled"])
        if "kind" in df.columns:
            df = df[df["kind"].astype(str) != "target"]
        df = df[df["client_order_id"].astype(str).isin(cids)]
        age = _quote_ages(df, close_attempts.get(host))
        stale |= set(df.loc[(age > stale_quote_s).to_numpy(), "client_order_id"].astype(str))
        n_legs += len(df)
        n_nodec += int(age.isna().sum())
        n_aged += int(age.notna().sum())
        n_neg += int((age < -NEGATIVE_AGE_S).sum())
    if fills and not n_legs:
        raise SystemExit(f"--data-root holds no exit leg of the window's {len(fills)} fills: the stale-quote rule cannot "
                         "be applied; not built")
    if fills and all(d is None or d.empty for d in close_attempts.values()):
        raise SystemExit("--data-root holds no decision row for the window: the stale-quote rule cannot be applied; not "
                         "built")
    _refuse_negative_ages(n_neg, n_aged)
    kept = [t for t in fills if t.client_order_id not in stale]
    return kept, StaleCloses(threshold_s=stale_quote_s, n_stale=len(fills) - len(kept), n_legs=n_legs,
                             n_joined=n_aged, n_no_decision=n_nodec, n_negative_age=n_neg)


def _minute_of(b: MidBars, ts: pd.Timestamp) -> int | None:
    m = ts.floor("min")
    k = int(b.ts.searchsorted(m, side="left"))
    if k >= len(b.ts) or abs((b.ts[k] - m).total_seconds()) > FTB_MATCH_S:
        return None
    return k


def fill_to_bar_rows(fills: Sequence[Any], probes: Sequence[Any], b: MidBars, hosts: Mapping[str, str]) -> pd.DataFrame:
    """One row per replayed fill: broker, session (of the send), opportunity day, research exit, whether the broker's
    exit agreed, and the cost columns (the v3 definitions above)."""
    last = b.ts[-1] - pd.Timedelta(minutes=FTB_TAIL_MIN) if len(b.ts) else None
    rows: list[dict[str, Any]] = []
    for t in fills:
        sent, ex = pd.Timestamp(t.sent_utc), pd.Timestamp(t.exit_utc)
        if last is None or ex >= last or (k0 := _minute_of(b, sent)) is None:
            continue
        side, stop = int(t.side), float(t.stop_usd)
        tgt = float(t.target_usd) if t.target_usd else float("nan")
        brk = _broker_exit(t.exit_reason)
        t_end = pd.Timestamp(t.signal_utc) + pd.Timedelta(seconds=float(t.hold_s)) if t.hold_s else ex
        if brk == "time":
            t_end = ex.ceil("min")          # the broker cut it (hold, time, weekend, broker): replay to that minute
        e, x, bar = replay(b, k0, side, stop, tgt, t_end)
        if bar == "open":
            continue
        oz, fx = float(t.lots) * OZ_PER_LOT, float(t.fx_acct_per_usd)
        with_swap = side * (x - e) - float(t.pnl) / fx / oz
        raw = with_swap + float(t.swap or 0.0) / fx / oz
        anchor = float(t.requested_price if t.requested_price is not None else t.fill_price)
        lucky = max(0.0, side * (float(t.exit_price) - anchor) - tgt) if brk == "target" and np.isfinite(tgt) else 0.0
        exact = brk == "stop" and min(abs(float(t.exit_price) - (a - side * stop))
                                      for a in (anchor, float(t.fill_price))) < EXACT_STOP_USD
        rows.append({"cid": t.client_order_id, "broker": hosts[t.account_id], "sent": sent, "exit": bar,
                     "broker_exit": brk, "matched": bar == brk, "probe": False, "control": t.evidence_class == "control",
                     "cost_usd": raw + lucky, "raw_cost_usd": raw, "cost_with_swap_usd": with_swap,
                     "commission_usd": abs(float(t.commission or 0.0)) / fx / oz, "stop_exact": exact})
    for p in probes:
        sent, ex = pd.Timestamp(p.sent_utc), pd.Timestamp(p.exit_utc)
        if last is None or ex >= last or (k0 := _minute_of(b, sent)) is None or (kx := _minute_of(b, ex)) is None:
            continue
        side = int(p.side)
        x = float(b.close[kx]) if ex.second >= 30 else float(b.open[kx])
        oz, fx = float(p.lots) * OZ_PER_LOT, float(p.fx_acct_per_usd)
        with_swap = side * (x - float(b.open[k0])) - float(p.pnl) / fx / oz
        raw = with_swap + float(p.swap or 0.0) / fx / oz
        rows.append({"cid": p.client_order_id, "broker": hosts[p.account_id], "sent": sent, "exit": "time",
                     "broker_exit": "time", "matched": True, "probe": True, "control": False, "cost_usd": raw, "raw_cost_usd": raw,
                     "cost_with_swap_usd": with_swap, "commission_usd": abs(float(p.commission or 0.0)) / fx / oz,
                     "stop_exact": False})
    out = pd.DataFrame(rows, columns=FTB_COLUMNS)
    stamps = list(out["sent"])
    out["session"] = _labels(stamps)
    out["day"] = _days(stamps)
    return out


def day_clustered_ci(values: np.ndarray, days: np.ndarray, level: float = 0.95) -> tuple[float, float, float]:
    """(mean, lo, hi): the mean +/- t(G-1) x the wider of two cluster-robust standard errors over G days: CR1
    (G/(G-1) corrected) and CR2 (Bell-McCaffrey; for a mean, sum_g S_g^2 / (1 - n_g / n) / n^2), so one large day
    never narrows the charge (quant review of 89e69db3). A single day has no interval (lo = hi = mean)."""
    from scipy import stats
    v = np.asarray(values, dtype=float)
    m = float(v.mean())
    keys, inv = np.unique(np.asarray(days), return_inverse=True)
    g = len(keys)
    if g < 2:
        return m, m, m
    sums = np.bincount(inv, weights=v, minlength=g)
    counts = np.bincount(inv, minlength=g).astype(float)
    n = len(v)
    s2 = (sums - counts * m) ** 2
    se1 = float(np.sqrt(g / (g - 1) * s2.sum()) / n)                                 # CR1
    lev = counts / n
    se2 = float(np.sqrt((s2 / (1.0 - lev)).sum()) / n) if (lev < 1).all() else se1   # CR2 (Bell-McCaffrey)
    se = max(se1, se2)
    q = float(stats.t.ppf(0.5 + level / 2, g - 1))
    return m, m - q * se, m + q * se


def _ftb_cell(x: pd.DataFrame) -> dict[str, Any]:
    """One cell from every fill whose research barrier is its exit (`x`): charged = max(commission, the upper bound over
    all of them, the upper bound over those whose broker exit agreed). A disagreement in our favour is never credited;
    one against us is always charged (quant ruling on 0df6b07f)."""
    m, lo, hi = day_clustered_ci(x["cost_usd"].to_numpy(), x["day"].to_numpy())
    agree = x[x["matched"].astype(bool)]
    mm, mlo, mhi = day_clustered_ci(agree["cost_usd"].to_numpy(), agree["day"].to_numpy()) if len(agree) \
        else (m, lo, hi)
    comm = float(x["commission_usd"].mean())
    n_days = int(x["day"].nunique())
    return {"n_fills": int(len(x)), "n_days": n_days, "n_probes": int(x["probe"].astype(bool).sum()),
            "n_unmatched": int(len(x) - len(agree)), "mean_usd": m, "raw_mean_usd": float(x["raw_cost_usd"].mean()),
            "ci95": (lo, hi), "mean_matched_usd": mm, "ci95_matched": (mlo, mhi), "commission_usd": comm,
            "charged_usd": max(comm, hi, mhi), "sparse": len(x) < FTB_MIN_FILLS or n_days < FTB_MIN_DAYS}


def build_fill_to_bar(rows: pd.DataFrame, *, version: str, window_utc: tuple[str, str],
                      atr14: Mapping[str, float], stale: StaleCloses | None = None) -> dict[str, Any]:
    """The v3 table from `fill_to_bar_rows`: broker -> session (asia, london, newyork, all) -> exit (stop, target, time,
    all) -> cell; a sparse cell charges at least its broker's pooled cell of the same exit. `stale`: what
    `drop_stale_closes` took out of the rows' fills, stated in `source` (None: the rule was not applied)."""
    cells: dict[str, dict[str, dict[str, Any]]] = {}
    trusted: dict[str, bool] = {}
    checks: dict[str, Any] = {}
    for broker in sorted(set(rows["broker"])):
        rb = rows[rows["broker"] == broker]
        ok = rb["matched"].astype(bool)
        mb = rb[ok]
        row: dict[str, dict[str, Any]] = {}
        for session in (*SESSIONS, ALL):     # every replayed fill, in its RESEARCH barrier's cell (quant review)
            ms = rb if session == ALL else rb[rb["session"] == session]
            got: dict[str, Any] = {}
            for ex in (*FTB_EXITS, ALL):
                x = ms if ex == ALL else ms[ms["exit"] == ex]
                if not x.empty:
                    got[ex] = _ftb_cell(x)
            if got:
                row[session] = got
        pooled = row.get(ALL, {})
        for session, got in row.items():
            for ex, c in got.items():
                if c["sparse"] and session != ALL and ex in pooled:
                    c["charged_usd"] = max(c["charged_usd"], pooled[ex]["charged_usd"])
        cells[broker] = row
        bx = rb["broker_exit"] if "broker_exit" in rb.columns else rb["exit"]
        stops = rb[(bx == "stop").to_numpy()]
        trusted[broker] = not (len(stops) >= MIN_STOPS_FOR_TRUST
                               and float(stops["stop_exact"].astype(bool).mean()) >= FTB_EXACT_SHARE)
        for suffix, pop in (("", rb), ("_matched", mb)):     # what v3 prices; the parity table's definition
            ctl = pop[pop["control"].astype(bool) & ~pop["probe"].astype(bool)]
            if len(ctl):
                m, lo, hi = day_clustered_ci(ctl["cost_with_swap_usd"].to_numpy(), ctl["day"].to_numpy())
                checks[f"{broker}_controls_parity{suffix}"] = {"n_fills": int(len(ctl)),
                                                               "n_days": int(ctl["day"].nunique()),
                                                               "mean_usd": m, "ci95": (lo, hi)}
    return {"version": version, "basis": "fill_to_research_bar", "window_utc": list(window_utc),
            "source": "closed gold exploration fills (aux.db exploration_trades; pyramid adds and cost_cells exclusions "
                      "dropped) and scheduled cost probes (cost_probes, cost_measurement), replayed on Dukascopy 1m "
                      "mid bars" + ("" if stale is None else
                                    f"; stale decision quote quarantined ({stale.n_stale}); threshold "
                                    f"{stale.threshold_s:g} s from the leg's quote stamp to its close attempt; exit "
                                    f"legs matched ({stale.n_legs}), of them joined to a close attempt "
                                    f"({stale.n_joined}); closes "
                                    f"without a decision row kept ({stale.n_no_decision}); negative quote age "
                                    f"({stale.n_negative_age})"),
            "research_bars": "Dukascopy 1m mid; entry at the send minute's mid open; stop/target on mid high/low, stop "
                             "first; a minute opening through the stop fills at its open; time exit at the mid close "
                             "before the cut",
            "interval": f"95% t(G-1) interval on the wider of the CR1 and CR2 standard errors clustered by session day "
                        f"(22:00 UTC); charged = max(commission, upper bound over every fill in its research "
                        f"barrier, upper bound over the fills whose broker exit agreed); sparse (< {FTB_MIN_FILLS} fills or < {FTB_MIN_DAYS} "
                        f"days) charges at least the broker's pooled exit cell",
            "target_slippage": "floored at 0 per fill against the order's own level, requested price + target (demo "
                               "price improvement is not bankable for real money)",
            "stops_trusted": trusted, "checks": checks,
            "geometry": {"atr14_median_usd": {k: float(v) for k, v in atr14.items()}},
            "cells": cells}


def refresh_review(table: Mapping[str, Any], rows: pd.DataFrame, *, min_fills: int = FTB_MIN_FILLS,
                   min_days: int = FTB_MIN_DAYS) -> tuple[list[str], list[str]]:
    """ADR 0084 point 6: (due, thin). `due`: the cells ("broker/session/exit") whose realised mean on `rows`
    (`fill_to_bar_rows` of a later window of ten session days) exceeds the table's charge; any entry forces a new
    version (.N+1). Amendment 2026-12-02 (quant C1 on dd029008): "A cell is judged only on at least FTB_MIN_FILLS
    fills over FTB_MIN_DAYS session days in the window, the table's sparse rule; a thinner cell is covered by its
    broker's pooled cell of the same exit." `thin`: those cells, "<cell> thin (<fills>, <days>)", never due."""
    due: list[str] = []
    thin: list[str] = []
    for broker, sessions in table["cells"].items():
        rb = rows[rows["broker"] == broker]
        for session, got in sessions.items():
            rs = rb if session == ALL else rb[rb["session"] == session]
            for ex, c in got.items():
                x = rs if ex == ALL else rs[rs["exit"] == ex]
                if not len(x):
                    continue
                cell, days = f"{broker}/{session}/{ex}", int(x["day"].nunique())
                if len(x) < min_fills or days < min_days:
                    thin.append(f"{cell} thin ({len(x)}, {days})")
                elif float(x["cost_usd"].mean()) > float(c["charged_usd"]):
                    due.append(cell)
    return due, thin


def refresh_due(table: Mapping[str, Any], rows: pd.DataFrame, *, min_fills: int = FTB_MIN_FILLS,
                min_days: int = FTB_MIN_DAYS) -> list[str]:
    """The due cells of `refresh_review`."""
    return refresh_review(table, rows, min_fills=min_fills, min_days=min_days)[0]


def atr14_medians(b: MidBars, lo: pd.Timestamp, hi: pd.Timestamp) -> dict[str, float]:
    """The window's median ATR14 (simple mean of the true range) at each of FTB_SHORT_TFS, on mid bars."""
    df = pd.DataFrame({"open": b.open, "high": b.high, "low": b.low, "close": b.close}, index=b.ts)
    df = df[(df.index >= lo - pd.Timedelta(days=2)) & (df.index < hi)]
    out: dict[str, float] = {}
    for tf in FTB_SHORT_TFS:
        r = df.resample(tf.replace("m", "min"), label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        prev = r["close"].shift(1)
        tr = pd.concat([r["high"] - r["low"], (r["high"] - prev).abs(), (r["low"] - prev).abs()], axis=1).max(axis=1)
        atr = tr.rolling(14).mean()
        out[tf] = float(atr[(atr.index >= lo) & (atr.index < hi)].median())
    return out


FTB_HEADER = """# The cost of record v3 (ADR 0084, amending ADR 0064): what the broker takes BEYOND the
# research replay, USD per oz (= per 0.01 lot), by broker x session x exit type, from broker-reconciled demo fills
# replayed on the research bars. Charged only to NEW pre-registrations that pin this version
# (arms.ArmCosts.screen_charges); lines pinned to v2 keep reading config/cost_of_record.yaml.
# GENERATED by `python -m goldbot.research.cost_of_record fill-to-bar` (definitions in its source); do not edit by hand.
# Adverse positive. Aggregates only: no trade row, account or host.
"""


def _flow(d: Mapping[str, Any]) -> str:
    parts = []
    for k, v in d.items():
        if isinstance(v, bool):
            parts.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, tuple):
            parts.append(f"{k}: [{_num(v[0])}, {_num(v[1])}]")
        elif isinstance(v, int):
            parts.append(f"{k}: {v}")
        elif isinstance(v, float):
            parts.append(f"{k}: {_num(v)}")
        else:
            parts.append(f"{k}: {v}")
    return "{" + ", ".join(parts) + "}"


def render_fill_to_bar_yaml(table: dict[str, Any]) -> str:
    out = [FTB_HEADER.rstrip("\n"), f"version: {table['version']}", f"basis: {table['basis']}",
           f"window_utc: [\"{table['window_utc'][0]}\", \"{table['window_utc'][1]}\"]"]
    out += [f"{k}: {json.dumps(table[k])}" for k in ("source", "research_bars", "interval", "target_slippage")]
    out.append("stops_trusted: " + _flow(table["stops_trusted"]))
    out.append("checks:")
    out += [f"  {k}: {_flow(c)}" for k, c in table["checks"].items()]
    out += ["geometry:", "  atr14_median_usd: " + _flow(table["geometry"]["atr14_median_usd"]), "cells:"]
    for broker, row in table["cells"].items():
        out.append(f"  {broker}:")
        for session, got in row.items():
            out.append(f"    {session}:")
            out += [f"      {ex}: {_flow(c)}" for ex, c in got.items()]
    return "\n".join(out) + "\n"


FTB_PAD = pd.Timedelta(days=3)          # bars read either side of the window (send-minute matching, ATR warm-up)
# a per-year gold 1m research bar file: xauusd_1m_<source>_<year>.parquet (code review LOW 2026-12-07: another
# instrument's or timeframe's per-year file in the folder is never read)
_BAR_YEAR = re.compile(r"^xauusd_1m_.*_((?:19|20)\d\d)\.parquet$")


def load_research_bars(path: str | Path, lo: pd.Timestamp, hi: pd.Timestamp) -> pd.DataFrame:
    """The research 1m bars of [lo - FTB_PAD, hi + FTB_PAD), read with the window pushed down to the file. The holdout
    (exploration_data HOLDOUT_START .. HOLDOUT_END, exclusive) is never read: a padded window that reaches it is
    refused before the file is opened, and a holdout row that comes back anyway stops the build."""
    from goldbot.research.exploration_data import HOLDOUT_END, HOLDOUT_START
    a, z = lo - FTB_PAD, hi + FTB_PAD
    if a < HOLDOUT_END and z > HOLDOUT_START:
        raise ValueError(f"bar window {a} .. {z} reaches the holdout ({HOLDOUT_START.date()} .. {HOLDOUT_END.date()})")
    p = Path(path)
    if p.is_dir():
        # a folder of per-year files (the brain's research.discovery.bars_path) beside MANIFEST.jsonl and .sha256
        # files, with ts_utc in each year's own unit: read year by year, never as one dataset (health 2026-12-07
        # costs:refresh_due "not computed: ArrowInvalid")
        years = range(a.year, (z - pd.Timedelta(1)).year + 1)
        files = [f for f in sorted(p.glob("*.parquet")) if (m := _BAR_YEAR.search(f.name)) and int(m.group(1)) in years]
        if not files:
            raise FileNotFoundError(f"no per-year 1m parquet for {years.start}-{years.stop - 1} in {p}")
        parts = [pd.read_parquet(f, filters=[("ts_utc", ">=", a), ("ts_utc", "<", z)]) for f in files]
        parts = [x.assign(ts_utc=pd.to_datetime(x["ts_utc"], utc=True).dt.as_unit("ns")) for x in parts]
        b1 = pd.concat(parts, ignore_index=True).sort_values("ts_utc", kind="stable")
        if not b1["ts_utc"].is_unique:      # two gold 1m files of one year (a re-pull beside the original)
            raise ValueError(f"duplicate ts_utc across {', '.join(f.name for f in files)} in {p}: one gold 1m file "
                             "per year")
    else:
        b1 = pd.read_parquet(p, filters=[("ts_utc", ">=", a), ("ts_utc", "<", z)])
    b1 = b1.assign(ts_utc=pd.to_datetime(b1["ts_utc"], utc=True).dt.as_unit("ns"))
    ts = b1["ts_utc"]
    if bool(((ts >= HOLDOUT_START) & (ts < HOLDOUT_END)).any()):
        raise ValueError("holdout bars came back from the bar file")
    return b1[((ts >= a) & (ts < z)).to_numpy()].reset_index(drop=True)


REFUSE_OVERWRITE = ("refusing to overwrite a published cost of record (ADR 0084 point 6): write a new file for "
                    "version .N+1")


def _refuse_published(out: str | None) -> None:
    """Quant MED-1 on d8d1e14a (ADR 0084 point 6): a published version is never rewritten. Checked before any read."""
    if out and Path(out).exists():
        raise SystemExit(REFUSE_OVERWRITE)


def _write_new(out: str, text: str) -> None:
    """Exclusive create: a file that appeared during the build is refused too, never truncated."""
    try:
        with Path(out).open("x", encoding="utf-8") as fh:
            fh.write(text)
    except FileExistsError:
        raise SystemExit(REFUSE_OVERWRITE) from None


def main_fill_to_bar(argv: Sequence[str]) -> None:
    ap = argparse.ArgumentParser(description="Build the cost of record v3 (fill-to-research-bar)")
    ap.add_argument("--state-dir", required=True, help="the folder holding aux.db (opened read-only)")
    ap.add_argument("--bars", required=True, help="the research 1m bars (Dukascopy bid/ask parquet, local only)")
    ap.add_argument("--data-root", help="the store root for exit_fills and decisions: quarantine closes priced on a "
                                        "stale decision quote (`.7` on; none: not applied, as `.5` and `.6`)")
    ap.add_argument("--from-day", required=True)
    ap.add_argument("--to-day", required=True)
    ap.add_argument("--host", action="append", required=True, help="account=broker, repeatable")
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", help="the YAML to write (default: stdout)")
    args = ap.parse_args(argv)
    _refuse_published(args.out)
    hosts = dict(h.split("=", 1) for h in args.host)
    lo, hi = _day_bounds(args.from_day, args.to_day)
    b = mid_bars(load_research_bars(args.bars, lo, hi))
    conn = sqlite3.connect(f"file:{Path(args.state_dir) / 'aux.db'}?mode=ro", uri=True)
    try:
        fills, probes = read_fill_to_bar(conn, hosts, lo, hi)
    finally:
        conn.close()
    stale: StaleCloses | None = None
    if args.data_root and fills:
        from goldbot.config import load_settings
        from goldbot.data.store import Store
        store, pad = Store(args.data_root), pd.Timedelta(days=1)
        to = max(pd.Timestamp(t.exit_utc) for t in fills) + pad      # a fill of the window may close after it
        legs, attempts = ({h: x if (x := store.read(table, source=h, symbol=None, start=lo - back, end=to + back))
                           is not None else pd.DataFrame() for h in hosts}
                          for table, back in (("exit_fills", pd.Timedelta(0)), ("decisions", pad)))
        fills, stale = drop_stale_closes(fills, legs, attempts, float(load_settings().risk.stale_tick_seconds))
    rows = fill_to_bar_rows(fills, probes, b, hosts)
    end = min(hi, b.ts[-1] + pd.Timedelta(minutes=1)) if len(b.ts) else hi
    table = build_fill_to_bar(rows, version=args.version, window_utc=(lo.isoformat(), end.isoformat()),
                              atr14=atr14_medians(b, lo, end), stale=stale)
    text = render_fill_to_bar_yaml(table)
    if args.out:
        _write_new(args.out, text)
    else:
        print(text, end="")


def main(argv: Sequence[str] | None = None) -> None:
    import sys
    rest = list(sys.argv[1:] if argv is None else argv)
    if rest[:1] == ["fill-to-bar"]:
        main_fill_to_bar(rest[1:])
        return
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    ap.add_argument("--state-dir", required=True, help="the folder holding aux.db (opened read-only)")
    ap.add_argument("--data-root", help="the store root for exit_fills (none: probe exits only)")
    ap.add_argument("--from-day", required=True)
    ap.add_argument("--to-day", required=True)
    ap.add_argument("--host", action="append", required=True, help="account=broker, repeatable")
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", help="the YAML to write (default: stdout)")
    args = ap.parse_args(rest)
    _refuse_published(args.out)
    hosts = dict(h.split("=", 1) for h in args.host)
    lo, hi = _day_bounds(args.from_day, args.to_day)
    legs: dict[str, pd.DataFrame] = {}
    if args.data_root:
        from goldbot.data.store import Store
        store = Store(args.data_root)
        for host in hosts:
            df = store.read("exit_fills", source=host, symbol=None, start=lo, end=hi)   # Vantage: XAUUSD+
            legs[host] = df if df is not None else pd.DataFrame()
    from goldbot.config import load_settings
    stale_tick_s = float(load_settings().risk.stale_tick_seconds)     # the engine's own stale-quote threshold
    attempts: dict[str, pd.DataFrame] = {}
    if args.data_root:
        pad = pd.Timedelta(days=1)          # a close attempt can follow its leg's (stale) stamp by hours
        for host in hosts:
            d = store.read("decisions", source=host, symbol=None, start=lo - pad, end=hi + pad)
            attempts[host] = d if d is not None else pd.DataFrame()
    conn = sqlite3.connect(f"file:{Path(args.state_dir) / 'aux.db'}?mode=ro", uri=True)
    try:
        # quant F1: a new table charges a stop once; option (b): never a leg priced on a stale quote
        fr = read_frames(conn, legs, hosts, lo, hi, stop_legs=False, stale_quote_s=stale_tick_s,
                         close_attempts=attempts)
    finally:
        conn.close()
    import sys
    for line in quote_age_gate(fr):        # the distribution to stderr: stdout is the table
        print(line, file=sys.stderr)
    text = render_yaml(build_table(fr, version=args.version, window_utc=(lo.isoformat(), hi.isoformat())))
    if args.out:
        _write_new(args.out, text)
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
