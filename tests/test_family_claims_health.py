"""Trading-safety M2 (signing the claim code, 2026-11-30): a lower sender refused `candidate_higher_undecided` is the
card 7 fail-closed path, so a family whose DP row is refused that way most days learns nothing and says nothing. The
health check `family_claims` counts it per account, family and UTC day."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.db import Database
from goldbot.ops.checks import family_claims as FC
from goldbot.research.exploration_data import record_candidate

NOW = pd.Timestamp("2026-12-10 12:00", tz="UTC")
LOWER = {"RBR15DP": "RBR15"}


def _obs(db: Database, n: int, undecided: int, *, day: str = "2026-12-09", arm: str = "RBR15DP",
         account: str = "icm-probe") -> None:
    for i in range(n):
        why = "candidate_higher_undecided:RBR15" if i < undecided else "candidate_claimed:RBR15" if i % 2 else None
        record_candidate(db, candidate_id=f"{account}-{arm}-{day}-{i}", account_id=account, broker="icm", arm_id=arm,
                         family="sr_channels", style="intraday", tf="15m", side=1,
                         decision_utc=pd.Timestamp(day, tz="UTC") + pd.Timedelta(minutes=15 * (i + 1)),
                         stop_dist=5.0, target_dist=10.0, max_hold_s=3600, taken=why is None, blocked_reason=why,
                         mu=0.0 if why else 1.0)


def _judge(tmp_path: Path) -> FC.Check:
    db = Database.open(str(tmp_path), "aux")
    with db.connection() as con:
        c = FC.judge(con, NOW, LOWER)
    assert c is not None                         # LOWER names a lower sender: never absent here
    return c


def test_family_claims_is_ok_with_few_undecided_and_names_the_counts(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    _obs(db, 40, 2)                                     # 5 % exactly: not above
    c = _judge(tmp_path)
    assert c.status == "ok" and "icm-probe/RBR15 2026-12-09: 2/40 undecided" in c.reason


def test_family_claims_warns_above_five_percent_undecided_on_a_day(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    _obs(db, 20, 2)                                     # 10 %
    c = _judge(tmp_path)
    assert c.status == "warn" and "2/20" in c.reason and "> 5%" in c.reason


def test_family_claims_alerts_on_a_day_with_every_lower_candidate_undecided_and_at_least_three(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    _obs(db, 3, 3, day="2026-12-08")
    _obs(db, 10, 0, day="2026-12-09")
    c = _judge(tmp_path)
    assert c.status == "fail" and "2026-12-08: 3/3 undecided" in c.reason


def test_two_undecided_of_two_is_a_warning_not_an_alert(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    _obs(db, 2, 2)
    assert _judge(tmp_path).status == "warn"


def test_family_claims_counts_each_account_apart_and_ignores_base_rows_and_old_days(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    _obs(db, 3, 3, account="icm-demo")
    _obs(db, 10, 0)
    _obs(db, 5, 5, arm="RBR15")                         # a base row never waits on a higher sender: not counted
    _obs(db, 4, 4, day="2026-11-20")                    # outside the window
    c = _judge(tmp_path)
    assert c.status == "fail" and "icm-demo/RBR15" in c.reason and "icm-probe/RBR15 2026-12-09: 0/10" in c.reason
    assert "2026-11-20" not in c.reason


def test_family_claims_is_absent_without_a_lower_sender_row(tmp_path):
    db = Database.open(str(tmp_path), "aux")
    with db.connection() as con:
        assert FC.judge(con, NOW, {}) is None


def test_the_check_reads_the_engines_own_arm_spec_files_and_the_engines_undecided_code():
    from goldbot.engine import exit_policy, exploration
    assert FC.SPEC_FILES == (exploration.SPEC_PATH, exploration.SPEC_ARMS_PATH)
    assert FC.UNDECIDED == exit_policy.UNDECIDED


def test_lower_senders_are_read_from_rows_that_name_a_base_arm(tmp_path):
    p = tmp_path / "arms.yaml"
    p.write_text("arms:\n  - {id: RBR15, rule: x}\n  - {id: RBR15DP, rule: x, deep_policy: true, base_arm: RBR15}\n"
                 "  - not-a-row\n")
    assert FC.lower_senders((p, tmp_path / "missing.yaml")) == LOWER
