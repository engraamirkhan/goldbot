"""scripts/research/geo_bench.py (SRE review 2026-12-11 MEDIUM 4): the benchmark's phases run end to end on tiny
synthetic data, so the script cannot rot between the runs that measure the brain-sized case."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("geo_bench", Path(__file__).resolve().parents[1] / "scripts"
                                               / "research" / "geo_bench.py")
assert _spec is not None and _spec.loader is not None
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_the_label_phase_labels_every_synthetic_candidate():
    got = bench.phase_label(20, 2_000, seed=1)
    assert got["labelled"] == 20 and got["no_path"] == 0 and got["wall_s"] >= 0


def test_the_refit_phase_fits_every_head_and_holds_without_a_booked_gate():
    got = bench.phase_refit(60, 40, seed=1)
    assert got["history_rows"] == 320 and got["trees"] > 0 and got["status"] == "WARN"
