"""config/accounts.yaml as shipped before the focus de-registration of 2026-12-19 (main e3d30777), frozen as a fixture.

The owner's focus directive 2026-12-15 (ADR 0125; docs/research/ruling-2026-12-15-focus.md) left only the six
box-learn-v1 rows registered (icm-probe) and no learning cohort (tests/test_focus_registered_arms.py pins that). The
engine code for cohorts, rl rows, learning pairs, execution controls, instrument books and the rest stays until the
removal waves W2/W3 delete it. Its tests read this record instead of the live file, so the mechanisms stay covered
until their code goes; each such test goes with its code. Never edit the fixture: it is a record, not a config.
"""
from __future__ import annotations

from pathlib import Path

PRE_FOCUS_ACCOUNTS = Path(__file__).resolve().parent / "fixtures" / "accounts_pre_focus_1219.yaml"
