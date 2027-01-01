"""UNLOCK-LIVE-PREREQ-GATE: `unlock_live` refuses while a findings row tagged `blocks_live` is not closed, whatever the
phase gate and the typed phrase say, and refuses when the register or its stored measurements cannot be read."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest

from goldbot.config import ROOT, load_settings
from goldbot.ops import accounts as acc_mod
from goldbot.ops import finding_checks as fc
from goldbot.ops import findings as fm
from tests.live_prereqs import write_prereqs

ACC = "icm-live"
PHRASE = f"ENABLE LIVE {ACC}"
OPEN = {"fn": "manual", "params": {}}
MEASURED = {"fn": "file_text", "params": {"patterns": ["x.txt"], "regex": "x", "expect": "absent"}}


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The shipped accounts in tmp, every phase gate passed: only the prerequisites stand between the phrase and live."""
    p = tmp_path / "accounts.yaml"
    p.write_text(acc_mod.ACCOUNTS_FILE.read_text())
    monkeypatch.setattr(acc_mod, "ACCOUNTS_FILE", p)
    monkeypatch.setattr(acc_mod, "PHASE_FILE", tmp_path / "phase_state.json")
    monkeypatch.setattr(acc_mod, "ROOT", tmp_path)
    monkeypatch.setattr(acc_mod, "keyring", None)
    monkeypatch.setattr(acc_mod, "_PLATFORM", "linux")
    monkeypatch.setattr(acc_mod, "gate_unmet", lambda gate: [])     # met on the evidence: tests/test_gate_lost_record.py
    acc_mod.PHASE_FILE.write_text(json.dumps({"phase": 4, "gates_passed": list(acc_mod.GATES)}))
    yield p


def _measured(root: Path, verdict: fc.Verdict, status: fm.Status, age: pd.Timedelta) -> None:
    f = fm.load_register(root / "config" / "findings.yaml").findings[0]
    row = fm.FindingStatus(id=f.id, title=f.title, owner=f.owner, severity=f.severity, due=f.due,
                           run_utc=pd.Timestamp.now(tz="UTC") - age, verdict=verdict, status=status, reason="r")
    (root / "state").mkdir(exist_ok=True)
    fm._store(root / "state", [row])


def test_unlock_live_refused_while_a_prereq_finding_is_open(cfg, tmp_path, capsys):
    before = cfg.read_text()
    write_prereqs(tmp_path, None, OPEN)
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)
    out = capsys.readouterr().out
    assert "LIVE-2 is open" in out and "LIVE-1" not in out
    assert cfg.read_text() == before
    write_prereqs(tmp_path, None, None)
    assert acc_mod.unlock_live(ACC, PHRASE, cfg)
    assert acc_mod.load_accounts(cfg, logins=False)[ACC].enabled


def test_a_missing_broken_or_untagged_register_refuses(cfg, tmp_path, capsys):
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)                      # no file
    write_prereqs(tmp_path, blocks_live=False)
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)
    assert "names no prerequisite" in capsys.readouterr().out
    (tmp_path / "config" / "findings.yaml").write_text("version: 1\nfindings: [", encoding="utf-8")
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)
    assert "cannot be read" in capsys.readouterr().out


@pytest.mark.parametrize(("verdict", "status", "hours", "ok"), [
    ("pass", "closed", 5, True),
    ("fail", "open", 5, False),
    ("cant_check", "closed", 5, False),          # a closed row keeps its status when its data cannot be read
    ("pass", "closed", 24 * 4, False),           # the daily job stopped: an old pass proves nothing
    ("pass", "closed", -5, False),               # a time ahead of this clock proves nothing either
])
def test_a_measured_prereq_needs_a_recent_stored_pass(cfg, tmp_path, verdict, status, hours, ok):
    write_prereqs(tmp_path, MEASURED)
    (tmp_path / "x.txt").write_text("clean")
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)                      # never measured
    _measured(tmp_path, verdict, status, pd.Timedelta(hours=hours))
    assert acc_mod.unlock_live(ACC, PHRASE, cfg) is ok


def test_a_stored_pass_does_not_outlive_a_change_of_the_checkout(cfg, tmp_path, capsys):
    write_prereqs(tmp_path, MEASURED)
    (tmp_path / "x.txt").write_text("x")                                  # e.g. a rollback after the morning's read
    _measured(tmp_path, "pass", "closed", pd.Timedelta(hours=5))
    assert not acc_mod.unlock_live(ACC, PHRASE, cfg)
    assert "does not pass on this checkout" in capsys.readouterr().out


def test_the_shipped_register_tags_the_prerequisites():
    """The whole list: a tag is dropped or added only in a reviewed change that says so here."""
    rows = fm.load_register(ROOT / load_settings().findings.path).findings
    assert {f.id for f in rows if f.blocks_live} == {
        "ADAPTIVE-WITHOUT-VOL-REFUSED", "ADR0056-LANE-DRILL", "ADR0106-PROMOTION",
        "ADR0106-REAL-MONEY-MISMATCH-HEALTH", "ADR0106-RM-LIMITS", "ADR0106-ROLLBACK-FLOOR", "ADV-REFERENCE-XAUUSD",
        "BRIDGE-BIND-10013", "BXL-ORDERS-PRECONDITIONS", "BXL-WINDOW-HOLE", "CLOSED-TRADES-ABSENT",
        "CONFIG-FAULT-STOPS-ENGINE", "D1-CONTEXT-SEED", "DECISIONS-FRESHNESS", "ENG-FEATURE-PARITY",
        "ENG-RELEASE-DIRS", "EVIDENCE-LATER-REFUTED", "EXIT-FAULT-RETRY", "FOREIGN-QUOTE-READ-CLIENT",
        "GATE-ADV-UNWIRED", "GATE-DOUBLE-LOSS", "GATE-LOST-RECORD", "GM7-REBUILD-FROM-LOGS", "LEDGER-EXPLORATION-CHECK", "LEDGER-MISSING-CLOSE",
        "LIVE-START-PREREQ-RECHECK", "ORPHAN-BOOK-CLOSE", "P9-RECLAIM-EXPECTED", "SEC-3", "SEC-5", "SEC-6", "SEC-7",
        "SEC-8", "SRE-REBUILD-ALERT-GAPS", "SRE-REBUILD-DRILL", "THROTTLE-LOST-RECORD", "TWIN-PARITY",
    }
