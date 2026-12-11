"""One-off re-snapshot of the old-rule feature snapshots (learning lane 1, quant ruling 2026-12-11). aux migration 57.

Brain 2026-12-11: 730 nominal snapshots decided on/after 2026-11-15 failed the nominal audit (`snapshot_audit.audit`,
quant S5), vantage-demo 645, icm-probe 76, icm-demo 9, every one written before the engine read rule (read_rule NULL).
Each read an unstamped release minute in its last day: a live hole after the account's cut-over that the old rule
filled from the release, a minute the engine never held. The current rule (`feature_snapshots.READ_RULE`) never reads
it, so the same decisions rebuilt under it are auditable. The nightly rows are write-once and stay as written.

Quant conditions (each held by tests/test_resnapshot.py):
1. Point in time by write time, as the nightly job (`feature_snapshots.decision_features` on the versions of
   `minute_versions(legacy_before=None, quarantine="version")`, `engine_read`): a minute is read at a decision only
   when it was in the store by then (its write time, or its nominal close when it carries none: then `pit` nominal and
   the audit decides); a version written after the decision is never read, so a minute revised later is read at the
   version known then, or not at all.
2. Every new row records `read_rule` = READ_RULE, `computed_at_ns` and the rule it supersedes.
3. Rows go to `exploration_feature_resnapshots` only: append-only and write-once (triggers, PRIMARY KEY). Nothing
   here updates or deletes an `exploration_feature_snapshots` row.
4. Readers take a candidate's row by the fixed rule `feature_snapshots.CURRENT_SNAPSHOTS`; the audit reads a
   current-rule row on the minutes that rule reads (`snapshot_audit._engine_view`).
5. A one-off job that runs before any scored read touches its rows: it refuses (ScoredReadBooked) once a scored read
   is recorded at or after the first re-snapshot row's computed_at: an ok self-retrain run (it fits and judges on
   snapshot rows) or a geo-v1 fine-tune or refit artifact (GEO_TABLE; drift's reference bins, which read
   CURRENT_SNAPSHOTS, decide whether the fine-tune is skipped). Before that, a re-run only adds the candidates still
   missing.
Quant review of fc35fd04, rule 1: a minute without a write time is read only when its nominal close is before
STAMPS_FROM (2026-11-13: every writer stamps after it, so an unstamped minute there is the old rule's live hole);
`unstamped_cut` drops the others before the frame is built.

Which rows: a gold candidate decided on/after `since` (self_retrain.NOMINAL_FROM) with an ok nightly row whose
read_rule is NULL or older than READ_RULE, in `excluded` (the old-rule audit's excluded ids, computed by the caller
on the same store), and without a re-snapshot row. A row the audit passed is never rebuilt (its admission stands).
`scripts/research/resnapshot_old_rule.py` runs it (dry run by default).
"""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any

import pandas as pd

from goldbot.data import holdout_guard
from goldbot.data.account_bars import minute_versions
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research.feature_snapshots import (
    GOLD,
    MINUTE_NS,
    READ_DAYS,
    READ_RULE,
    RESNAPSHOTS,
    Snapshot,
    _gold,
    decision_features,
    epoch_feeds,
    live_cutover,
    store_vector,
)
from goldbot.research.snapshot_audit import STAMPS_FROM

log = logging.getLogger("goldbot.resnapshot")

SINCE = pd.Timestamp("2026-11-15", tz="UTC")       # self_retrain.NOMINAL_FROM: an earlier row is never admitted
# geo-v1 S2's artifact table (feat/geo-v1-s2-loop-1211 goldbot/research/geo_store.py, aux 56), read by name only: this
# module never imports it, and a store without the table has no artifact
GEO_TABLE, GEO_TIME, GEO_KINDS = "geo_models", "written_ns", ("finetune", "refit")


class ScoredReadBooked(RuntimeError):
    """A scored read (an ok self-retrain run, or a geo-v1 fine-tune or refit) is recorded at or after the first
    re-snapshot row: it may have read the rows, so the one-off job is closed (quant condition 5)."""


def scored_reads_after_first_row(db: Database) -> list[str]:
    """The scored reads recorded at or after the first re-snapshot row's computed_at, oldest first: "self_retrain:<run
    id>" per ok self-retrain run, "geo:<kind>:<model_sha>" per geo-v1 fine-tune or refit artifact (GEO_TABLE, when the
    table exists); [] while the re-snapshot table is empty."""
    with db.connection() as conn:
        first = conn.execute(f"SELECT MIN(computed_at_ns) FROM {RESNAPSHOTS}").fetchone()[0]
        if first is None:
            return []
        found = [(int(t), f"self_retrain:{r}") for r, t in conn.execute(
            "SELECT run_id, run_ns FROM self_retrain_runs WHERE status = 'ok' AND run_ns >= ?", (int(first),))]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (GEO_TABLE,)).fetchone():
            found += [(int(t), f"geo:{k}:{m}") for m, k, t in conn.execute(
                f"SELECT model_sha, kind, {GEO_TIME} FROM {GEO_TABLE} WHERE {GEO_TIME} >= ? AND kind IN "
                f"({', '.join('?' * len(GEO_KINDS))})", (int(first), *GEO_KINDS))]
    return [name for _, name in sorted(found)]


def guard(db: Database) -> None:
    """Raise ScoredReadBooked when `scored_reads_after_first_row` finds any."""
    if reads := scored_reads_after_first_row(db):
        raise ScoredReadBooked(f"{len(reads)} scored read(s) at or after the first re-snapshot row ({reads[0]} "
                               "first): the re-snapshot is closed")


def affected(db: Database, excluded: Collection[str], *, since: pd.Timestamp = SINCE) -> pd.DataFrame:
    """The candidates to rebuild (module docstring): candidate_id, account_id, tf, decision_ns, read_rule (of the
    nightly row, None for NULL)."""
    ids = {str(c) for c in excluded}
    with db.connection() as conn:
        df = pd.read_sql_query(
            "SELECT o.candidate_id, o.account_id, o.arm_id, o.tf, o.decision_ns, s.read_rule "
            "FROM exploration_feature_snapshots s JOIN exploration_obs o ON o.candidate_id = s.candidate_id "
            f"LEFT JOIN {RESNAPSHOTS} r ON r.candidate_id = s.candidate_id "
            "WHERE s.status = 'ok' AND s.decision_ns >= ? AND (s.read_rule IS NULL OR s.read_rule != ?) "
            "AND r.candidate_id IS NULL ORDER BY o.decision_ns DESC",
            conn, params=(int(pd.Timestamp(since).tz_convert("UTC").value), READ_RULE))
    df = df[df["candidate_id"].astype(str).isin(ids)].reset_index(drop=True)
    return _gold(df, None) if len(df) else df


def _counts(df: pd.DataFrame) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    rules = df["read_rule"].fillna("NULL").astype(str)
    for acc, rule in zip(df["account_id"].astype(str), rules, strict=True):
        out.setdefault(acc, {})[rule] = out.get(acc, {}).get(rule, 0) + 1
    return out


def _write(db: Database, rows: list[tuple[str, str, Snapshot | None, int, str | None, str | None]],
           as_of: pd.Timestamp, computed_at: int) -> int:
    """(candidate_id, status, snapshot, decision_ns, detail, replaced rule) -> one write-once row each."""
    written = 0
    with db.write() as conn:
        for cid, status, snap, dec_ns, detail, replaced in rows:
            sha = avail = pit = nominal = None
            if snap is not None:
                sha = store_vector(conn, snap)
                avail = int(epoch_ns(pd.DatetimeIndex([snap.available_utc_max]))[0])
                pit, nominal = snap.pit, snap.nominal_minutes
            cur = conn.execute(
                f"INSERT OR IGNORE INTO {RESNAPSHOTS} (candidate_id, status, vector_sha256, decision_ns, "
                "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, detail, read_rule, replaced_read_rule, "
                "computed_at_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, status, sha, dec_ns, avail, int(as_of.value), pit, nominal, detail, READ_RULE, replaced,
                 computed_at))
            written += cur.rowcount
    return written


def unstamped_cut(versions: pd.DataFrame, stamps_from: pd.Timestamp = STAMPS_FROM) -> pd.DataFrame:
    """`versions` without any unstamped version (`written` false) whose nominal close (ts_utc + 1 minute) is at or
    after `stamps_from` (quant review of fc35fd04, rule 1)."""
    if versions.empty:
        return versions
    close = pd.to_datetime(versions["ts_utc"], utc=True) + pd.Timedelta(minutes=1)
    keep = versions["written"].astype(bool).to_numpy() | (close < pd.Timestamp(stamps_from)).to_numpy()
    return versions[keep].reset_index(drop=True)


def resnapshot_old_rule(db: Database, store: Any, *, broker_of: Mapping[str, str], symbol_of: Mapping[str, str],
                        as_of: pd.Timestamp, excluded: Collection[str], since: pd.Timestamp = SINCE,
                        apply: bool = True, computed_at: pd.Timestamp | None = None,
                        stamps_from: pd.Timestamp = STAMPS_FROM) -> dict[str, Any]:
    """Rebuild the `affected` candidates under READ_RULE from the store's minutes visible by `as_of`, one write-once
    row each (`apply`; a dry run only counts). Refuses first (`guard`). Report: affected {account: {rule: n}}, written,
    decisions, status counts, accounts skipped (unknown or no bars)."""
    guard(db)
    as_of = pd.Timestamp(as_of).tz_convert("UTC")
    stamp = int(pd.Timestamp.now(tz="UTC").value if computed_at is None else pd.Timestamp(computed_at).value)
    todo = affected(db, excluded, since=since)
    out: dict[str, Any] = {"affected": _counts(todo) if len(todo) else {}, "written": 0, "decisions": 0,
                           "status": {}, "skipped": {}, "applied": apply}
    if todo.empty or not apply:
        return out
    status: dict[str, int] = {}
    for key, part in todo.groupby("account_id", sort=True):
        account = str(key)
        if account not in broker_of:
            out["skipped"][account] = "unknown_account"
            continue
        first = pd.Timestamp(int(part["decision_ns"].min()), tz="UTC")
        last = pd.Timestamp(int(part["decision_ns"].max()), tz="UTC")
        symbol = symbol_of.get(account, GOLD)
        # the nightly job's read (feature_snapshots.snapshot_pending), so the row is the current rule's row
        minutes = minute_versions(store, account_id=account, broker=broker_of[account], symbol=symbol,
                                  start=first - pd.Timedelta(days=READ_DAYS), end=last, as_of=as_of,
                                  legacy_before=None, quarantine="version")
        if minutes.empty:
            out["skipped"][account] = "no_bars"
            continue
        cutover = live_cutover(minutes)          # as the nightly job; the cut below drops unstamped minutes only
        minutes = unstamped_cut(minutes, stamps_from)
        ranks, _ = epoch_feeds(store, account, broker_of[account], symbol)
        part = part.assign(_bar=part["decision_ns"].astype("int64") // MINUTE_NS)
        for (tf, _bar), group in part.groupby(["tf", "_bar"], sort=False):
            dec_ns = int(group["decision_ns"].min())        # one snapshot per decision bar, at its earliest decision
            at = pd.Timestamp(dec_ns, tz="UTC")
            snap: Snapshot | None = None
            detail: str | None = None
            try:
                holdout_guard.refuse(pd.DatetimeIndex([at]), what="feature re-snapshot decision")
                snap = decision_features(minutes, str(tf), at, epoch_ranks=ranks, cutover=cutover)
                st = "ok" if snap is not None else "insufficient_bars"
            except Exception as exc:   # noqa: BLE001 - one bar's failure is recorded; the others go on
                log.exception("re-snapshot of %s %s at %s failed", account, tf, at)
                st, detail = "error", type(exc).__name__
            out["decisions"] += 1
            rows = [(str(c), st, snap, int(d), detail, None if pd.isna(r) else str(r))
                    for c, d, r in zip(group["candidate_id"], group["decision_ns"], group["read_rule"], strict=True)]
            status[st] = status.get(st, 0) + len(rows)
            out["written"] += _write(db, rows, as_of, stamp)
    out["status"] = status
    return out


__all__ = ["SINCE", "ScoredReadBooked", "affected", "guard", "resnapshot_old_rule", "scored_reads_after_first_row"]
