"""The inputs of sr-v4's `--live-costs` document (card docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md
rev 5 §2 "Live cost(x)", quant rulings 1 and 8 on PR #555; the document itself is `sr_v4.live_costs_record`). The
driver is scripts/research/sr_v4_train.py: `live-slip-export` (brain) -> `live-rows` (Mac) -> `live-costs` (Mac,
K booked).

What the card fixes and where it lives here:
- **Live candidates** (ruling 8: "computed from the decision-time columns of live candidates in the pre-declared
  window 2026-10-01..11-06, at k = 1"): each card arm's own rule on each broker's M1 store (`broker_candidates`, the
  code path of `history_replay_rows.py candparity`, which the vol-match record already reads), the first WARMUP days
  of the stores left out as there. The engine's live candidates of these arms are the same rule on the same feed;
  the store holds the whole window for every arm, where the exploration ledger holds only the arms and days that
  were switched on.
- **Decision-time columns** (`live_rows`): side; stop_dist = the rule's stop at k = 1 ("Live rows use k = 1 and the
  quoted spread"); spread_dec_usd and price_dec from `sr_v4.decision_quotes` on the broker's own bars, a quote older
  than STALE_QUOTE excluded and counted (ruling 1); dtb3_pct as of the session day's start, exactly as the history
  labels date it (`history_rows.label_rows`); max_hold_s = (max_bars + 1) bars (`engine_hold_s`, the rows build's
  own rule, prereg rev 6). No label, exit or outcome column exists in these rows.
- **Slippage** (ruling 1: "max(0.15, the ub95 of measured per-leg slippage in the broker's cell as of the decision),
  the r2 rule, at k = 1"): `exploration_data.replay_costs_v2`, the r2 labeller's own model, of the broker's ledger
  fills before the decision's session day (the labeller's `daily_costs_v2` rule), per session and leg; vantage's
  synthetic exit legs take ICM's charge there, as the quant ruled on 2026-11-09. cost(x) charges 2 x one per-leg
  value; the exit leg is unknown at decision, so the per-leg value is the round trip's worst case at decision,
  (entry + the dearest exit leg) / 2 (`LiveSlip.per_leg`). Fills dated in the holdout are cut, never read.
- **Brokers** (`live_brokers`): the card prices every live reference at both brokers (L_REF and s_REF are "mean of
  icm and vantage") and serves v0 at each broker whose parity passes, so an arm's live rows pool the brokers where
  its parity passes; an arm passing at none falls back to icm (the Phase B gate account), and the document says so.

Market-derived outputs stay local (ADR 0048); the slip export holds aggregates only (no trade row, account or login).
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.config import tf_seconds
from goldbot.data import holdout_guard
from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.data.timeutil import utc_index
from goldbot.research import exploration_data as EX
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v4 as V4

SLIP_SPEC: Literal["sr-v4-live-slip-1"] = "sr-v4-live-slip-1"
REPLAY_AS: dict[str, str] = {new: old for old, new in sr.HISTORY_OF.items()}     # RBR15 runs RB15's live rule
WARMUP = pd.Timedelta(days=3)          # candparity's: the rules' state (ATR, boxes) warms on the stores' first days
FALLBACK_BROKER = "icm"                # Phase B gates on icm-probe (card §6)
BROKER_ACCOUNTS: dict[str, str] = {"icm": "icm-demo", "vantage": "vantage-demo"}   # the parity stores' accounts
LEG_BARS_FROM = holdout_guard.HOLDOUT_END   # bars for the stop legs are read from here on (code review LOW 2, #570)
CANDIDATE_COLUMNS: tuple[str, ...] = ("arm", "tf", "decision_utc", "side", "stop_usd", "atr14_usd", "max_hold_s")
ROW_COLUMNS: tuple[str, ...] = ("broker", "arm", "tf", "decision_utc", "session_day", "session", "side", "stop_dist",
                                "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s", V4.SLIP_COL)


# ---------------------------------------------------------------------------------------------- candidates
def engine_hold_s(max_bars: np.ndarray, tf: str) -> np.ndarray:
    """max_hold_s = (max_bars + 1) x tf: the engine's hold (engine/exploration.py `_pending`) and the rows build's own
    rule (`history_replay_rows.candidate_rows`; every pinned row carries it), so live full-hold nights are counted
    over the window v0's night_share was measured on (prereg rev 6, live max_hold_s). Not
    `history_replay.horizon_seconds`: that takes max(max_bars, hold_bars) and stretches across closed markets, a
    longer window than the rows'."""
    return ((np.asarray(max_bars, dtype=int) + 1) * tf_seconds(tf)).astype(float)


def broker_minutes(raw: Path, account: str, *, start: pd.Timestamp) -> pd.DataFrame:
    """`account`'s broker M1 store (raw/broker_m1/<account>/<account>_m1_*.parquet) from `start`, one row per minute
    (the last write kept), sorted; never a holdout minute (HoldoutSealed)."""
    files = sorted((raw / "broker_m1" / account).glob(f"{account}_m1_*.parquet"))
    b = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    b = b[[c for c in b.columns if c not in ("available_utc", "month", "source", "symbol", "year")]]
    b = b.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc").reset_index(drop=True)
    b = b[utc_index(b["ts_utc"]) >= start].reset_index(drop=True)
    holdout_guard.refuse(b, what=f"{account} broker minutes")
    return b


def broker_candidates(arm_id: str, bars_1m: pd.DataFrame, blackout: tuple[np.ndarray, np.ndarray], *,
                      after: pd.Timestamp) -> pd.DataFrame:
    """The arm's candidates on one broker's 1m store at its native timeframe (`arm_rules.candidates` under its live
    rule, REPLAY_AS), decided after `after`: CANDIDATE_COLUMNS. stop_usd is the rule's own stop (k = 1); max_hold_s
    the engine's (max_bars + 1) bars (engine/exploration.py `_pending`)."""
    from goldbot.research import arm_rules as R
    from goldbot.research import history_replay as H
    arm = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id))
    tf = arm.timeframe
    db = H.decision_bars(bars_1m, tf)
    c = R.candidates(arm, R.RuleContext(bars=db, b1=bars_1m, blackout_lo=blackout[0], blackout_hi=blackout[1]))
    if c.empty:
        return pd.DataFrame(columns=list(CANDIDATE_COLUMNS))
    idx = c["idx"].to_numpy(int)
    dec = utc_index(db["visible_at"])[idx]
    frame = pd.DataFrame({"arm": arm_id, "tf": tf, "decision_utc": dec, "side": c["side"].to_numpy(float),
                          "stop_usd": c["risk_usd"].to_numpy(float), "atr14_usd": HR.atr14_bars(db)[idx],
                          "max_hold_s": engine_hold_s(c["max_bars"].to_numpy(int), tf)})
    return frame[np.asarray(dec > after)].reset_index(drop=True)


def live_brokers(report: Mapping[str, Any], arm: str, order: Sequence[str]) -> tuple[tuple[str, ...], str]:
    """(brokers whose live rows the arm's document pools, the reason): every PARITY_BROKERS broker where the arm's
    final order passes parity (`history_rows.arm_parity`), else FALLBACK_BROKER."""
    tf = V4.NATIVE_TF[arm]
    ok = tuple(b for b in HR.PARITY_BROKERS if HR.arm_parity(dict(report), b, tf, list(order)))
    if ok:
        return ok, f"pooled: parity passes at {', '.join(ok)}"
    return (FALLBACK_BROKER,), f"fallback {FALLBACK_BROKER}: parity passes at no broker for {arm}"


# ---------------------------------------------------------------------------------------------- slippage
class RatePoint(FrozenRecord):
    """One DTB3 publication (% a year), the instant it was public (`macro.fred_available_utc`) and the date it is the
    rate of (YYYY-MM-DD; the export always records it)."""
    available_utc: UtcTimestamp
    rate_pct: float
    value_date: str | None = None


def readonly_copy(db_file: Path, dest_dir: Path) -> Path:
    """A private copy of `db_file` in `dest_dir`, read through a `mode=ro` URI (code review LOW 1 on #570:
    `Database.open` would create a missing file, chmod it, switch it to WAL and checkpoint it on close). A missing file
    refuses (FileNotFoundError) and nothing is created. A WAL database with no -wal/-shm beside it has no pending frames
    and cannot be opened ro (SQLite needs the -shm), so it is read `immutable`; with them (a running service) it is
    read as a normal ro reader."""
    import sqlite3
    if not db_file.is_file():
        raise FileNotFoundError(f"{db_file} not found: wrong --state-dir? (nothing created)")
    quiet = not any(Path(f"{db_file}{s}").exists() for s in ("-wal", "-shm"))
    uri = f"file:{db_file}?mode=ro" + ("&immutable=1" if quiet else "")
    dest = dest_dir / db_file.name
    src = sqlite3.connect(uri, uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def cut_holdout_legs(legs: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """`legs` without the fills dated in the holdout, and how many were cut (code review LOW 2 on #570: cut BEFORE
    `bar_implied_stop_legs`, so a holdout stop leg never asks for bars)."""
    if not len(legs):
        return legs, 0
    kept = holdout_guard.cut(legs, what="sr-v4 live slip legs")
    return kept, len(legs) - len(kept)


class LiveSlip(FrozenRecord):
    """The brain's export for `live-rows` (aggregates only): per broker and session day of the live-cost window, the
    r2 leg charges ($/oz per "<session>:<leg>", `exploration_data.replay_costs_v2` of the fills before that day's
    start) and the fills each rests on; the DTB3 publications from the end of the holdout on."""
    spec: Literal["sr-v4-live-slip-1"] = SLIP_SPEC
    built_utc: UtcTimestamp
    window: tuple[str, str] = V4.LIVE_COST_WINDOW
    min_fills: int = Field(ge=1)
    prior_usd: float = Field(ge=0)
    charges: dict[str, dict[str, dict[str, float]]]
    fills: dict[str, dict[str, dict[str, int]]]
    legs_cut_holdout: int = Field(0, ge=0)
    legs_excluded: dict[str, int] = Field(default_factory=dict)
    dtb3: list[RatePoint] = Field(default_factory=list)

    def per_leg(self, broker: str, session_day: str, session: str) -> float:
        """The decision's per-leg slippage ub95: (entry + the dearest exit leg) / 2 of the broker's cell of its
        session, as of its session day; a cell the table lacks is the prior. A day or broker not exported raises."""
        day = self.charges.get(broker, {}).get(session_day)
        if day is None:
            raise ValueError(f"the live slip export has no {broker} cell for session day {session_day}")
        from goldbot.execution.costs import EXIT_LEGS

        def c(leg: str) -> float:
            return float(day.get(f"{session}:{leg}", self.prior_usd))
        return (c("entry") + max(c(leg) for leg in EXIT_LEGS)) / 2.0

    def dtb3_frame(self) -> pd.DataFrame:
        return pd.DataFrame({"available_utc": pd.DatetimeIndex([p.available_utc for p in self.dtb3], tz="UTC")
                             if self.dtb3 else pd.DatetimeIndex([], tz="UTC"),
                             "rate_pct": [p.rate_pct for p in self.dtb3]})


def window_days() -> list[str]:
    """Every session day a decision in LIVE_COST_WINDOW can fall on (a Sunday-evening decision is Monday's)."""
    lo, hi = (pd.Timestamp(x) for x in V4.LIVE_COST_WINDOW)
    return [str(d.date()) for d in pd.date_range(lo, hi + pd.Timedelta(days=1), freq="D")]


def live_slip(legs: pd.DataFrame, *, brokers: Collection[str], days: Sequence[str], min_fills: int, prior_usd: float,
              dtb3: pd.DataFrame, legs_excluded: Mapping[str, int] | None = None, legs_cut_holdout: int = 0,
              built_utc: pd.Timestamp | None = None) -> LiveSlip:
    """The export: `legs` (`exploration_data.ledger_legs` -> `cut_holdout_legs` -> `bar_implied_stop_legs`, the
    labeller's path; `legs_cut_holdout` the count already cut) with any holdout leg left cut too, then per broker and
    day `replay_costs_v2(..., before=session_start(day))`. `dtb3` (available_utc, rate_pct, value_date when known)
    must hold no publication and no value dated in the holdout (HoldoutSealed)."""
    if len(dtb3):
        holdout_guard.refuse(dtb3, what="sr-v4 live DTB3", col="available_utc")
        if "value_date" in dtb3.columns:
            holdout_guard.refuse(dtb3, what="sr-v4 live DTB3 values", col="value_date")
    legs, cut = cut_holdout_legs(legs)
    cut += legs_cut_holdout
    charges: dict[str, dict[str, dict[str, float]]] = {}
    fills: dict[str, dict[str, dict[str, int]]] = {}
    for b in sorted(brokers):
        base = EX.ReplayCosts(broker=b, version=SLIP_SPEC, effective_utc=holdout_guard.HOLDOUT_END)
        for d in days:
            m = EX.replay_costs_v2(base, legs, before=EX.session_start(d), min_fills=min_fills, prior_usd=prior_usd)
            charges.setdefault(b, {})[d] = dict(m.charges)
            fills.setdefault(b, {})[d] = dict(m.fills)
    vd = ([str(pd.Timestamp(x).date()) for x in dtb3["value_date"]] if "value_date" in dtb3.columns
          else [None] * len(dtb3))
    pts = [RatePoint(available_utc=t, rate_pct=float(r), value_date=v)
           for t, r, v in zip(utc_index(dtb3["available_utc"]), dtb3["rate_pct"], vd, strict=True)]
    return LiveSlip(built_utc=built_utc if built_utc is not None else pd.Timestamp.now(tz="UTC"), min_fills=min_fills,
                    prior_usd=prior_usd, charges=charges, fills=fills, legs_cut_holdout=cut,
                    legs_excluded=dict(legs_excluded or {}), dtb3=pts)


# ---------------------------------------------------------------------------------------------- rows
def live_rows(cands: pd.DataFrame, bars_by_broker: Mapping[str, pd.DataFrame],
              slip: LiveSlip) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Decision-time rows (ROW_COLUMNS) of `cands` (broker + CANDIDATE_COLUMNS) decided in LIVE_COST_WINDOW, and
    the counts of what was excluded: outside the window, a stale or missing quote, no DTB3 public before the session
    day (per "broker|arm")."""
    lo, hi = (pd.Timestamp(x, tz="UTC") for x in V4.LIVE_COST_WINDOW)
    dec = utc_index(cands["decision_utc"])
    inside = np.asarray((dec >= lo) & (dec < hi + pd.Timedelta(days=1)))
    counts: dict[str, Any] = {"outside_window": int((~inside).sum()), "stale_quote": {}, "no_dtb3": {}}
    c = cands[inside].reset_index(drop=True)
    frames = []
    for broker, g in c.groupby("broker", sort=True):
        g = g.reset_index(drop=True)
        spread, mid = V4.decision_quotes(bars_by_broker[str(broker)], utc_index(g["decision_utc"]))
        frames.append(g.assign(spread_dec_usd=spread, price_dec=mid))
    if not frames:
        return pd.DataFrame(columns=list(ROW_COLUMNS)), counts
    r = pd.concat(frames, ignore_index=True)
    d = utc_index(r["decision_utc"])
    from goldbot.research.history_replay import session_day
    r["session_day"] = session_day(d).astype(str)
    r["session"] = np.asarray(DEFAULT_SESSIONS.session_label(d)).astype(str)
    starts = pd.DatetimeIndex([EX.session_start(x) for x in r["session_day"]])
    r["dtb3_pct"] = HR.HistoryCosts(dtb3=slip.dtb3_frame()).rate_pct(starts - pd.Timedelta(1, "ns"))
    key = r["broker"].astype(str) + "|" + r["arm"].astype(str)
    stale = ~np.isfinite(r["spread_dec_usd"].to_numpy(float))
    no_rate = ~stale & ~np.isfinite(r["dtb3_pct"].to_numpy(float))
    counts["stale_quote"] = {str(k): int(n) for k, n in key[stale].value_counts().sort_index().items()}
    counts["no_dtb3"] = {str(k): int(n) for k, n in key[no_rate].value_counts().sort_index().items()}
    r = r[~stale & ~no_rate].reset_index(drop=True)
    r["stop_dist"] = r["stop_usd"].to_numpy(float)
    r[V4.SLIP_COL] = [slip.per_leg(str(b), str(day), str(s))
                      for b, day, s in zip(r["broker"], r["session_day"], r["session"], strict=True)]
    r = r.sort_values(["arm", "broker", "decision_utc"], kind="stable").reset_index(drop=True)
    return r[list(ROW_COLUMNS)], counts


__all__ = ["BROKER_ACCOUNTS", "CANDIDATE_COLUMNS", "FALLBACK_BROKER", "LEG_BARS_FROM", "LiveSlip", "REPLAY_AS",
           "ROW_COLUMNS", "RatePoint", "SLIP_SPEC", "WARMUP", "broker_candidates", "broker_minutes", "cut_holdout_legs",
           "engine_hold_s", "live_brokers", "live_rows", "live_slip", "readonly_copy", "window_days"]
