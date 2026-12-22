"""P9-RECLAIM-EXPECTED, the scheduler side: a demo account marked reclaimed (goldbot/ops/reclaim.py) has no box, so the
read-only bridge jobs (feed_reconcile, broker_ledger, tick_record) report it skipped instead of failing every run, and
the broker M1 capture guard WARNs instead of FAILing when its reference account is the reclaimed one.

Incident 2026-12-22: after all three MT5 boxes were reclaimed (2026-12-21) health read 0 FAIL at 16:27, then the daily
bridge jobs ran against the gone boxes and health showed 5 FAILs (job:broker_ledger, job:feed_reconcile,
job:tick_record_winter, feedback_loop, learning:broker_m1_capture) that no one on the brain can act on.
A real-money account is never skipped: its failure stays loud (security S1 of the reclaim review).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.ops import reclaim
from goldbot.ops.checks import capture
from goldbot.ops.jobs import broker_ledger, feed_reconcile, tick_record
from tests.test_reclaim import _ctx as _health_ctx
from tests.test_tick_recorder import ACC, NOW
from tests.test_tick_recorder import _job_ctx as _tick_ctx


def _boom(acc: Any) -> Any:
    raise ConnectionError("bridge deals_since: ConnectionError")


@pytest.mark.parametrize("job", [broker_ledger, feed_reconcile, tick_record])
def test_a_reclaimed_demo_account_is_skipped_by_the_bridge_jobs_not_failed(tmp_path: Path, job: Any) -> None:
    reclaim.mark(tmp_path, ACC.account_id, "provider-stopped", now=NOW)
    out = job(_tick_ctx(tmp_path, _boom), NOW)
    assert "reclaimed" in out[ACC.account_id]["skipped"]


@pytest.mark.parametrize("job", [broker_ledger, feed_reconcile, tick_record])
def test_an_unmarked_unreachable_account_still_fails_the_job(tmp_path: Path, job: Any) -> None:
    with pytest.raises(RuntimeError, match="icm-demo: ConnectionError"):
        job(_tick_ctx(tmp_path, _boom), NOW)


@pytest.mark.parametrize("job", [broker_ledger, feed_reconcile, tick_record])
def test_a_reclaimed_real_money_account_is_never_skipped(tmp_path: Path, job: Any) -> None:
    reclaim.mark(tmp_path, ACC.account_id, "provider-stopped", now=NOW)
    ctx = _tick_ctx(tmp_path, _boom)
    ctx.accounts = [ACC.model_copy(update={"mode": "live"})]
    with pytest.raises(RuntimeError, match="icm-demo: ConnectionError"):
        job(ctx, NOW)


def test_a_marked_account_whose_bridge_answers_is_read_as_usual(tmp_path: Path) -> None:
    from tests.test_broker_ledger import FakeBroker
    reclaim.mark(tmp_path, ACC.account_id, "provider-stopped", now=NOW)
    out = broker_ledger(_tick_ctx(tmp_path, lambda acc: FakeBroker(1000.0, [])), NOW)
    assert "skipped" not in out[ACC.account_id] and out[ACC.account_id]["status"] == "ok"


def test_a_reclaimed_account_beside_a_live_box_leaves_the_other_one_read(tmp_path: Path) -> None:
    from tests.test_broker_ledger import FakeBroker
    other = ACC.model_copy(update={"account_id": "icm-probe"})
    reclaim.mark(tmp_path, ACC.account_id, "provider-stopped", now=NOW)
    ctx = _tick_ctx(tmp_path, lambda acc: _boom(acc) if acc.account_id == ACC.account_id else FakeBroker(1000.0, []))
    ctx.accounts = [ACC, other]
    out = broker_ledger(ctx, NOW)
    assert "reclaimed" in out[ACC.account_id]["skipped"] and out["icm-probe"]["status"] == "ok"


def test_a_torn_marker_file_skips_nothing(tmp_path: Path) -> None:
    (tmp_path / reclaim.RECLAIM_FILE).write_bytes(b"not a database")
    with pytest.raises(RuntimeError, match="icm-demo: ConnectionError"):
        broker_ledger(_tick_ctx(tmp_path, _boom), NOW)


# Wednesday 2026-10-07 23:55 UTC: Tuesday's/Wednesday's session is due and the store holds no broker M1 at all
DUE = pd.Timestamp("2026-10-07 23:55", tz="UTC")


def _capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, down: set[str], marked: bool) -> Any:
    capture._CACHE.clear()
    monkeypatch.setattr(capture.BC, "read_capture",
                        lambda *a, **k: pd.DataFrame({"ts_utc": pd.to_datetime([], utc=True)}))
    if marked:
        reclaim.mark(tmp_path, "icm-demo", "provider-stopped", now=DUE)
    ctx = _health_ctx(tmp_path, down=down, now=DUE)
    return capture.check_broker_m1_capture(ctx)


def test_a_missed_capture_on_a_live_reference_box_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _capture(tmp_path, monkeypatch, down=set(), marked=False).status == "fail"


def test_a_missed_capture_on_a_reclaimed_reference_account_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c = _capture(tmp_path, monkeypatch, down={"icm-demo"}, marked=True)
    assert c.status == "warn" and "reclaimed" in c.reason


def test_a_marker_on_a_reference_bridge_that_answers_does_not_hide_the_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _capture(tmp_path, monkeypatch, down=set(), marked=True).status == "fail"
