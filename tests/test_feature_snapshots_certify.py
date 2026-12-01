"""BACKLOG 289, quant-signed fix (a), "certify only, never swap" (goldbot/data/account_bars.certified_written,
goldbot/research/feature_snapshots.decision_features; card prereg-2026-11-29-sr-v4-history-replay-filters.md rev 9
implementation note 3). A minute the snapshot reads without its own write time counts as written when a copy in a
lower-precedence feed was written by the decision and is bit-equal on every column the features read. The minutes
read (`as_of_minutes`) and the vector never change; only `nominal_minutes` and `pit` do."""
from __future__ import annotations

import math
from typing import Any

import pandas as pd
import pytest

from goldbot.data.account_bars import CERTIFY_COLUMNS, as_of_minutes, certified_written, minute_versions
from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.research import exploration_data as ex
from goldbot.research import feature_snapshots as fs
from tests.test_feature_snapshots import DECISIONS, _minutes

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")
AT = DECISIONS[0]
CUT = AT - pd.Timedelta(days=2)                  # the engine's own minutes are stamped from here on
COPIED = CUT + pd.Timedelta(minutes=5)           # when the broker M1 copies of the older minutes were written
SLOT = AT + pd.Timedelta(days=3)
ACC: dict[str, Any] = {"broker_of": {"icm-probe": "icm"}, "symbol_of": {"icm-probe": "XAUUSD"}}


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return _minutes().drop(columns=["visible_at"])


def _store(tmp_path, minutes: pd.DataFrame, copies: pd.DataFrame | None = None) -> Store:
    """rank 0 (bars_1m_live, the broker's legacy key): minutes before CUT carry no write time, later ones are stamped
    live; rank 1 (bars_1m_broker): `copies` (default: every minute before CUT, bit-equal, written at COPIED)."""
    store = Store(tmp_path / "data")
    old, new = minutes[minutes["ts_utc"] < CUT], minutes[minutes["ts_utc"] >= CUT]
    store.append("bars_1m_live", old, source="icm", symbol="XAUUSD")
    store.append("bars_1m_live", new.assign(available_utc=new["ts_utc"] + pd.Timedelta(minutes=1, seconds=1)),
                 source="icm", symbol="XAUUSD")
    if copies is None:
        copies = old.assign(available_utc=COPIED)
    store.append("bars_1m_broker", copies, source="icm-probe", symbol="XAUUSD")
    return store


def _versions(store: Store) -> pd.DataFrame:
    return minute_versions(store, account_id="icm-probe", broker="icm", symbol="XAUUSD",
                           start=AT - pd.Timedelta(days=100), end=AT, as_of=SLOT, legacy_before=None)


def _rank0_only(store: Store) -> fs.Snapshot | None:
    """The snapshot as it was before fix (a) could certify anything: the same rank-0 minutes, no lower copy."""
    v = _versions(store)
    return fs.decision_features(v[v["rank"] == 0].reset_index(drop=True), "1h", AT)


def _cand(db: Database, cid: str) -> None:
    ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id="I1", family="box",
                        style="intraday", tf="1h", side=1, decision_utc=AT, stop_dist=2.0, target_dist=2.0,
                        max_hold_s=3600, taken=False, mu=0.0, branch="blocked", u=0.9, blocked_reason="cap")


def test_unstamped_minutes_with_stamped_bit_equal_lower_copies_certify_written_and_the_vector_is_unchanged(
        tmp_path, minutes):
    store = _store(tmp_path, minutes)
    base = _rank0_only(store)
    assert base is not None and base.pit == "nominal" and base.nominal_minutes > 0
    snap = fs.decision_features(_versions(store), "1h", AT)
    assert snap is not None and snap.pit == "written" and snap.nominal_minutes == 0
    assert snap.features == base.features and fs.vector_sha256(snap) == fs.vector_sha256(base)
    assert snap.available_utc_max == base.available_utc_max
    db = Database.open(tmp_path, "aux")                       # and through the nightly job
    _cand(db, "c")
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert fs.snapshot_pit(db, "c") == ("written", 0)


def test_one_ulp_off_on_any_column_leaves_that_minute_nominal(tmp_path, minutes):
    old = minutes[minutes["ts_utc"] < CUT].assign(available_utc=COPIED).reset_index(drop=True)
    for col in CERTIFY_COLUMNS:                               # one minute per column, each off by one ulp
        i = CERTIFY_COLUMNS.index(col) * 7 + len(old) - 200
        old.loc[i, col] = math.nextafter(float(old.loc[i, col]), math.inf)
    snap = fs.decision_features(_versions(_store(tmp_path, minutes, old)), "1h", AT)
    assert snap is not None and snap.pit == "nominal" and snap.nominal_minutes == len(CERTIFY_COLUMNS)


def test_a_lower_copy_written_after_the_decision_leaves_the_minute_nominal(tmp_path, minutes):
    old = minutes[minutes["ts_utc"] < CUT].assign(available_utc=COPIED).reset_index(drop=True)
    old["available_utc"] = old["available_utc"].astype("datetime64[ns, UTC]")
    old.loc[len(old) - 10, "available_utc"] = AT + pd.Timedelta(1, "us")         # one us late (the store keeps us)
    old.loc[len(old) - 20, "available_utc"] = AT                                  # at the decision: counts
    snap = fs.decision_features(_versions(_store(tmp_path, minutes, old)), "1h", AT)
    assert snap is not None and snap.nominal_minutes == 1


def test_certify_compares_write_times_in_ns_and_needs_a_strictly_lower_feed() -> None:
    row = {c: 2000.25 for c in CERTIFY_COLUMNS}
    ts = AT - pd.Timedelta(hours=1)

    def version(rank: int, written_at: pd.Timestamp | None) -> dict[str, object]:
        return {"ts_utc": ts, **row, "rank": rank, "written": written_at is not None,
                "written_at": written_at if written_at is not None else pd.NaT, "visible_at": ts + pd.Timedelta(minutes=1)}
    late = pd.Timestamp(AT.value + 1, tz="UTC")                                   # one ns after the decision
    for copy_rank, written_at, want in ((1, late, False), (1, AT, True), (0, AT, False), (3, AT, True)):
        v = pd.DataFrame([version(0, None), version(copy_rank, written_at)])
        v["written_at"] = pd.to_datetime(v["written_at"], utc=True).astype("datetime64[ns, UTC]")
        seen = v.iloc[[0]].reset_index(drop=True)
        assert certified_written(v, seen, AT).tolist() == [want], (copy_rank, written_at)


def test_an_unstamped_lower_copy_certifies_nothing(tmp_path, minutes):
    old = minutes[minutes["ts_utc"] < CUT]
    snap = fs.decision_features(_versions(_store(tmp_path, minutes, old)), "1h", AT)
    assert snap is not None and snap.nominal_minutes == len(old[old["ts_utc"] >= AT - pd.Timedelta(
        minutes=fs.ENGINE_MINUTES)])


def test_certify_never_swaps_as_of_minutes_and_the_vector_stay_byte_identical(tmp_path, minutes):
    store = _store(tmp_path, minutes)
    v = _versions(store)
    before = as_of_minutes(v, AT)
    frozen = v.copy(deep=True)
    flags = certified_written(v, before, AT)
    assert flags.all() and not before["written"].astype(bool).all()             # it certified what was unstamped
    after = as_of_minutes(v, AT)
    pd.testing.assert_frame_equal(after, before, check_exact=True)
    pd.testing.assert_frame_equal(v, frozen, check_exact=True)                   # the versions are not touched
    assert (after["rank"] == 0).all()                                            # read from rank 0: never swapped
    snap, base = fs.decision_features(v, "1h", AT), _rank0_only(store)
    assert snap is not None and base is not None
    assert [(k, repr(x)) for k, x in snap.features.items()] == [(k, repr(x)) for k, x in base.features.items()]
