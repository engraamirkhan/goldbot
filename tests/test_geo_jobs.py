"""geo-v1 scheduler jobs (goldbot/ops/geo_jobs.py, slice S4): slots after the 23:10 snapshot and self_retrain's Sunday
slot, registration as learning jobs with the standard keys, and nothing runs before K is booked with both shas.
Synthetic state only; no real row is read."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.ops import geo_jobs, jobs, learning_contract
from goldbot.research import geo_train as GT
from goldbot.research.model_registry import ModelRegistry
from goldbot.research.population import Population
from goldbot.research.registry import TrialRegistry

SLOT = pd.Timestamp("2026-12-14 23:50", tz="UTC")


def _ctx(tmp_path: Path, *, aux: bool = True) -> jobs.JobContext:
    if aux:
        Database.open(tmp_path, "aux")
    return jobs.JobContext(settings=load_settings(), store=Store(tmp_path / "data"), state_dir=tmp_path,
                           models=ModelRegistry(tmp_path / "models"), trials=TrialRegistry(tmp_path / "t.jsonl"),
                           accounts=[], population=Population(tmp_path / "population.json"), clock=lambda: SLOT)


def test_no_geo_job_has_a_scheduler_slot_since_the_spec_closed() -> None:
    """geo-v1 closed 2026-12-12 on its history read ABSTAIN (prereg section 5): the three jobs left the scheduler
    settings and JOBS; their code, aux tables and labels stay for audit."""
    s = load_settings().scheduler
    assert not {"geo_label", "geo_finetune", "geo_refit"} & set(type(s).model_fields)
    assert not {"geo_label", "geo_finetune", "geo_refit"} & set(jobs.JOBS)


@pytest.mark.parametrize("name", ["geo_label", "geo_finetune", "geo_refit"])
def test_each_geo_job_stays_judged_as_a_learning_job_of_geo_v1_so_a_reschedule_fails(name: str) -> None:
    job = learning_contract.LEARNING_JOBS[name]
    assert job.spec == "geo-v1" and learning_contract.closed_but_scheduled([name]) == [name]
    out = job.measure({"rows_in": 3, "weights_changed": 1, "published": 1, "not_started": ["x"]})
    assert out.rows == 3 and out.not_started == ("x",)


def test_the_labeller_is_judged_on_rows_alone_and_the_daily_jobs_follow_market_days() -> None:
    lj = learning_contract.LEARNING_JOBS
    out = lj["geo_label"].measure({"rows_in": 5, "weights_changed": 0, "published": 0, "not_started": []})
    assert out.weights is None and out.published is None
    assert lj["geo_label"].market_days and lj["geo_finetune"].market_days and not lj["geo_refit"].market_days


@pytest.mark.parametrize("job", [geo_jobs.geo_finetune, geo_jobs.geo_refit])
def test_nothing_trains_before_k_is_booked_with_both_shas(tmp_path: Path, job) -> None:
    out = job(_ctx(tmp_path), SLOT)
    assert out == {"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": ["k_not_booked"]}


def test_without_aux_db_every_job_says_so(tmp_path: Path) -> None:
    for job in (geo_jobs.geo_label, geo_jobs.geo_finetune, geo_jobs.geo_refit):
        assert job(_ctx(tmp_path, aux=False), SLOT)["not_started"] == ["no_aux_db"]


def test_the_labeller_on_an_empty_day_returns_the_standard_keys_and_trips_nothing(tmp_path: Path) -> None:
    out = geo_jobs.geo_label(_ctx(tmp_path), SLOT)
    assert out["rows_in"] == 0 and out["not_started"] == [] and out["kill"]["tripped"] == []
    assert {"rows_in", "weights_changed", "published", "not_started"} <= set(out)


def _booked(tmp_path: Path, rows_path: Path | None, sha: str | None) -> GT.Booked:
    ref = {"read_key": "r" * 64} | ({"rows": str(rows_path), "rows_sha256": sha} if rows_path else {})
    return GT.Booked(trial={}, k_refs="1", spec_sha="s", loop_sha="l", read_key="r" * 64, booking=ref)


def test_the_history_rows_are_read_only_when_their_bytes_are_the_booked_ones(tmp_path: Path) -> None:
    from tests.test_geo_train import _history
    rows = _history().drop(columns=["family", "decided_ns"])
    p = tmp_path / "hist.parquet"
    rows.to_parquet(p)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    got = geo_jobs.history_frame(_booked(tmp_path, p, sha))
    assert got is not None
    hist, probe = got
    assert len(hist) == len(rows) and {"family", "decided_ns"} <= set(hist.columns) and 0 < len(probe) <= len(hist)
    assert geo_jobs.history_frame(_booked(tmp_path, p, "0" * 64)) is None          # altered since the booking
    assert geo_jobs.history_frame(_booked(tmp_path, None, None)) is None            # never recorded


def test_the_history_rows_fall_back_to_the_backed_up_sha_named_copy_only_when_its_bytes_are_the_booked_ones(
        tmp_path: Path) -> None:
    """SRE review 2026-12-11 MEDIUM 3: the runner keeps a copy at state/geo/history-<sha256>.parquet (backed up with
    state/); the booked path gone (a scratch dir cleaned, a restore onto a new host), the loop reads the copy, its sha
    re-checked."""
    from tests.test_geo_train import _history
    rows = _history().drop(columns=["family", "decided_ns"])
    src = tmp_path / "scratch" / "hist.parquet"
    src.parent.mkdir()
    rows.to_parquet(src)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    copy = geo_jobs.durable_rows_path(tmp_path, sha)
    assert copy == tmp_path / "geo" / f"history-{sha}.parquet"
    copy.parent.mkdir()
    copy.write_bytes(src.read_bytes())
    src.unlink()
    got = geo_jobs.history_frame(_booked(tmp_path, src, sha), tmp_path)
    assert got is not None and len(got[0]) == len(rows)
    assert geo_jobs.history_frame(_booked(tmp_path, src, sha)) is None             # no state dir: no fallback
    copy.write_bytes(copy.read_bytes() + b"x")                                     # the copy altered
    assert geo_jobs.history_frame(_booked(tmp_path, src, sha), tmp_path) is None


def test_the_refit_holds_until_the_history_read_passed(tmp_path: Path) -> None:
    import json
    ctx = _ctx(tmp_path)
    row = {"trial": 1, "ts": "2026-12-12T00:00:00Z", "config_hash": "kk", "status": "booked",
           "config": {"spec": "geo-v1", "spec_sha": "s" * 64, "loop_sha": "l" * 64}}
    Path(ctx.trials.path).write_text(json.dumps(row) + "\n")
    out = geo_jobs.geo_refit(ctx, SLOT)
    assert out["published"] == 0
    assert out["not_started"] == ["history_not_passed:not_booked_in_ledger"]   # a gated wait, by exact name


@pytest.mark.parametrize(("why", "reason"), [
    ("history read: no completion row", "history_not_passed:no_completion_row"),
    ("history read: no completion row for read_key 'r'", "history_not_passed:no_completion_row"),
    ("history read: not booked in the read-once ledger", "history_not_passed:not_booked_in_ledger"),
    ("history read: ledger unreadable (OSError)", "history_not_passed:history read: ledger unreadable (OSError)"),
    ("history read: verdict FAIL", "history_not_passed:history read: verdict FAIL"),
])
def test_the_refit_names_the_two_waits_exactly_and_passes_every_other_reason_through(why, reason):
    assert geo_jobs.history_reason(why) == reason


# ---------------------------------------------------------------------------------------------- the shadow bootstrap
def _shadow_ptr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from goldbot.research import geo_store as gs
    ptr = gs.Pointer(model_sha="s" * 64, seq=1, action="shadow", weekly_only=False, state="shadow", written_ns=7)
    monkeypatch.setattr(geo_jobs, "_booked", lambda ctx: ([], _booked(tmp_path, None, None)))
    monkeypatch.setattr(geo_jobs.gs, "serving", lambda db: ptr)


def test_the_labeller_gives_a_shadow_its_look_on_its_own_decisions_after_its_shadow_row_and_no_revert(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quant ruling 2026-12-11: geo_label runs shadow_check after the kill rule; the read is the shadow sha's own
    decisions after its shadow row, all of them (no day cap); rollback_check never runs on a shadow."""
    from goldbot.research import geo_loop as gl
    _shadow_ptr(monkeypatch, tmp_path)
    seen: dict[str, Any] = {}

    class _T:
        market_columns = ("x0",)

    def read(dec: Any, **k: Any) -> None:
        seen["read"] = k

    def look(db: Any, r: Any, **k: Any) -> gl.GeoRun:
        seen["look"] = k
        return gl.GeoRun(job="geo_shadow_check", status="ok")

    def no_revert(*a: Any, **k: Any) -> gl.GeoRun:
        raise AssertionError("a shadow has no revert")

    monkeypatch.setattr(geo_jobs.gs, "load", lambda db, sha: object())
    monkeypatch.setattr(geo_jobs.GT.V1Trainer, "from_model", lambda *a, **k: _T())
    monkeypatch.setattr(geo_jobs.D, "prequential", read)
    monkeypatch.setattr(gl, "shadow_check", look)
    monkeypatch.setattr(gl, "rollback_check", no_revert)
    out = geo_jobs.geo_label(_ctx(tmp_path), SLOT)
    assert seen["read"] == {"shas": {"s" * 64}, "since_ns": 7, "days": None, "now": SLOT, "market": ("x0",)}
    assert "look" in seen and out["shadow_check"]["status"] == "ok" and out["not_started"] == ["shadow:no_decisions"]   # a 1970 shadow with none: stalled


def test_the_fine_tune_job_never_touches_a_shadow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _shadow_ptr(monkeypatch, tmp_path)
    out = geo_jobs.geo_finetune(_ctx(tmp_path), SLOT)
    assert out["not_started"] == ["shadow_pointer"] and out["published"] == 0
