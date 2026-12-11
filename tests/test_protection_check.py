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


def test_the_check_builds_a_read_only_bridge_client_so_a_write_is_refused_before_the_network():
    """Trading-safety TS2 (2026-12-07): the client protection_check builds can only read; a modify, close or order is
    refused by the client itself, whatever the bridge serves."""
    import pytest

    from goldbot.execution.bridge import ObserveOnlyRefused
    b = pc.protection_broker("http://127.0.0.1:9", "token-x", "icm-probe")
    sent: list[object] = []
    b._post = lambda *a, **k: sent.append(a)
    with pytest.raises(ObserveOnlyRefused):
        b.modify(1, 1.0, 2.0)
    with pytest.raises(ObserveOnlyRefused):
        b.close(1)
    with pytest.raises(ObserveOnlyRefused):
        b.place_order(None)  # type: ignore[arg-type]
    assert sent == []


def test_every_enabled_account_is_checked_demo_and_real(monkeypatch):
    """TS2: a real-money account's stops matter most; the default list is every enabled account, not demo only."""
    from types import SimpleNamespace

    from goldbot.ops import accounts as acc_mod
    rows = [SimpleNamespace(account_id="icm-probe", mode="demo"), SimpleNamespace(account_id="icm-live", mode="live")]
    monkeypatch.setattr(acc_mod, "enabled_accounts", lambda logins=False: rows)
    assert pc.default_accounts() == ["icm-probe", "icm-live"]


class _Answer:
    status_code = 200

    @staticmethod
    def json() -> dict:
        return {"result": [{"__record__": "Position", "data": {
            "position_id": 7, "symbol": "XAUUSD", "side": 1, "lots": 0.01, "open_price": 2400.0, "sl": 2390.0,
            "tp": 2420.0, "magic": 260801, "comment": "", "open_time_utc": {"__ts__": "2026-12-11T08:00:00+00:00"},
            "profit": 0.0}}]}


def test_the_check_client_reads_a_trading_bridge_positions_instead_of_refusing_them():
    """CFO 2026-12-11 (P9-grace-fallback, RUNBOOK 0.3f P3): the check failed ObserveOnlyRefused on every account, because
    its client was observe-only and ADR 0063 keeps `account_positions` out of OBSERVE_METHODS. The read must be sent."""
    sent: list[str] = []
    b = pc.protection_broker("http://127.0.0.1:9", "token-x", "icm-probe")

    def post(url: str, data: str, **_: object) -> _Answer:
        sent.append(json.loads(data)["method"])
        return _Answer()
    b._post = post
    rows = b.account_positions()
    assert sent == ["account_positions"]
    assert pc.assess("icm-probe", rows).verdict == "protected"


def test_the_check_client_refuses_every_bridge_method_but_the_positions_read_before_the_network():
    """Read-only by construction: of every bridge method (orders, stop changes, closes, sizing, history), only
    `account_positions` can leave the client; anything else is refused before the network, nothing sent."""
    import pytest

    from goldbot.execution.bridge import METHODS, ObserveOnlyRefused
    b = pc.protection_broker("http://127.0.0.1:9", "token-x", "icm-probe")
    sent: list[object] = []
    b._post = lambda *a, **k: sent.append(a)
    for method in sorted(set(METHODS) - {"account_positions"}):
        with pytest.raises(ObserveOnlyRefused):
            b._call(method)
    assert sent == []
    assert pc.PROTECTION_METHODS == frozenset({"account_positions"})
    assert all(METHODS[m][1] for m in pc.PROTECTION_METHODS)      # every allowed method is a retry-safe read


def test_an_observe_only_account_keeps_the_brain_side_refusal_so_its_positions_read_is_never_sent():
    """Security review 2026-12-11 (LOW 1): for an ADR 0063 observe-only account the observe guard stacks on the
    positions-only one, so `account_positions` is refused before the network (the account then reads UNKNOWN)."""
    import pytest

    from goldbot.execution.bridge import ObserveOnlyRefused
    b = pc.protection_broker("http://127.0.0.1:9", "token-x", "vantage-observe", observe_only=True)
    sent: list[object] = []
    b._post = lambda *a, **k: sent.append(a)
    with pytest.raises(ObserveOnlyRefused):
        b.account_positions()
    assert sent == []
