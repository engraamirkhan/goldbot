"""scripts/research/geo_v1_train.py (geo-v1 slice S4): the history-read runner refuses unless K is booked with this
checkout's spec_sha and loop_sha, is a dry run by default, and on --apply books the read once, runs it and writes the
completion row the serving gate and the weekly refit read. The read itself is stubbed; synthetic rows only."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_train as GT
from goldbot.research import geo_v1 as G
from goldbot.research import windows as WN
from tests.test_geo_train import _history

_spec = importlib.util.spec_from_file_location("geo_v1_train", Path(__file__).resolve().parents[1] / "scripts"
                                               / "research" / "geo_v1_train.py")
assert _spec is not None and _spec.loader is not None
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


class _Read:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    def model_dump_json(self) -> str:
        return json.dumps({"verdict": self.verdict})

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return {"verdict": self.verdict}


def _stub(verdict: str = "PASS") -> Any:
    calls: list[dict[str, Any]] = []

    def read(rows: pd.DataFrame, spec: Any, **kw: Any) -> tuple[Any, Any]:
        WN.require_booked_read(kw["ledger"], G.FAMILY, kw["booked_read"])          # booked before the read
        calls.append(kw)
        return _Read(verdict), _Read("leak-ok")
    read.calls = calls  # type: ignore[attr-defined]
    return read


ENTRY = "w2-mid-open-v2: test"
TIERS_SHA = "t" * 64


def _market_sha(rows: pd.DataFrame) -> str:
    return hashlib.sha256(json.dumps(list(G.market_columns(rows))).encode()).hexdigest()


def _setup(tmp_path: Path, *, loop: str | None = None, rows: pd.DataFrame | None = None,
           k_over: dict[str, Any] | None = None, manifest: dict[str, Any] | None = None,
           write_manifest: bool = True) -> tuple[list[str], Path]:
    """Rows written as the builder writes them (parquet + `<rows>.json` manifest) and a K row whose config carries
    spec_sha, loop_sha and the rows' sha256, ENTRY_RULE, tiers sha256 and market tuple sha (quant 2026-12-11)."""
    p = tmp_path / "hist.parquet"
    r = (_history() if rows is None else rows).drop(columns=["family", "decided_ns"], errors="ignore")
    r.to_parquet(p)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    man = {"sha256": sha, "entry_rule": ENTRY, "tiers_sha256": TIERS_SHA, "market_sha256": _market_sha(r),
           **(manifest or {})}
    if write_manifest:
        Path(str(p) + ".json").write_text(json.dumps(man))
    cfg = {"spec": "geo-v1", "spec_sha": G.spec_sha(G.SPEC), "loop_sha": loop or gl.loop_sha(), "rows_sha256": sha,
           "entry_rule": ENTRY, "tiers_sha256": TIERS_SHA, "market_sha256": _market_sha(r), **(k_over or {})}
    reg = tmp_path / "registry.jsonl"
    row = {"trial": 950, "ts": "2026-12-12T00:00:00Z", "config_hash": "kk", "status": "booked", "config": cfg}
    reg.write_text(json.dumps(row) + "\n")
    return ["--rows", str(p), "--registry", str(reg)], tmp_path / WN.READS_LEDGER


def test_the_runner_refuses_without_a_k_row_carrying_both_shas(tmp_path: Path) -> None:
    args, ledger = _setup(tmp_path, loop="0" * 64)
    assert runner.main([*args, "--apply"], history_read=_stub()) == 2
    (tmp_path / "registry.jsonl").write_text("")
    assert runner.main([*args, "--apply"], history_read=_stub()) == 2
    assert not ledger.exists()


def test_rows_outside_learn_are_refused_before_anything_is_booked(tmp_path: Path) -> None:
    rows = _history()
    rows.loc[rows.index[0], "decision_utc"] = pd.Timestamp("2019-03-01", tz="UTC")
    args, ledger = _setup(tmp_path, rows=rows)
    with pytest.raises(Exception, match="learn|2018|seal|confirm"):
        runner.main([*args, "--apply"], history_read=_stub())
    assert not ledger.exists()


def test_the_default_is_a_dry_run_that_books_and_writes_nothing(tmp_path: Path) -> None:
    args, ledger = _setup(tmp_path)
    stub = _stub()
    assert runner.main(args, history_read=stub) == 0
    assert not ledger.exists() and stub.calls == []


def test_apply_books_the_read_once_runs_it_and_writes_the_completion_row(tmp_path: Path) -> None:
    args, ledger = _setup(tmp_path)
    stub = _stub("PASS")
    assert runner.main([*args, "--apply"], history_read=stub) == 0
    assert len(stub.calls) == 1
    regs = GT.read_registry(tmp_path / "registry.jsonl")
    k = GT.booked(regs, ledger)
    assert k is not None and k.read_key == stub.calls[0]["booked_read"]
    assert k.booking["rows_sha256"] and Path(k.booking["rows"]).exists()             # what the nightly loop re-reads
    assert gs.history_read_passed(ledger, read_key=str(k.read_key), spec_sha=k.spec_sha)[0]
    assert GT.history_gate(regs, ledger, k)[1] == "history read: registry verdict is not continue"
    with pytest.raises(WN.AlreadyRead):                                              # read once
        runner.main([*args, "--apply"], history_read=_stub())


def test_apply_books_a_backed_up_sha_named_copy_of_the_rows_by_its_absolute_path(tmp_path: Path) -> None:
    """SRE review 2026-12-11 MEDIUM 3: --rows may name a scratch file; the booking names the copy kept at
    <state>/geo/history-<sha256>.parquet (state/ is backed up), absolute, with the sha the nightly loop re-checks."""
    from goldbot.ops import geo_jobs
    args, ledger = _setup(tmp_path)
    src = Path(args[1])
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    assert runner.main([*args, "--apply"], history_read=_stub("PASS")) == 0
    k = GT.booked(GT.read_registry(tmp_path / "registry.jsonl"), ledger)
    assert k is not None
    copy = geo_jobs.durable_rows_path(ledger.parent, sha)
    assert k.booking["rows"] == str(copy.resolve()) and Path(k.booking["rows"]).is_absolute()
    assert k.booking["rows_sha256"] == sha and hashlib.sha256(copy.read_bytes()).hexdigest() == sha
    assert k.booking["source_rows"] == str(src.resolve())
    src.unlink()
    assert geo_jobs.history_frame(k, ledger.parent) is not None                     # the scratch file gone: still read


@pytest.mark.parametrize("field", ["rows_sha256", "entry_rule", "tiers_sha256", "market_sha256"])
def test_the_k_row_must_carry_the_rows_sha_entry_rule_tiers_sha_and_market_sha(tmp_path: Path, field: str) -> None:
    """Quant 2026-12-11 (card section 1): "Rows file sha256 and ENTRY_RULE are carried in the K row config", with the
    tiers sha256 and the sha of the market tuple. Missing or different: refused, nothing booked."""
    args, ledger = _setup(tmp_path, k_over={field: "x" * 64})
    assert runner.main([*args, "--apply"], history_read=_stub()) == 2
    cfg = json.loads((tmp_path / "registry.jsonl").read_text())
    del cfg["config"][field]
    (tmp_path / "registry.jsonl").write_text(json.dumps(cfg) + "\n")
    assert runner.main([*args, "--apply"], history_read=_stub()) == 2
    assert not ledger.exists()


def test_rows_without_their_builder_manifest_or_with_another_files_manifest_are_refused(tmp_path: Path) -> None:
    args, ledger = _setup(tmp_path, write_manifest=False)
    assert runner.main(args, history_read=_stub()) == 2
    (tmp_path / "b").mkdir()
    args, ledger = _setup(tmp_path / "b", manifest={"sha256": "0" * 64})
    assert runner.main(args, history_read=_stub()) == 2
    assert not ledger.exists()


def test_a_manifest_market_tuple_that_is_not_the_rows_own_is_refused(tmp_path: Path) -> None:
    """The market tuple sha is recomputed from the rows (`geo_v1.market_columns`), never taken on trust."""
    args, _ = _setup(tmp_path, manifest={"market_sha256": "m" * 64}, k_over={"market_sha256": "m" * 64})
    assert runner.main(args, history_read=_stub()) == 2


def test_the_booking_carries_the_entry_rule_tiers_sha_and_market_sha(tmp_path: Path) -> None:
    args, ledger = _setup(tmp_path)
    assert runner.main([*args, "--apply"], history_read=_stub("PASS")) == 0
    k = GT.booked(GT.read_registry(tmp_path / "registry.jsonl"), ledger)
    assert k is not None
    cfg = k.trial["config"]
    for f in ("rows_sha256", "entry_rule", "tiers_sha256", "market_sha256"):
        assert k.booking[f] == cfg[f], f


# ---------------------------------------------------------------------------------------------- the printed read
def test_the_printed_read_labels_the_day_block_bounds_as_r_per_day_not_per_event():
    """Evaluator 2026-12-12: lo95/ub95 are bounds of the mean day sum (R/day), the deltas are per event (R/event);
    the printout says so beside the numbers so a day-sum bound is never read as a per-event one."""
    out = runner.report({"keep_share": 0.2, "delta_vs_g0": -0.341, "lo95_vs_g0": -1.9, "ub95_vs_g0": -1.2}, {})
    assert out["units"]["lo95_vs_g0"] == out["units"]["ub95_vs_g0"] == runner.R_PER_DAY
    assert out["units"]["delta_vs_g0"] == runner.R_PER_EVENT
    assert out["gate"]["lo95_vs_g0"] == -1.9                                  # the numbers themselves unchanged


@pytest.mark.parametrize(("delta", "se", "vacuous"), [(0.0, 0.0, True), (0.0, 0.01, False), (0.002, 0.0, False)])
def test_the_shuffle_delta3_half_is_reported_vacuous_when_nothing_was_kept(delta: float, se: float, vacuous: bool):
    """A shuffled walk-forward that keeps nothing gives Δ3 = 0 with SE 0 on every event: its pass inside ±4 SE tests
    nothing, so the printout says `shuffle_delta3_vacuous` instead of a silent pass."""
    out = runner.report({"keep_share": 0.0}, {"shuffle_delta": delta, "shuffle_se": se, "shuffle_ok": True})
    assert out["leak"]["shuffle_delta3_vacuous"] is vacuous and out["leak"]["shuffle_ok"] is True
