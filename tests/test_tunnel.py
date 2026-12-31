"""The brain's SSH tunnel to an MT5 box: retries back off on a box that is gone, and a looping tunnel has a health line
(the one to a box reclaimed on 2026-12-21 restarted about 106,000 times unseen)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from goldbot.ops import health, reclaim
from goldbot.ops.checks import tunnel as T
from goldbot.ops.health import AccountRef
from tests.test_health import make_ctx

ROOT = Path(__file__).resolve().parents[1]
SYSTEMD = ROOT / "goldbot" / "ops" / "linux" / "systemd"
UNITS = ("goldbot-bridge-tunnel.service", "goldbot-bridge-tunnel@.service")


# ------------------------------------------------------------------------------------------------ the unit
def _pre(unit: str, tmp: Path) -> str:
    """The back-off shell as systemd hands it to /bin/sh, its paths under `tmp` and its sleep recorded, not slept."""
    [line] = [x for x in (SYSTEMD / unit).read_text().splitlines() if x.startswith("ExecStartPre=-/bin/sh -c '")]
    sh = line.removeprefix("ExecStartPre=-/bin/sh -c '").removesuffix("'")
    assert not re.search(r"(?<!\$)\$(?!\$)|(?<!%)%(?![%ti])", sh.replace("$$", "").replace("%%", ""))
    sh = sh.replace("%t", str(tmp)).replace("%i", "x").replace("$$", "$").replace("%%", "%")
    return "sleep() { echo slept $1; }; " + re.sub(r"/etc/goldbot/bridge[-x]*\.env", str(tmp / "bridge.env"), sh)


@pytest.mark.skipif(not shutil.which("sh"), reason="needs sh")
@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("tries, env_age, slept", [
    (None, 9999, False),                 # the first try
    ((300, 20), 9999, False),            # five minutes of failures: a reboot, still every 5 s
    ((700, 20), 9999, True),             # ten minutes: back off
    ((864000, 125), 9999, False),        # the last connection lived for two minutes: a new outage, at once
    ((864000, 20), 0, False),            # the env file was rewritten since the last try: a rebuilt box, at once
    ("junk", 9999, False)])
def test_the_retries_back_off_only_after_ten_minutes_without_a_connection(tmp_path, unit, tries, env_age, slept):
    now = int(time.time())
    run = tmp_path / ("goldbot-bridge-tunnel-x" if "@" in unit else "goldbot-bridge-tunnel")
    run.mkdir()
    (tmp_path / "bridge.env").write_text("MT5_HOST=h\n")
    os.utime(tmp_path / "bridge.env", (now - env_age + 5, now - env_age + 5))
    f = run / "tries"
    if tries is not None:
        f.write_text(tries if isinstance(tries, str) else f"{now - tries[0]} {now - tries[1]}\n")
        os.utime(f, (now - 1, now - 1))
    p = subprocess.run(["sh", "-c", _pre(unit, tmp_path)], capture_output=True, text=True, timeout=20)
    assert p.stdout.strip() == ("slept 115" if slept else "")
    if tries == "junk":
        return
    first, last = (int(x) for x in f.read_text().split())
    assert abs(last - now) < 20
    assert abs(first - (now - tries[0] if tries and (slept or tries[0] == 300) else now)) < 20


@pytest.mark.parametrize("unit", UNITS)
def test_the_wait_fits_the_start_timeout_and_never_gives_up(unit):
    t = (SYSTEMD / unit).read_text()
    timeout = re.search(r"^TimeoutStartSec=(\d+)$", t, re.M)
    assert timeout and int(timeout.group(1)) > 115 + 30
    assert "StartLimitIntervalSec=0" in t and "Restart=always" in t and "RestartSec=5" in t
    assert "RuntimeDirectoryPreserve=restart" in t and "-o ConnectTimeout=20" in t       # a hung connect is a failed one
    assert not re.search(r"^RestartSteps", t, re.M)


# ------------------------------------------------------------------------------------------------ the health line
# `systemctl show` on the brain, 2026-12-31, about 2 s into one more try of the loop: active, running, Result=success
REAL = """RestartUSec=5s
Result=success
NRestarts=106534
Id=goldbot-bridge-tunnel.service
LoadState=loaded
ActiveState=active
SubState=running
UnitFileState=enabled
ActiveEnterTimestampMonotonic=6554957650255
"""
NOW_S = 6554957.65 + 2.0             # the host's monotonic clock then


def _show(unit: str, state: str = "activating", restarts: int = 106534, up_s: float = 0.0, enabled: str = "enabled",
          run_dir: str = "") -> str:
    """The captured answer with these values."""
    want = {"Id": f"{unit}.service", "ActiveState": state, "NRestarts": str(restarts), "UnitFileState": enabled,
            "ActiveEnterTimestampMonotonic": str(int((NOW_S - up_s) * 1e6) if state == "active" else 0)}
    rows = dict(line.split("=", 1) for line in REAL.splitlines()) | want | {"RuntimeDirectory": run_dir}
    return "".join(f"{k}={v}\n" for k, v in rows.items())


def _lines(tmp_path: Path, text: str, **kw: Any) -> dict[str, health.Check]:
    ctx = make_ctx(tmp_path, tunnel_reader=lambda: T.parse(text, NOW_S), **kw)
    return {c.name: c for c in T.check_tunnel(ctx) or []}


LOOP = _show(T.UNIT)
SLOW = _show(T.UNIT, run_dir=T.UNIT)


def test_a_looping_tunnel_is_a_fault_unless_its_account_is_recorded_as_reclaimed(tmp_path):
    c = _lines(tmp_path, SLOW)["tunnel:icm-demo"]
    assert c.status == "fail" and "106534 restarts" in c.reason and "RUNBOOK" in c.reason
    assert health._alerting(c.name, c.status)
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped")
    c = _lines(tmp_path, SLOW)["tunnel:icm-demo"]
    assert c.status == "ok" and "expected" in c.reason
    c = _lines(tmp_path, LOOP)["tunnel:icm-demo"]                           # the old unit, every 5 s
    assert c.status == "warn" and "install" in c.reason
    reclaim.clear(tmp_path, "icm-demo")
    assert _lines(tmp_path, SLOW)["tunnel:icm-demo"].status == "fail"


def test_a_reclaim_never_hides_the_tunnel_of_a_real_money_account(tmp_path):
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped")
    acc = [AccountRef(account_id="icm-demo", live=True)]
    assert _lines(tmp_path, SLOW, accounts=acc)["tunnel:icm-demo"].status == "fail"


@pytest.mark.parametrize("text, want", [
    (REAL, "fail"),                                                          # 2 s: the ssh of one more try
    (_show(T.UNIT, "active", up_s=100), "ok"),                               # connected again
    (_show(T.UNIT, "active", 0, up_s=5), "ok"), (_show(T.UNIT, "activating", 0), "ok"),
    (_show(T.UNIT, "inactive", 0), "fail"), (_show(T.UNIT, "inactive", 0, enabled="disabled"), None)])
def test_only_a_connection_that_lasted_counts_as_up(tmp_path, text, want):
    c = _lines(tmp_path, text).get("tunnel:icm-demo")
    assert (c.status if c else None) == want


def test_each_instance_is_judged_for_its_own_account(tmp_path):
    reclaim.mark(tmp_path, "icm-probe", "provider-stopped")
    got = _lines(tmp_path, SLOW + "\n" + _show(f"{T.UNIT}@icm-probe", run_dir="x"))
    assert {n: c.status for n, c in got.items()} == {"tunnel:icm-demo": "fail", "tunnel:icm-probe": "ok"}


def test_a_first_try_does_not_claim_a_connection(tmp_path):
    assert "not proven" in _lines(tmp_path, _show(T.UNIT, "active", 0, up_s=5))["tunnel:icm-demo"].reason


def test_a_tunnel_stopped_for_a_reclaimed_demo_account_is_expected_and_any_other_stop_a_fault(tmp_path):
    stopped = _show(T.UNIT, "inactive", 0)
    c = _lines(tmp_path, stopped)["tunnel:icm-demo"]
    assert c.status == "fail" and "inactive though enabled" in c.reason
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped")
    for enabled in ("enabled", "disabled"):
        c = _lines(tmp_path, _show(T.UNIT, "inactive", 0, enabled=enabled))["tunnel:icm-demo"]
        assert c.status == "ok" and "expected" in c.reason and "install" not in c.reason


def test_the_query_lists_stopped_units_and_an_empty_answer_is_no_unit(tmp_path, monkeypatch):
    asked: list[list[str]] = []

    def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        asked.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(T.subprocess, "run", run)
    assert T.read_tunnels() == [] and "--all" in asked[0]
    assert T.check_tunnel(make_ctx(tmp_path, tunnel_reader=T.read_tunnels)) is None


def test_a_disabled_real_money_account_is_not_hidden_either(tmp_path):
    """`accounts` holds the enabled ones only."""
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped")
    assert _lines(tmp_path, SLOW, accounts=[], live_accounts=frozenset({"icm-demo"}))["tunnel:icm-demo"].status == "fail"
    assert _lines(tmp_path, SLOW, accounts=[], accounts_error="unreadable")["tunnel:icm-demo"].status == "fail"
    assert _lines(tmp_path, SLOW, accounts=[])["tunnel:icm-demo"].status == "ok"


def test_the_runtime_context_lists_every_real_money_account_enabled_or_not(tmp_path, monkeypatch):
    from goldbot.ops import accounts
    listed = accounts.load_accounts(logins=False)
    name, acc = next((n, a) for n, a in listed.items() if a.mode == "demo")
    off = acc.model_copy(update={"mode": "live", "enabled": False})
    monkeypatch.setattr(accounts, "load_accounts", lambda *a, **k: {**listed, name: off})
    monkeypatch.setattr(accounts, "enabled_accounts", lambda *a, **k: [])
    got = health.HealthContext.from_runtime(tmp_path)
    assert got.accounts_error is None and name in got.live_accounts
    assert got.live_accounts == {n for n, a in {**listed, name: off}.items() if a.mode != "demo"}


def test_an_unreadable_answer_is_cant_check_and_no_reader_no_line(tmp_path):
    def broken() -> list[T.TunnelUnit]:
        raise subprocess.TimeoutExpired("systemctl", 10)
    [c] = T.check_tunnel(make_ctx(tmp_path, tunnel_reader=broken)) or []
    assert c.status == "warn" and "can't check" in c.reason
    [c] = T.check_tunnel(make_ctx(tmp_path, tunnel_reader=lambda: T.parse("Id=x", 1.0))) or []
    assert c.status == "warn"
    assert T.check_tunnel(make_ctx(tmp_path)) is None
    assert health.check_tunnel is T.check_tunnel
