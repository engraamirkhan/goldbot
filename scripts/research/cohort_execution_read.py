"""The icm-probe learning cohort's execution-cost read (finding COHORT-EXECUTION-READ).

The binding text is docs/research/note-2026-12-24-g3-cohort-basis.md (evaluator, quant-reviewer), which fixes the
population, epochs, cells, metrics, exclusions and the 30-fill floor. This script adds no choice of its own that is not
listed in AMBIGUITIES below, and those are printed in the report. Two modes:

* `--counts-only` (the default): row counts per arm, epoch, exclusion reason, cell and missing part. No measured value
  leaves the function that computes it (`Sink(keep_values=False)`), logging and warnings are off, an error prints its
  type only, and the output tree is refused when it holds anything but integers under allowlisted names
  (`assert_counts_only`). It then runs the whole read path in memory, output muted, throws the result away and prints
  one line: `read path ok`, or `read path failed: <error type>` (exit 2). So a row only the read parses fails here first.
* `--read` (once, by the research-director, after the quant-reviewer's approval, by 2027-01-08): computes the metrics
  and writes `cohort-execution-read.md` and `.json` in this checkout's docs/research (any other `--out` is refused).
  Refused on or after 2027-01-15, from an uncommitted or unmerged checkout, on inputs other than the ones counted
  (`--inputs-sha256`), and when the report exists.

Both modes read copies: aux.db through the SQLite backup API from an immutable read-only connection (refused with a
live WAL), and the account's `exit_fills` parts, in a private temp directory deleted after. The inputs are hashed
before and after the copy.

    uv run python scripts/research/cohort_execution_read.py --state-dir <dir with aux.db> --data-root <store root>
    uv run python scripts/research/cohort_execution_read.py --state-dir ... --data-root ... \\
        --read --inputs-sha256 <printed by the counts> --out docs/research

Definitions follow `goldbot.research.cost_of_record` with `stop_legs=False` (USD per oz, adverse positive), per fill
because its frames carry no arm, epoch or order id; tests/research/test_cohort_execution_read.py holds the two equal.
The gap is `label_fill_r` (v1) minus the r2 replay label over `exploration_data.fill_replay_pairs`. Demo execution cost
only: never an edge, a promotion or a real-money claim, and it cannot move G3.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import warnings
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.data.store import Store
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.engine import cost_probe
from goldbot.engine.exploration import LEDGER, VOID_CLOSED, ExplorationRecord
from goldbot.instruments import GOLD, contract_size
from goldbot.research import cost_of_record as cor
from goldbot.research.arms import REPO_ROOT
from goldbot.research.evidence_exclusions import excluded, unlimited_market_state
from goldbot.research.exploration_data import REPLAY_V1, REPLAY_V2, fill_replay_pairs

NOTE = "docs/research/note-2026-12-24-g3-cohort-basis.md"
ADDENDUM = "docs/research/addendum-2026-12-30-cohort-read-rulings.md"
REPORT_DIR = Path(REPO_ROOT) / "docs" / "research"                     # the one place of the report: the read is once
SCRIPT = "scripts/research/cohort_execution_read.py"
ACCOUNT, BROKER = "icm-probe", "icm"
BROKER_HOSTS = {"icm-probe": "icm", "icm-demo": "icm"}                 # the broker's stop exits, for `trusted` only
VANTAGE = "vantage-demo"
# the cohort card's Rows table: the arm's own timeframe
ARM_TF: dict[str, str] = {"RBR15": "15m", "Z3D": "5m", "Z1P": "1m", "Z9D": "5m", "Z10D": "5m", "S1A": "5m",
                          "S1B": "5m", "F1A": "15m", "Z2P": "1m", "Z5P": "5m"}
SINCE = pd.Timestamp("2026-11-24", tz="UTC")
UNTIL = pd.Timestamp("2027-01-15", tz="UTC")                           # "with no extension"
MIN_FILLS = 30
EPOCHS = ("capped", "unlimited")
CONTROL = re.compile(r"LC.*|F1C|RBRC15|S0")

ENTRY_SLIP, EXIT_SLIP, OVERSHOOT = "entry slippage", "exit slippage", "stop overshoot"
COST, GAP = "cost per fill", "fill minus replay"
METRICS = (COST, ENTRY_SLIP, EXIT_SLIP, OVERSHOOT, GAP)
UNITS = {COST: "USD/oz", ENTRY_SLIP: "USD/oz", EXIT_SLIP: "USD/oz", OVERSHOOT: "USD/oz", GAP: "R"}
MARKET, INITIAL_STOP = "market", "initial_stop"

# a fill of the ten arms on the account goes to the first group it is in, in this order
FILL_GROUPS = ("order_never_held", "still_open", "candidate_not_taken_or_unknown", "quarantined", "evidence_void",
               "unlimited_market_state", "unknown_epoch")
AMBIGUITIES = (
    "Window: a fill is in the registered window by its send time (sent_utc in [2026-11-24, 2027-01-15) UTC).",
    "Capped epoch: the engine writes no tag on a capped fill, so a missing limits_epoch reads as capped.",
    "Non-positive spread at send: a quote error by cost_of_record.py (quant F4), so the fill is left out of entry "
    "slippage and cost per fill and counted. The note does not name it.",
    "Stale decision quote: the note names stop_legs=False only, so the optional stale-quote rule of cost_of_record.py "
    "is not applied. It could touch only exits that are neither initial stops nor targets; its effect is unknown.",
    "Moved stop: a stop exit more than 0.50 USD better than the initial stop is not overshoot (cost_of_record.py); its "
    "leg is exit slippage of kind stop.",
    "A leg stamped while the market is closed is left out everywhere: a closed-market exit is a missing exit part of "
    "cost per fill, and a closed-market entry leaves the fill out of entry slippage, cost per fill and the gap.",
    "A fill with several exit legs has no single exit slippage: its exit part is missing for cost per fill, and each "
    "leg counts on its own in exit slippage.",
    "Stop exit with no recorded fill price. The one such fill (Z3D, adopted) is left out of overshoot, as in "
    "cost_of_record.py. Its exit leg is also left out of exit slippage, because the note bars initial-stop exits there; "
    "cost_of_record.py itself would keep that leg. The fill is counted in both places.",
    "A cohort arm's fill of evidence class explore_sample (a candidate the model gate had rejected, sent as a sample) "
    "is in the note's population by its account, arm and taken = 1, so it is kept and counted.",
    "Interval: the note fixes a day-clustered 95 % interval, not its method. It is cost_of_record.day_clustered_ci: the "
    "mean +/- t(G-1) x the wider of the CR1 and CR2 errors over G opportunity days (22:00 UTC). The day is the send day "
    "for entry slippage, cost per fill and the gap, and the exit day for exit slippage and overshoot. A one-day cell "
    "has none.",
    "Trusted: cost_of_record.py's test on all gold stop exits of the broker (icm-probe and icm-demo) in the window. It "
    "labels overshoot, and the overshoot part of cost per fill, as a demo artefact and removes no figure.",
    "Tier-1 column: the disclosure lists overshoot, slippage and the gap; the note says each cell, so cost per fill "
    "has it too. Its sides have no 30-fill floor and are never quoted as a cell's figure. A fill with no "
    "blackout tag is counted as unread.",
    "r1 is shown on the r2 pairs that also have an r1 label.",
    "taken = 1 is the candidate row's: a ledger fill without a taken candidate row is excluded and counted.",
    "An r2 label whose replay never entered is 0 R; fill_replay_pairs keeps such a pair, so it is kept and counted.",
    "The nightly learner's in-memory held-out rule is not applied; on the counted snapshot it holds out no fill.",
)
LIMITS = (
    "Commission: the engine's deal reader (goldbot/execution/deals.py) takes a commission missing on only some of a "
    "position's deals as zero, so a stored commission, and with it cost per fill and the fill label, could be "
    "understated. Such a fill cannot be told apart in the store; fills whose whole commission is zero are counted.",
)
LABEL_COSTS = ("commission", "swap", "currency_rate")


class Refused(Exception):
    """A refusal whose text is fixed here and holds no value read from a store."""


# ------------------------------------------------------------------------------------------------------ the inputs
def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def input_files(state_dir: Path, data_root: Path) -> dict[str, Path]:
    """Name (relative, no host path) -> file: aux.db and every part of the account's exit legs."""
    db, legs = state_dir / "aux.db", data_root / "exit_fills" / f"source={ACCOUNT}"
    parts = sorted(legs.rglob("*.parquet"))
    if not db.is_file():
        raise Refused("no aux.db in --state-dir")
    if not parts:
        raise Refused("no exit_fills of the account under --data-root")
    return {"aux.db": db, **{p.relative_to(data_root).as_posix(): p for p in parts}}


def hashes(files: Mapping[str, Path]) -> dict[str, str]:
    return {name: _sha(p) for name, p in sorted(files.items())}


def combined(sums: Mapping[str, str]) -> str:
    return hashlib.sha256("".join(f"{v}  {k}\n" for k, v in sorted(sums.items())).encode()).hexdigest()


def copy_inputs(files: Mapping[str, Path], into: Path) -> tuple[Database, pd.DataFrame]:
    """aux.db (opened on the copy, brought to this code's schema there) and every exit leg, from copies in `into`."""
    src = files["aux.db"]
    wal = src.with_name(src.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise Refused("aux.db has a live WAL: take a snapshot with the backup API first")
    s = sqlite3.connect(f"file:{quote(str(src))}?mode=ro&immutable=1", uri=True)
    d = sqlite3.connect(into / "aux.db")
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()
    for name, p in files.items():
        if name != "aux.db":
            (into / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, into / name)
    legs = Store(into).read("exit_fills", source=ACCOUNT, symbol=None)
    return Database(into / "aux.db", "aux"), legs


# ---------------------------------------------------------------------------------------------------- measured rows
class Row(FrozenRecord):
    """One leg (or fill, or pair) of one metric in its cell. `value` and `r1` stay None in counts mode."""
    metric: str
    epoch: str
    session: str
    order_type: str
    tf: str
    ref: str                                     # client order id (a leg's own index after it)
    day: int                                     # opportunity day (22:00 UTC) of the metric's stamp
    window: Literal["in", "out", "unread"]       # tier-1 news window (disclosure 2026-12-11)
    label_cost_missing: bool = False             # gap only: commission, swap or currency rate missing in the label
    value: float | None = None
    r1: float | None = None


class Sink:
    """The rows and counts of one pass. With `keep_values` False a value is dropped here, on arrival."""

    def __init__(self, *, keep_values: bool):
        self.keep_values = keep_values
        self.rows: list[Row] = []
        self.counts: dict[str, Counter[str]] = {}

    def add(self, *, value: float, r1: float | None = None, **cell: Any) -> None:
        kept: dict[str, Any] = {"value": float(value), "r1": r1} if self.keep_values else {}
        self.rows.append(Row(**cell, **kept))

    def count(self, table: str, *key: str, n: int = 1) -> None:
        self.counts.setdefault(table, Counter())["/".join(key)] += n


def _num(x: Any) -> float | None:
    if x is None or pd.isna(x):
        return None
    return float(x) if math.isfinite(float(x)) else None


def session_of(ts: pd.Timestamp) -> str | None:
    """The cost table's session label at `ts`, None while the market is closed."""
    idx = pd.DatetimeIndex([ts])
    return str(DEFAULT_SESSIONS.session_label(idx)[0]) if DEFAULT_SESSIONS.is_open(idx)[0] else None


def day_of(ts: pd.Timestamp) -> int:
    return int((int(epoch_ns(pd.DatetimeIndex([ts]))[0]) // cor.MINUTE_NS + cor.DAY_SHIFT_MIN) // 1440)


def news_window(r: ExplorationRecord) -> Literal["in", "out", "unread"]:
    if r.in_blackout is None:
        return "unread"
    return "in" if r.in_blackout and r.blackout_kind == "tier1" else "out"


def epoch_of(r: ExplorationRecord) -> str | None:
    """The row's own tag, never its date; None for a tag this read does not know."""
    return "capped" if r.limits_epoch is None else "unlimited" if r.limits_epoch == "unlimited" else None


def kind_of(x: Any) -> str | None:
    """An exit leg's stored `kind` as a name; None when it has none (never inferred)."""
    if x is None or pd.isna(x) or not str(x).strip():
        return None
    return str(x) if re.fullmatch(r"[a-z][a-z_]{0,39}", str(x)) else "unlisted_kind"


# -------------------------------------------------------------------------------------------------------- population
def _group(arm: str, account: str) -> str | None:
    """The excluded group of a row by its arm and account, None for the ten arms on the cohort's account."""
    if account == VANTAGE:
        return "vantage_demo"
    if CONTROL.fullmatch(arm):
        return "control"
    if account != ACCOUNT:
        return "other_account"
    return None if arm in ARM_TF else "other_arm"


def population(db: Database, out: Sink) -> list[tuple[ExplorationRecord, str]]:
    """The cohort's fills with their epoch, after every exclusion of the note, each group counted in `out`."""
    lo, hi = int(SINCE.value), int(UNTIL.value)
    with db.connection() as conn:
        candidates = conn.execute("SELECT candidate_id, account_id, arm_id, taken, quarantine IS NOT NULL, "
                                  "decision_ns FROM exploration_obs ORDER BY candidate_id").fetchall()
        shut = {str(c): int(x) for c, x in conn.execute("SELECT client_order_id, closed FROM exploration_trades")}
        ledger = LEDGER.select(conn, "ts_ns >= ? AND ts_ns < ?", (lo, hi))
        void = excluded(conn, "cost_cells")
        probes = conn.execute(f"SELECT COUNT(*) FROM {cost_probe.LEDGER.table} WHERE account_id = ? AND ts_ns >= ? "  # noqa: S608
                              "AND ts_ns < ?", (ACCOUNT, lo, hi)).fetchone()[0]
    obs: dict[str, tuple[bool, bool]] = {}
    for cid, account, arm, taken, quarantined, at in candidates:
        obs[str(cid)] = (bool(taken), bool(quarantined))
        if not lo <= int(at) < hi:
            continue
        if (g := _group(str(arm), str(account))) is not None:
            out.count("excluded_candidates", g)
        elif not taken:
            out.count("excluded_candidates", "replay_only", str(arm))
        else:
            out.count("taken_candidates", str(arm))
    if probes:
        out.count("excluded_orders", "cost_probe", n=int(probes))
    kept: list[tuple[ExplorationRecord, str]] = []
    for r in sorted(ledger, key=lambda r: (r.sent_utc, r.client_order_id)):
        if (g := _group(r.arm_id, r.account_id)) is not None:
            out.count("excluded_orders", g)
            continue
        if r.tf != ARM_TF[r.arm_id] or r.symbol != GOLD:
            raise Refused("a cohort fill is not on its arm's registered timeframe and instrument")
        out.count("cohort_orders", r.arm_id)
        taken, quarantined = obs.get(r.client_order_id, (False, False))
        epoch = epoch_of(r)
        hit = dict(zip(FILL_GROUPS, (shut[r.client_order_id] == VOID_CLOSED, shut[r.client_order_id] == 0, not taken,
                                     quarantined, r.client_order_id in void, unlimited_market_state(r),
                                     epoch is None), strict=True))
        groups = [g for g in FILL_GROUPS if hit[g]]
        for g in groups:
            out.count("fills_in_group", g)
        if groups or epoch is None:
            out.count("excluded_fills", groups[0], r.arm_id, epoch or "unknown")
            continue
        out.count("fills", epoch, r.arm_id)
        if r.evidence_class != "learning_cohort":
            out.count("fills_without_cohort_evidence_class", epoch)
        kept.append((r, epoch))
    return kept


# ----------------------------------------------------------------------------------------------------------- metrics
def initial_stop_overshoot(r: ExplorationRecord) -> tuple[bool, float | None]:
    """(whether the exit is one at the initial stop, its overshoot), as `cost_of_record.read_frames` defines them. An
    unreadable overshoot stays an initial-stop exit without a value, so its leg is never charged as slippage."""
    if r.exit_reason not in cor.STOP_EXITS:
        return False, None
    asked, dist, got = _num(r.requested_price), _num(r.stop_usd), _num(r.exit_price)
    if asked is None or not dist or got is None:
        return True, None
    over = r.side * ((asked - r.side * dist) - got)
    if r.arm_id.startswith(cor.TRAILING_ARM_PREFIXES) or over < -cor.MOVED_STOP_USD:
        return False, None
    return True, over


class Leg(FrozenRecord):
    at: pd.Timestamp
    kind: str | None
    slip: float | None


def legs_by_order(legs: pd.DataFrame, ids: Iterable[str], out: Sink) -> dict[str, list[Leg]]:
    """The exit legs of `ids`, in stamp order; the arms' legs without an order id and those of a left-out fill are
    counted. A store without a `kind` column has only unread kinds."""
    known, got = set(ids), dict[str, list[Leg]]()
    if legs.empty:
        return got
    mine = legs[legs["agent_id"].astype(str).isin({f"explore:{a}" for a in ARM_TF})]
    order = [c for c in ("ts_utc", "client_order_id", "kind") if c in mine]
    for d in mine.sort_values(order, kind="stable").to_dict("records"):
        cid = d.get("client_order_id")
        if cid is None or pd.isna(cid):
            out.count("exit_legs_left_out", "no_order_id")
            continue
        if str(cid) not in known:
            out.count("exit_legs_left_out", "fill_not_in_population")
            continue
        asked, filled = _num(d["requested"]), _num(d["filled"])
        got.setdefault(str(cid), []).append(Leg(
            at=pd.Timestamp(d["ts_utc"]), kind=kind_of(d.get("kind")),
            slip=None if asked is None or filled is None else float(d["side"]) * (asked - filled)))
    return got


def exit_part(r: ExplorationRecord, legs: Sequence[Leg]) -> float | None:
    """What the exit adds to cost per fill: the initial stop's overshoot, nothing for a target fill, else the slippage
    of its one exit leg; None when that is missing, unread, or stamped while the market is closed."""
    at_stop, over = initial_stop_overshoot(r)
    if at_stop:
        return over if r.exit_utc is not None and session_of(r.exit_utc) is not None else None
    if r.exit_reason == "target":
        return 0.0
    if len(legs) != 1 or legs[0].kind is None:
        return None
    if legs[0].kind == "target":
        return 0.0
    return legs[0].slip if session_of(legs[0].at) is not None else None


def unbooked(r: ExplorationRecord) -> list[str]:
    """Which of commission, swap and the currency rate the row has not got (a rate of 0 is no rate, as in v1)."""
    return [k for k, x in zip(LABEL_COSTS, (r.commission, r.swap, r.fx_acct_per_usd or None), strict=True)
            if _num(x) is None]


def booked_cost(r: ExplorationRecord) -> float | None:
    """Commission charged plus swap paid, USD per oz (a swap credit is ignored); None when either or the rate is
    missing."""
    if unbooked(r) or r.lots <= 0:
        return None
    per_oz = r.lots * contract_size(GOLD) * float(r.fx_acct_per_usd or math.nan)
    return (abs(float(r.commission or 0.0)) + max(0.0, -float(r.swap or 0.0))) / per_oz


def measure_costs(fills: Sequence[tuple[ExplorationRecord, str]], legs: Mapping[str, Sequence[Leg]], out: Sink) -> None:
    """Entry slippage, exit slippage, stop overshoot and cost per fill of every fill, each missing part counted."""
    for r, epoch in fills:
        out.count("fills_with_zero_commission", epoch, n=int(_num(r.commission) == 0.0))
        cid, tf, mine = r.client_order_id, ARM_TF[r.arm_id], legs.get(r.client_order_id, ())
        cell: dict[str, Any] = {"epoch": epoch, "tf": tf, "ref": cid, "window": news_window(r)}
        at_stop, over = initial_stop_overshoot(r)
        # ---- entry slippage and cost per fill, in the session of the entry send
        session = session_of(r.sent_utc)
        asked, got, spread = _num(r.requested_price), _num(r.fill_price), _num(r.spread_usd)
        slip = None if asked is None or got is None else r.side * (got - asked)
        bad_quote = spread is not None and spread <= 0
        if session is None:
            for m in (ENTRY_SLIP, COST):
                out.count("left_out", m, epoch, "market_closed")
        elif bad_quote:
            for m in (ENTRY_SLIP, COST):
                out.count("left_out", m, epoch, "non_positive_spread")
        else:
            cell_in = {**cell, "session": session, "order_type": MARKET, "day": day_of(r.sent_utc)}
            if slip is None:
                out.count("left_out", ENTRY_SLIP, epoch, "missing_price")
            else:
                out.add(metric=ENTRY_SLIP, value=slip, **cell_in)
            leaving, booked = exit_part(r, mine), booked_cost(r)
            missing = [k for k, x in (("spread", spread), ("entry_slippage", slip), ("exit", leaving)) if x is None]
            missing += unbooked(r)
            if spread is None or slip is None or leaving is None or booked is None:
                out.count("left_out", COST, epoch, "missing_part")
                for part in missing or ["lots"]:
                    out.count("cost_parts_missing", epoch, part)
            else:
                out.add(metric=COST, value=spread + slip + leaving + booked, **cell_in)
        # ---- overshoot, in the session of the exit
        exit_session = session_of(r.exit_utc) if r.exit_utc is not None else None
        if at_stop and r.exit_utc is not None:
            if got is None:                      # cost_of_record.py reads the closes of rows with a fill price only
                out.count("left_out", OVERSHOOT, epoch, "no_fill_price")
            elif over is None:
                out.count("left_out", OVERSHOOT, epoch, "missing_price")
            elif exit_session is None:
                out.count("left_out", OVERSHOOT, epoch, "market_closed")
            else:
                out.add(metric=OVERSHOOT, value=over, session=exit_session, order_type=INITIAL_STOP,
                        day=day_of(r.exit_utc), **cell)
        elif at_stop:
            out.count("left_out", OVERSHOOT, epoch, "no_exit_time")
        elif r.exit_reason in cor.STOP_EXITS:
            out.count("moved_stop_exits", epoch)
        # ---- exit slippage, leg by leg
        if len(mine) > 1:
            out.count("fills_with_several_exit_legs", epoch)
        if not mine and not at_stop and r.exit_reason != "target":
            out.count("left_out", EXIT_SLIP, epoch, "no_exit_leg")
        for i, leg in enumerate(mine):
            exit_session = session_of(leg.at)
            why = ("initial_stop" if at_stop else "unread" if leg.kind is None else "target" if leg.kind == "target"
                   else "missing_price" if leg.slip is None else "market_closed" if exit_session is None else None)
            if why is not None:
                out.count("left_out", EXIT_SLIP, epoch, why)
            else:
                out.add(**{**cell, "ref": f"{cid}#{i}"}, metric=EXIT_SLIP, value=float(leg.slip or 0.0),
                        session=exit_session, order_type=leg.kind, day=day_of(leg.at))


def measure_gap(db: Database, fills: Sequence[tuple[ExplorationRecord, str]], out: Sink) -> None:
    """label_fill_r (v1) minus the r2 label over the fills with both, r1 beside it."""
    gold = dict.fromkeys(ARM_TF, GOLD)             # never the spec's list: an arm may be de-registered by the read
    r2, r1 = ({str(p["candidate_id"]): p for p in fill_replay_pairs(db, broker=BROKER, replay_version=v,
                                                                    instruments=gold).to_dict("records")}
              for v in (REPLAY_V2, REPLAY_V1))
    with db.connection() as conn:
        labels = {str(c): (bool(f), bool(x)) for c, f, x in conn.execute(
            "SELECT candidate_id, label_fill_r IS NOT NULL, COALESCE(censored, 0) FROM exploration_obs")}
    for r, epoch in fills:
        cid, session = r.client_order_id, session_of(r.sent_utc)
        if session is None:
            out.count("left_out", GAP, epoch, "market_closed")
            continue
        if cid not in r2:
            has_fill, censored = labels.get(cid, (False, False))
            if not has_fill:
                out.count("left_out", GAP, epoch, "censored_fill_label" if censored else "missing_fill_label")
            else:
                out.count("left_out", GAP, epoch, "missing_r2_label")
            continue
        p, q = r2[cid], r1.get(cid)
        gone = unbooked(r)
        for k in gone:
            out.count("label_costs_missing", epoch, k)
        if str(p["label_barrier"]) not in ("stop", "target", "time"):
            out.count("pairs_whose_replay_never_entered", epoch)
        out.add(metric=GAP, value=float(p["fill_r"]) - float(p["replay_r"]),
                r1=None if q is None else float(q["fill_r"]) - float(q["replay_r"]), epoch=epoch, session=session,
                order_type=MARKET, tf=ARM_TF[r.arm_id], ref=cid, day=day_of(r.sent_utc), window=news_window(r),
                label_cost_missing=bool(gone))


def measure(db: Database, legs: pd.DataFrame, *, keep_values: bool) -> Sink:
    out = Sink(keep_values=keep_values)
    fills = population(db, out)
    measure_costs(fills, legs_by_order(legs, (r.client_order_id for r, _ in fills), out), out)
    measure_gap(db, fills, out)
    return out


# ------------------------------------------------------------------------------------------------------------- cells
Key = tuple[str, str, str, str, str]              # metric, epoch, session, order type, timeframe


def by_cell(rows: Iterable[Row]) -> dict[Key, list[Row]]:
    got: dict[Key, list[Row]] = {}
    for r in rows:
        got.setdefault((r.metric, r.epoch, r.session, r.order_type, r.tf), []).append(r)
    return {k: sorted(got[k], key=lambda r: r.ref)
            for k in sorted(got, key=lambda k: (METRICS.index(k[0]), EPOCHS.index(k[1]), k[2:]))}


# -------------------------------------------------------------------------------------------------------- counts mode
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_ -]*(/[A-Za-z0-9][A-Za-z0-9_ -]*)*")
_HEX = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}|unknown")


def assert_counts_only(tree: Mapping[str, Any]) -> None:
    """Two hashes at the top, then named tables of non-negative integers; anything else is refused."""
    for name, table in tree.items():
        if isinstance(table, str):
            if name not in ("git_commit", "inputs_sha256", "aux_db_sha256") or not _HEX.fullmatch(table):
                raise Refused("counts mode: a text that is not a hash")
            continue
        if not _NAME.fullmatch(name) or not isinstance(table, Mapping):
            raise Refused("counts mode: something other than a named table of counts")
        for key, n in table.items():
            if not _NAME.fullmatch(key) or type(n) is not int or n < 0:
                raise Refused("counts mode: something other than a count")


def counts_tree(m: Sink, *, sums: Mapping[str, str], commit: str) -> dict[str, Any]:
    cells = by_cell(m.rows)
    ready = Counter[str]()
    for k, rows in cells.items():
        ready["/".join((k[0], k[1], "readable" if len(rows) >= MIN_FILLS else "under_30"))] += 1
    tree = {"git_commit": commit, "inputs_sha256": combined(sums), "aux_db_sha256": sums["aux.db"],
            **{t: dict(sorted(c.items())) for t, c in sorted(m.counts.items())},
            "cells": {"/".join(k): len(rows) for k, rows in cells.items()},
            "cells_by_count": dict(sorted(ready.items()))}
    assert_counts_only(tree)
    return tree


def render_counts(tree: Mapping[str, Any]) -> str:
    assert_counts_only(tree)
    lines = ["cohort execution read: counts only"]
    for name, table in tree.items():
        if isinstance(table, str):
            lines.append(f"{name} {table}")
            continue
        lines += ["", f"[{name}] total {sum(table.values())}"] + [f"{n:7d}  {key}" for key, n in table.items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------------------- read mode
class Split(FrozenRecord):
    """One side of the tier-1 news-window column: reported, never deciding."""
    n: int
    mean: float | None = None


class Cell(FrozenRecord):
    metric: str
    epoch: str
    session: str
    order_type: str
    tf: str
    unit: str
    n: int
    readable: bool
    # every field below stays None in a cell that is not readable
    days: int | None = None
    mean: float | None = None
    ci95: tuple[float, float] | None = None              # None with fewer than two days
    tier1: dict[str, Split] | None = None
    r1_n: int | None = None
    r1_mean: float | None = None
    r1_ci95: tuple[float, float] | None = None
    label_cost_missing: int | None = None


def day_interval(values: np.ndarray, days: np.ndarray) -> tuple[float, float] | None:
    """The 95 % interval of `cost_of_record.day_clustered_ci`; None on one day (that function then returns the mean)."""
    if len(np.unique(days)) < 2:
        return None
    _, lo, hi = cor.day_clustered_ci(values, days, 0.95)
    return float(lo), float(hi)


def read_cell(key: Key, rows: Sequence[Row]) -> Cell:
    metric, epoch, session, order_type, tf = key
    base: dict[str, Any] = {"metric": metric, "epoch": epoch, "session": session, "order_type": order_type, "tf": tf,
            "unit": UNITS[metric], "n": len(rows)}
    if len(rows) < MIN_FILLS:
        return Cell(**base, readable=False)
    v = np.array([r.value for r in rows], dtype=float)
    days = np.array([r.day for r in rows], dtype=np.int64)
    side = np.array([r.window for r in rows])
    extra: dict[str, Any] = {}
    if metric == GAP:
        r1 = np.array([np.nan if r.r1 is None else r.r1 for r in rows], dtype=float)
        ok = ~np.isnan(r1)
        extra = {"r1_n": int(ok.sum()), "label_cost_missing": sum(r.label_cost_missing for r in rows)}
        if ok.any():
            extra |= {"r1_mean": float(r1[ok].mean()), "r1_ci95": day_interval(r1[ok], days[ok])}
    return Cell(**base, readable=True, days=len(np.unique(days)), mean=float(v.mean()),
                ci95=day_interval(v, days),
                tier1={w: Split(n=int((side == w).sum()), mean=float(v[side == w].mean()) if (side == w).any() else None)
                       for w in ("in", "out", "unread")}, **extra)


class StopTest(FrozenRecord):
    """cost_of_record.py's test of the broker's stop exits: `trusted` None when it had too few to test."""
    trusted: bool | None
    stop_exits: int


def stops_trusted(db: Database) -> StopTest:
    """That file's own test over the broker's pooled gold stop exits (it needs MIN_STOPS_FOR_TRUST of them)."""
    with db.connection() as conn:
        fr = cor.read_frames(conn, {}, BROKER_HOSTS, SINCE, UNTIL, stop_legs=False)
    if fr.entries.empty:
        return StopTest(trusted=None, stop_exits=0)
    table = cor.build_table(fr, version="cohort-read", window_utc=(str(SINCE), str(UNTIL)), resamples=1)
    cell = table["cells"].get(cor.cell_key(BROKER, GOLD))
    n = 0 if cell is None else int(cell[cor.ALL]["n_stop_exits"])
    return StopTest(trusted=bool(cell[cor.ALL]["overshoot_trusted"]) if cell and n >= cor.MIN_STOPS_FOR_TRUST else None,
                    stop_exits=n)


def report(m: Sink, *, stops: StopTest, sums: Mapping[str, str], commit: str) -> dict[str, Any]:
    if not m.keep_values:
        raise Refused("a counts-only pass holds no value to report")
    cells = [read_cell(k, rows) for k, rows in by_cell(m.rows).items()]
    readable = {(c.metric, c.epoch) for c in cells if c.readable}
    return {"note": NOTE, "addendum": ADDENDUM, "script": SCRIPT, "git_commit": commit, "inputs_sha256": combined(sums),
            "inputs": dict(sorted(sums.items())), "window_utc": [SINCE.isoformat(), UNTIL.isoformat()],
            "min_fills": MIN_FILLS,
            "interval": {"method": "t(G-1) x max(CR1, CR2)", "cluster": "opportunity day 22:00 UTC", "level": 0.95},
            "stop_overshoot_trusted": stops.trusted, "stop_exits_tested": stops.stop_exits, "limits": list(LIMITS),
            "not_readable": [f"{x} / {e}" for x in METRICS for e in EPOCHS
                                                                 if (x, e) not in readable],
            "ambiguities": list(AMBIGUITIES),
            "counts": {t: dict(sorted(c.items())) for t, c in sorted(m.counts.items())},
            "cells": [c.model_dump(mode="json") for c in cells]}


def _value(x: float | None) -> str:
    return "-" if x is None else f"{x:+.4f}"


def _ci(x: Sequence[float] | None) -> str:
    return "one day" if x is None else f"[{x[0]:+.4f}, {x[1]:+.4f}]"


def render_report(rep: Mapping[str, Any]) -> str:
    """The markdown of `report`. A cell that is not readable shows its count and nothing else."""
    artefact = rep["stop_overshoot_trusted"] is False
    verdict = {True: "trusted", False: "not trusted (a demo artefact)", None: "not tested"}[rep["stop_overshoot_trusted"]]
    out = ["# The icm-probe cohort's execution-cost read", "",
           f"Basis: `{NOTE}`. Script: `{SCRIPT}` at `{rep['git_commit']}`. Inputs sha256 `{rep['inputs_sha256']}` "
           "(each file in the JSON). K 0.", "",
           "Descriptive demo execution cost only. It supports no edge, promotion or real-money claim and cannot move "
           "G3. The fills are a selected subset, and arms left the sample at different dates because of their "
           "results. r2 is charged partly from the broker's own earlier fills with a floor at zero, so a small gap is "
           "partly built in and a gap in the fills' favour is partly expected.", "",
           "Adverse is positive for costs (USD per oz). The gap is fill R minus r2 R: positive means the fill did "
           f"better than its replay. A cell needs {MIN_FILLS} legs of its own; intervals are descriptive.", "",
           f"Broker stop exits (cost_of_record.py's test): **{verdict}**, {rep['stop_exits_tested']} stop exits.", ""]
    for metric in METRICS:
        out += [f"## {metric[0].upper()}{metric[1:]} ({UNITS[metric]})", ""]
        if metric == OVERSHOOT and artefact:
            out += ["**Demo artefact, not a measurement:** the broker's stop exits fill at the stop price.", ""]
        if metric == COST and artefact:
            out += ["The overshoot part of these costs is a demo artefact: the broker's stop exits fill at the stop "
                    "price.", ""]
        for epoch in EPOCHS:
            cells = [c for c in rep["cells"] if c["metric"] == metric and c["epoch"] == epoch]
            out.append(f"### {epoch}")
            if f"{metric} / {epoch}" in rep["not_readable"]:
                out += ["", "**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor "
                        "evidence of low cost."]
            if cells:
                gap = " r1 mean (n) | r1 95 % | label cost missing |" if metric == GAP else ""
                out += ["", f"| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |{gap}",
                        "|" + "---|" * (10 + (3 if gap else 0))]
            for c in cells:
                head = f"| {c['session']} | {c['order_type']} | {c['tf']} | {c['n']} |"
                if not c["readable"]:
                    out.append(head + " not readable |" + " |" * (5 + (3 if metric == GAP else 0)))
                    continue
                t = c["tier1"]
                row = (f"{head} {c['days']} | {_value(c['mean'])} | {_ci(c['ci95'])} | "
                       + " | ".join(f"{_value(t[w]['mean'])} ({t[w]['n']})" for w in ("in", "out", "unread")) + " |")
                if metric == GAP:
                    r1 = _ci(c["r1_ci95"]) if c["r1_n"] else "-"
                    row += f" {_value(c['r1_mean'])} ({c['r1_n']}) | {r1} | {c['label_cost_missing']} |"
                out.append(row)
            out.append("")
    out += ["## Counts", ""]
    for name, table in rep["counts"].items():
        out += [f"### {name}", "", "| what | rows |", "|---|---|", *(f"| {k} | {n} |" for k, n in table.items()), ""]
    out += ["## Limits", "", *(f"- {a}" for a in rep["limits"]), ""]
    out += ["## Readings the note leaves open", "", f"Ruled before any result in `{ADDENDUM}`.", "",
            *(f"- {a}" for a in rep["ambiguities"]), ""]
    return "\n".join(out)


# --------------------------------------------------------------------------------------------------------------- run
def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, timeout=60)


def git_commit() -> str:
    try:
        head = _git("rev-parse", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return head.stdout.strip() if head.returncode == 0 else "unknown"


def checkout_problem() -> str | None:
    """Why this checkout may not run the read: it must be committed and on origin/main."""
    if Path(REPO_ROOT).resolve() != Path(__file__).resolve().parents[2]:
        return "goldbot is imported from another checkout"
    try:
        dirty = _git("status", "--porcelain", "--", "goldbot", "config", SCRIPT, "uv.lock", "pyproject.toml")
        merged = _git("merge-base", "--is-ancestor", "HEAD", "origin/main")
    except (OSError, subprocess.SubprocessError):
        return "git is unavailable"
    if dirty.returncode or dirty.stdout.strip():
        return "the code has an uncommitted change"
    return None if merged.returncode == 0 else "HEAD is not on origin/main"


@contextlib.contextmanager
def quiet() -> Iterator[None]:
    """No log record and no warning gets out: either may quote a stored value."""
    was = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield
    finally:
        logging.disable(was)


@contextlib.contextmanager
def opened(state_dir: Path, data_root: Path, *, expect: str | None = None
           ) -> Iterator[tuple[Database, pd.DataFrame, dict[str, str]]]:
    """Private copies of the inputs and their hashes, deleted on exit."""
    files = input_files(state_dir, data_root)
    sums = hashes(files)
    if expect is not None and combined(sums) != expect:
        raise Refused("the inputs are not the ones --inputs-sha256 names")
    with tempfile.TemporaryDirectory(prefix="cohort-read-") as tmp:
        db, legs = copy_inputs(files, Path(tmp))
        if hashes(files) != sums:
            raise Refused("an input changed while it was copied")
        # every stored row, before the window drops the early ones: a filtered frame could never show a sealed row
        holdout_guard.refuse(legs["ts_utc"], what="exit legs")
        with db.connection() as conn:
            sent = [int(ns) for (ns,) in conn.execute("SELECT ts_ns FROM exploration_trades")]
        holdout_guard.refuse(pd.DatetimeIndex(pd.to_datetime(sent, unit="ns", utc=True)), what="trades")
        yield db, legs[legs["ts_utc"] >= SINCE].reset_index(drop=True), sums


def rendered(db: Database, legs: pd.DataFrame, sums: Mapping[str, str]) -> tuple[str, str]:
    """The read itself: the report's markdown and JSON, in memory."""
    rep = report(measure(db, legs, keep_values=True), stops=stops_trusted(db), sums=sums, commit=git_commit())
    return render_report(rep), json.dumps(rep, indent=1, allow_nan=False) + "\n"


def read_path_error(db: Database, legs: pd.DataFrame, sums: Mapping[str, str]) -> str | None:
    """Run the read path and throw its result away: None when it works, else the error's type name. Whatever it
    prints is dropped too."""
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            rendered(db, legs, sums)
        except Exception as exc:                 # noqa: BLE001 - its message may quote a stored value
            return type(exc).__name__
    return None


def run_counts(state_dir: Path, data_root: Path) -> int:
    """Counts mode: nothing is logged or warned, and an error shows its type (or a fixed refusal), never a value."""
    try:
        with quiet(), opened(state_dir, data_root) as (db, legs, sums):
            m = measure(db, legs, keep_values=False)
            text = render_counts(counts_tree(m, sums=sums, commit=git_commit()))
            error = read_path_error(db, legs, sums)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:                     # noqa: BLE001 - its message may quote a stored value
        print(f"failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(text)
    print("read path ok" if error is None else f"read path failed: {error}")
    return 0 if error is None else 2


def write_report(md: Path, js: Path, *, text: str, data: str) -> None:
    """Both files staged first, then put in place whole, the markdown last: it alone marks the read as done, so a crash
    at any point leaves nothing that blocks a rerun. A failed write leaves neither."""
    md.parent.mkdir(parents=True, exist_ok=True)
    staged = [(p.with_name(f".{p.name}.tmp"), p, body) for p, body in ((js, data), (md, text))]
    try:
        for tmp, _, body in staged:
            tmp.write_text(body)
        for tmp, p, _ in staged:
            os.replace(tmp, p)
    except Exception:
        if not md.exists():
            js.unlink(missing_ok=True)
        raise
    finally:
        for tmp, _, _ in staged:
            tmp.unlink(missing_ok=True)


def run_read(state_dir: Path, data_root: Path, *, out_dir: Path, inputs_sha256: str, now: pd.Timestamp) -> int:
    md, js = REPORT_DIR / "cohort-execution-read.md", REPORT_DIR / "cohort-execution-read.json"
    try:
        if now >= UNTIL:
            raise Refused("the read was due by 2027-01-15: it is recorded as not read, with no extension")
        if out_dir.resolve() != REPORT_DIR.resolve():
            raise Refused("--out must be docs/research of this checkout: the read is done once")
        if (why := checkout_problem()) is not None:
            raise Refused(why)
        if md.exists():
            raise Refused("the report exists: the read is done once")
        with quiet(), opened(state_dir, data_root, expect=inputs_sha256) as (db, legs, sums):
            text, data = rendered(db, legs, sums)
        write_report(md, js, text=text, data=data)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:                     # noqa: BLE001 - its message may quote a stored value
        print(f"failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(f"wrote {md.name} and {js.name}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The icm-probe cohort's execution-cost read")
    ap.add_argument("--state-dir", type=Path, required=True, help="the folder holding aux.db (a settled snapshot)")
    ap.add_argument("--data-root", type=Path, required=True, help="the store root holding exit_fills")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--counts-only", action="store_true", help="row counts only (the default)")
    mode.add_argument("--read", action="store_true", help="the read itself: once, after approval")
    ap.add_argument("--inputs-sha256", help="with --read: inputs_sha256 as the counts printed it")
    ap.add_argument("--out", type=Path, help="with --read: docs/research of this checkout")
    a = ap.parse_args(argv)
    if not a.read:
        if a.inputs_sha256 or a.out:
            ap.error("--inputs-sha256 and --out go with --read")
        return run_counts(a.state_dir, a.data_root)
    if not a.inputs_sha256 or not a.out:
        ap.error("--read needs --inputs-sha256 and --out")
    return run_read(a.state_dir, a.data_root, out_dir=a.out, inputs_sha256=a.inputs_sha256,
                    now=pd.Timestamp.now("UTC"))


if __name__ == "__main__":
    raise SystemExit(main())
