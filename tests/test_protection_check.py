"""goldbot.ops.protection_check: every open demo position carries a broker-side stop and target (P9-grace-fallback)."""
from __future__ import annotations

import json
from pathlib import Path

from goldbot.ops import protection_check as pc

NOW = 1_765_000_000.0


def _p(pid: int, sl: float | None, tp: float | None) -> dict:
    return {"position_id": pid, "sl": sl, "tp": tp}


def test_every_position_with_stop_and_target_is_protected():
    r = pc.assess("icm-probe", [_p(1, 2000.0, 2100.0), _p(2, 2050.0, 1990.0)])
    assert r.verdict == "protected" and r.open == 2 and pc.exit_code([r]) == 0


def test_no_open_position_is_protected():
    assert pc.assess("icm-probe", []).verdict == "protected"


def test_a_missing_or_zero_or_nan_stop_or_target_is_named():
    r = pc.assess("icm-demo", [_p(1, None, 2100.0), _p(2, 2000.0, 0.0), _p(3, float("nan"), 2100.0), _p(4, 1.0, 2.0)])
    assert r.verdict == "unprotected" and r.no_stop == ("1", "3") and r.no_target == ("2",)
    assert pc.exit_code([r]) == 1
    text = pc.render([r])
    assert "NO STOP: 1, 3" in text and "NO TARGET: 2" in text


def test_an_unreachable_bridge_falls_back_to_the_engine_state_and_is_unknown_never_protected(tmp_path):
    (tmp_path / "engine_icm-demo.json").write_text(json.dumps(
        {"ts": NOW - 600, "open_risk_positions": [{"position_id": 7, "sl": 2000.0}, {"position_id": 8, "sl": None}]}))

    def read(a: str):
        raise ConnectionError("tunnel down")

    r = pc.check(["icm-demo"], read, tmp_path, NOW)[0]
    assert r.verdict == "unknown" and r.no_stop == ("8",)
    assert "ConnectionError" in r.detail and "10 min old" in r.detail and "targets unknown" in r.detail
    assert pc.exit_code([r]) == 2


def test_no_endpoint_and_no_state_is_unknown(tmp_path):
    r = pc.check(["vantage-demo"], lambda a: None, tmp_path, NOW)[0]
    assert r.verdict == "unknown" and "no bridge endpoint" in r.detail


def test_an_unprotected_account_outranks_an_unknown_one(tmp_path):
    rows = {"a": [_p(1, None, 2.0)]}
    res = pc.check(["a", "b"], lambda a: rows.get(a), tmp_path, NOW)
    assert pc.exit_code(res) == 1


def test_the_check_reads_positions_only():
    src = (Path(pc.__file__)).read_text()
    assert ".account_positions()" in src
    for verb in (".modify(", ".close(", ".place_order("):
        assert verb not in src
