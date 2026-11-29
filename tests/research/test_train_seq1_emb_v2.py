"""scripts/research/train_seq1_emb_v2.py: the ADR 0113 C1 guards (threads, ci_local, --record, the disk floor) and
sealed years refused before anything runs."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("train_seq1_emb_v2", ROOT / "scripts/research/train_seq1_emb_v2.py")
assert _spec is not None and _spec.loader is not None
R = importlib.util.module_from_spec(_spec)
sys.modules["train_seq1_emb_v2"] = R
_spec.loader.exec_module(R)


@pytest.fixture(autouse=True)
def _restore_thread_env(monkeypatch):
    for v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):          # main() sets them; restored after each test
        monkeypatch.setenv(v, "1")


def test_ci_local_is_detected_as_a_program_not_as_a_mention():
    assert R.ci_local_running(["bash scripts/ci_local.sh --full", "python x.py"])
    assert R.ci_local_running(["/Users/x/goldbot/scripts/ci_local.sh"])
    for wrapped in ("bash -e scripts/ci_local.sh", "/usr/bin/env bash scripts/ci_local.sh",
                    "caffeinate -i bash scripts/ci_local.sh", "nice -n 5 /bin/sh ./scripts/ci_local.sh --flake-rerun"):
        assert R.ci_local_running([wrapped]), wrapped                     # code review LOW 2 on #556
    assert not R.ci_local_running(["claude -p never alongside a full ci_local.sh run", "pgrep -f ci_local.sh",
                                   "grep ci_local.sh notes.md"])


@pytest.mark.parametrize("argv, msg", [
    (["--threads", "12", "--record"], "8 threads"),
    (["--years", "2008-2009", "--record"], "test_old"),
    (["--years", "2018", "--record"], "confirm"),
])
def test_refusals_before_any_work(argv, msg):
    with pytest.raises((SystemExit, PermissionError), match=msg):
        R.main(argv)


def test_the_recorded_fits_need_record_and_the_disk_floor(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "ci_local_running", lambda: False)
    monkeypatch.setattr(R, "caffeinate", lambda: None)
    with pytest.raises(SystemExit, match="--record"):
        R.main(["--out", str(tmp_path)])
    with pytest.raises(SystemExit, match="15"):
        R.main(["--record", "--min-free-gib", "5", "--out", str(tmp_path)])
