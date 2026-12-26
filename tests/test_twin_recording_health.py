"""Health `twin_recording:<account>` (finding TWIN-PARTIAL-RECORDING, quant 2026-12-17): the twin-not-recording kill
fires only when a BXLC twin records nothing, so a twin that writes part of its rows was never noticed."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.engine import data_arm_kills as K
from goldbot.engine import exploration
from goldbot.ops import health, reclaim
from goldbot.ops.checks._base import AccountRef
from goldbot.ops.entry_silence import AccountSupply
from goldbot.ops.health import Check, HealthContext
from goldbot.research import arms as A
from tests.test_data_arm_kills import SPEC, _break

ACC = "icm-probe"
NOW = pd.Timestamp("2026-12-16 12:00", tz="UTC")        # a Wednesday: the window is Wed 12-02 .. Tue 12-15
DAYS = [str(d.date()) for d in pd.bdate_range("2026-12-02", "2026-12-15")]


@pytest.fixture(scope="module")
def pair() -> dict[str, exploration.Arm]:
    """BXL15 and its twin as config/exploration_arms.yaml carries them."""
    import yaml
    rows = {r["id"]: r for r in yaml.safe_load(SPEC.read_text())["arms"]}
    return {i: exploration.Arm(spec=A.Arm(**rows[i]), style="intraday") for i in ("BXL15", "BXLC15")}


def _ctx(state: Path, arms: dict[str, exploration.Arm], now: pd.Timestamp = NOW) -> HealthContext:
    view = {ACC: AccountSupply(broker="icm", engine_arms=arms)}
    return HealthContext(state_dir=state, now=now, get_secret=lambda k: None, entry_supply=lambda: view,
                         accounts=[AccountRef(account_id=ACC, probe_only=True)])


def _record(state: Path, arm: int, twin: int, days: list[str] | None = None, account: str = ACC) -> None:
    for d in DAYS if days is None else days:
        _break(state, "BXL15", d, arm, account=account)
        _break(state, "BXLC15", d, twin, account=account)


def _check(state: Path, arms: dict[str, exploration.Arm], now: pd.Timestamp = NOW) -> Check:
    c = health.check_twin_recording(_ctx(state, arms, now), ACC)
    assert c is not None and c.name == f"twin_recording:{ACC}"
    return c


def test_a_twin_that_records_less_than_half_of_its_arms_breaks_warns(tmp_path: Path, pair) -> None:
    _record(tmp_path, 5, 2)
    c = _check(tmp_path, pair)
    assert c.status == "warn" and "BXLC15 20 of BXL15's 50" in c.reason and "from 2026-12-02" in c.reason
    assert not health._alerting(c.name, c.status)                         # health and the cycle read it, no Telegram


@pytest.mark.parametrize(("arm", "twin"), [(10, 9), (4, 2)], ids=["healthy_0.9", "exactly_half"])
def test_a_twin_at_half_or_above_is_ok(tmp_path: Path, pair, arm: int, twin: int) -> None:
    _record(tmp_path, arm, twin)
    assert _check(tmp_path, pair).status == "ok"


def test_today_and_days_before_the_ten_sessions_and_other_accounts_do_not_count(tmp_path: Path, pair) -> None:
    _record(tmp_path, 1, 1)
    _record(tmp_path, 40, 0, ["2026-12-01", "2026-12-16"])
    _record(tmp_path, 40, 0, ["2026-12-10"], account="other")
    assert _check(tmp_path, pair).status == "ok"
    _record(tmp_path / "in", 40, 0, ["2026-12-02"])                       # the window's first day does
    assert _check(tmp_path / "in", pair).status == "warn"


def test_quiet_while_the_books_are_idle(tmp_path: Path, pair) -> None:
    assert health.check_twin_recording(_ctx(tmp_path, pair), ACC) is None                 # no aux.db
    Database.open(tmp_path, "aux")
    assert _check(tmp_path, pair).status == "ok"                                          # no row at all
    _record(tmp_path, 9, 0, ["2026-12-03"])                                               # too few breaks to say
    assert _check(tmp_path, pair).status == "ok"
    _record(tmp_path, 40, 1, ["2026-12-04"])
    assert _check(tmp_path, pair).status == "warn"
    later = pd.Timestamp("2027-01-04 12:00", tz="UTC")                                    # recording stopped: ages out
    assert _check(tmp_path, pair, later).status == "ok"


def test_an_account_without_a_box_level_data_arm_has_no_line(tmp_path: Path, pair) -> None:
    _record(tmp_path, 5, 0)
    assert health.check_twin_recording(_ctx(tmp_path, {"BXLC15": pair["BXLC15"]}), ACC) is None
    assert health.check_twin_recording(_ctx(tmp_path, pair), "another") is None


def test_a_reclaimed_account_has_no_twin_line_in_the_report(tmp_path: Path, pair) -> None:
    _record(tmp_path, 5, 1)
    names = {c.name for c in health.run_checks(_ctx(tmp_path, pair)).checks}
    assert f"twin_recording:{ACC}" in names
    reclaim.mark(tmp_path, ACC, "provider-reclaimed")
    names = {c.name for c in health.run_checks(_ctx(tmp_path, pair)).checks}
    assert f"reclaimed:{ACC}" in names and f"twin_recording:{ACC}" not in names


@pytest.mark.parametrize(("today", "first"), [
    ("2026-12-16", "2026-12-02"), ("2026-12-14", "2026-11-30"),
    ("2026-12-19", "2026-12-07"),                                         # a Saturday: the two weeks before it
    ("2027-01-04", "2026-12-17"),                                         # Christmas and New Year are no sessions
])
def test_the_window_is_the_ten_session_days_before_today(today: str, first: str) -> None:
    assert K.sessions_before(today, 10) == first
