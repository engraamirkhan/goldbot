"""Health `mt5_terminal:<account>` (goldbot/ops/checks/mt5_terminal.py) and its box half, the `terms` key of
goldbot/ops/linux/goldbot-drift-report.sh. Incident 2026-12-06: a LiveUpdate loop (42 terminal restarts on the old
build) showed on the brain only as `bridge:<account>` unreachable for 404 min; the cause is now named."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from goldbot.ops.checks import checkout_drift as D
from goldbot.ops.checks import mt5_terminal as M

LINUX = Path(__file__).resolve().parents[1] / "goldbot" / "ops" / "linux"
SCRIPT = LINUX / "goldbot-drift-report.sh"
A = "a" * 40
NOW = 2_000_000_000


# ------------------------------------------------------------------ the box half (bash, fake systemctl)
def _report(tmp_path: Path, units: dict[str, dict[str, str]], lu_out: str = "0 0", lu_exec: bool = True) -> Any:
    """The report with a fake systemctl that knows `units` (unit -> {property: value}), a fake date and a fake
    mt5-liveupdate.sh that prints `lu_out` for any install; only the copy's PATH and LU lines are changed."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (tmp_path / "units.txt").write_text("".join(f"{u} loaded active running x\n" for u in units))
    cases = "".join(f'  "{p}|{u}") echo "{v}" ;;\n' for u, props in units.items() for p, v in props.items()
                    if '"' not in u)
    (fake / "systemctl").write_text(f"""#!/bin/sh
if [ "$1" = list-units ]; then cat {tmp_path}/units.txt; exit 0; fi
[ "$1" = show ] || exit 1
case "$3|$5" in
{cases}  *) echo "" ;;
esac
""")
    (fake / "date").write_text(f'#!/bin/sh\nif [ "$1" = -d ]; then [ "$2" = "T0" ] && echo {NOW - 1234} && exit 0; '
                               f'exit 1; fi\necho {NOW}\n')
    lu = tmp_path / "lu.sh"
    (lu).write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/lu.calls\necho "{lu_out}"\n')
    for f in (fake / "systemctl", fake / "date", lu):
        f.chmod(0o755 if (f != lu or lu_exec) else 0o644)
    src = SCRIPT.read_text()
    path_line, lu_line = "PATH=/usr/sbin:/usr/bin:/sbin:/bin\n", "LU=/usr/local/libexec/goldbot/mt5-liveupdate.sh\n"
    assert src.count(path_line) == 1 and src.count(lu_line) == 1
    copy = tmp_path / "report.sh"
    copy.write_text(src.replace(path_line, f"PATH={fake}:/usr/bin:/bin\n").replace(lu_line, f"LU={lu}\n"))
    (tmp_path / "state").mkdir()
    out = subprocess.run(["bash", str(copy)], capture_output=True, text=True, check=True,
                         env={"PATH": os.environ["PATH"], "GOLDBOT_DRIFT_ROOT": str(tmp_path)}).stdout
    assert len(out.splitlines()) == 1, out
    return json.loads(out)


def _unit(state: str = "active", sub: str = "running", nr: str = "0", start: str = "T0",
          dir_: str = "ICMarkets") -> dict[str, str]:
    return {"ActiveState": state, "SubState": sub, "NRestarts": nr, "ActiveEnterTimestamp": start,
            "ExecStart": f"{{ path=/usr/bin/wine ; argv[]=/usr/bin/wine /home/mt5/.wine/drive_c/MT5/{dir_}/terminal64.exe "
                         "/profile:goldbot ; ignore_errors=no }"}


def test_the_report_lists_each_terminal_unit_with_state_uptime_restarts_and_liveupdate(tmp_path):
    r = _report(tmp_path, {"goldbot-mt5-terminal@icm-demo.service": _unit(nr="42")}, lu_out="7 1")
    assert r["terms"] == [["icm-demo", 1, 1234, 42, 7, 1]]
    assert (tmp_path / "lu.calls").read_text() == "status ICMarkets\n"      # the dir from the unit's own ExecStart


def test_a_second_install_is_read_from_its_own_dir(tmp_path):
    _report(tmp_path, {"goldbot-mt5-terminal@vantage-demo.service": _unit(),
                       "goldbot-mt5-terminal@vantage-247.service": _unit(dir_="Vantage247")})
    assert sorted((tmp_path / "lu.calls").read_text().split("\n")) == ["", "status ICMarkets", "status Vantage247"]


@pytest.mark.parametrize(("unit", "want"), [
    (_unit(state="activating", sub="auto-restart", start=""), [2, -1]),
    (_unit(state="inactive", sub="dead", start=""), [0, -1]),
    (_unit(state="failed", sub="auto-restart", start=""), [2, -1]),
    (_unit(state="deactivating", sub="stop-post", start=""), [2, -1])])   # the hook's window: not "stopped"
def test_restarting_and_stopped_units(tmp_path, unit, want):
    r = _report(tmp_path, {"goldbot-mt5-terminal@icm-demo.service": unit})
    assert r["terms"][0][1:3] == want


@pytest.mark.parametrize("lu_out", ["junk", "1 2", "12345678 1", "1 1; rm -rf /"])
def test_a_bad_liveupdate_status_is_unknown_not_forwarded(tmp_path, lu_out):
    r = _report(tmp_path, {"goldbot-mt5-terminal@icm-demo.service": _unit()}, lu_out=lu_out)
    assert r["terms"] == [["icm-demo", 1, 1234, 0, -1, 0]]


def test_without_the_hook_installed_the_liveupdate_state_is_unknown(tmp_path):
    r = _report(tmp_path, {"goldbot-mt5-terminal@icm-demo.service": _unit()}, lu_exec=False)
    assert r["terms"] == [["icm-demo", 1, 1234, 0, -1, 0]]


def test_odd_unit_names_are_skipped_and_at_most_four_are_sent(tmp_path):
    units = {f"goldbot-mt5-terminal@acct{i}.service": _unit() for i in range(6)}
    units["goldbot-mt5-terminal@Bad_Name.service"] = _unit()
    units['goldbot-mt5-terminal@x"y.service'] = _unit()
    r = _report(tmp_path, units)
    assert len(r["terms"]) == 4 and all(t[0].startswith("acct") for t in r["terms"])


def test_the_largest_report_fits_the_brains_read_cap():
    long = "a" + "-" * 31
    line = json.dumps({"v": 1, "head": A, "expected": A, "why": "restored", "changed": 999_999_999,
                       "head_age_s": 999_999_999_999,
                       "terms": [[long, 2, 999_999_999_999, 999_999_999, 999_999, 1]] * M.MAX_TERMS},
                      separators=(",", ":"))
    assert len(line) + 1 <= D.MAX_REPORT_BYTES


def test_an_older_brain_still_reads_the_report():
    """The extra key is ignored by checkout_drift's judge (a brain older than the box)."""
    line = json.dumps({"v": 1, "head": A, "expected": A, "why": "deployed", "changed": 0, "head_age_s": 9,
                       "terms": [["icm-demo", 1, 9, 0, 0, 0]]})
    assert D.judge_report("icm-demo", line).status == "ok"


# ------------------------------------------------------------------ the brain half
@pytest.mark.parametrize(("args", "recent", "status", "words"), [
    ((1, 30, 42, 7, 1), None, "fail", "MT5 LiveUpdate loop"),                 # the incident
    ((2, -1, 42, 3, 1), None, "fail", "MT5 LiveUpdate loop"),
    ((2, -1, 1, 2, 1), None, "warn", "installing a broker update"),          # LOW-3: one retry is not a loop
    ((1, 30, 1, 1, 1), None, "warn", "installing a broker update"),
    ((2, -1, 12, 0, 0), 6, "fail", "restart loop"),
    ((1, 300, 12, 0, 0), 5, "fail", "restart loop"),
    ((1, 120, 12, 0, 0), None, "ok", "12 automatic restart(s)"),             # MEDIUM-2: lifetime count alone
    ((1, 120, 12, 0, 0), 1, "ok", "12 automatic restart(s)"),                # one restart in the window
    ((1, 900, 12, 0, 0), 6, "ok", "12 automatic restart(s)"),                # healed: up 15 min
    ((1, 300, 4, 0, 0), 3, "warn", "3 times in the last"),
    ((0, -1, 50, 0, 0), None, "warn", "stopped and not restarting"),
    ((1, 7200, 0, -1, 0), None, "ok", "LiveUpdate state not read"),
    ((1, 7200, 0, 3, 0), None, "ok", "no LiveUpdate pending")])
def test_judge(args, recent, status, words):
    c = M.judge("icm-demo", *args, recent=recent)
    assert c.name == "mt5_terminal:icm-demo" and c.status == status and words in c.reason, c


def test_the_loop_reason_names_the_recovery_and_never_a_host():
    c = M.judge("icm-demo", 1, 30, 42, 7, 1)
    assert "RUNBOOK 'MT5 LiveUpdate loop'" in c.reason and "mt5-liveupdate.sh apply" in c.reason
    assert "goldbot-bridge-watchdog@icm-demo.timer" in c.reason


@pytest.mark.parametrize("terms", [
    "nope", [["icm-demo", 1, 2, 3, 4]], [["Bad", 1, 2, 3, 4, 0]], [["icm-demo", 1, 2, 3, 4, 5]],
    [["icm-demo", 3, 2, 3, 4, 0]], [["icm-demo", 1, "2", 3, 4, 0]], [["icm-demo", True, 2, 3, 4, 0]],
    [["icm-demo", 1, 2, 3, 4, 0]] * 5])
def test_malformed_terms_give_no_lines(terms):
    line = json.dumps({"v": 1, "terms": terms})
    assert M.judge_report(line) == []


def test_a_report_without_terms_gives_no_lines():
    assert M.judge_report(json.dumps({"v": 1, "head": A})) == []
    assert M.judge_report(b"\xff\xfe") == []


class _Proc:
    def __init__(self, out: bytes) -> None:
        import io
        self.stdout = io.BytesIO(out)
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9


@pytest.fixture(autouse=True)
def _clear() -> None:
    D._MT5_CACHE.clear()
    D._RAW_CACHE.clear()


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reports: dict[str, bytes | None]) -> list[str]:
    cfg = tmp_path / "drift.conf"
    cfg.write_text("".join(f"Host goldbot-drift-{n}\n  User mt5\n" for n in reports))
    monkeypatch.setattr(D, "DRIFT_SSH_CONFIG", cfg)
    calls: list[str] = []

    def spawn(argv: list[str], **kw: Any) -> _Proc:
        calls.append(argv[-1])
        out = reports[argv[-1].removeprefix("goldbot-drift-")]
        if out is None:
            raise OSError("down")
        return _Proc(out)

    monkeypatch.setattr(D, "_spawn", spawn)
    return calls


def _line(terms: list[list[Any]]) -> bytes:
    return (json.dumps({"v": 1, "head": A, "expected": A, "why": "deployed", "changed": 0, "head_age_s": 9,
                        "terms": terms}) + "\n").encode()


# ---- code review MEDIUM-2: the restart count over a window, from the brain's own record of NRestarts
T0 = 1_800_000_000.0


def test_window_first_sight_counts_nothing_then_the_rise_in_the_window(tmp_path):
    assert M.windowed_restarts(tmp_path, "icm-demo", T0, 30) is None
    assert M.windowed_restarts(tmp_path, "icm-demo", T0 + 600, 33) == 3
    assert M.windowed_restarts(tmp_path, "icm-demo", T0 + 1200, 36) == 6
    assert M.windowed_restarts(tmp_path, "icm-vantage", T0 + 1200, 99) is None    # per account


def test_window_forgets_restarts_older_than_the_window(tmp_path):
    M.windowed_restarts(tmp_path, "icm-demo", T0, 10)
    M.windowed_restarts(tmp_path, "icm-demo", T0 + 600, 20)
    assert M.windowed_restarts(tmp_path, "icm-demo", T0 + 600 + M.WINDOW_S + 1, 20) == 0


def test_window_survives_a_manual_start_resetting_nrestarts(tmp_path):
    M.windowed_restarts(tmp_path, "icm-demo", T0, 40)
    assert M.windowed_restarts(tmp_path, "icm-demo", T0 + 600, 2) == 2           # reset to 0, then 2 more
    assert M.windowed_restarts(tmp_path, "icm-demo", T0 + 1200, 5) == 5


def test_window_record_is_private_and_unusable_means_unknown(tmp_path):
    M.windowed_restarts(tmp_path, "icm-demo", T0, 1)
    assert (tmp_path / D_FILE).stat().st_mode & 0o077 == 0
    (tmp_path / "x").write_text("")
    assert M.windowed_restarts(tmp_path / "x", "icm-demo", T0, 1) is None


D_FILE = "health_outages.db"


def test_a_loop_fails_on_the_second_report_and_a_healed_terminal_does_not(tmp_path, monkeypatch):
    import pandas as pd
    reports: dict[str, bytes | None] = {"icm-demo": _line([["icm-demo", 2, -1, 30, 0, 0]])}
    _setup(tmp_path, monkeypatch, reports)
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp(T0, unit="s", tz="UTC"))
    out = M.check_mt5_terminal(ctx)
    assert out is not None and out[0].status == "ok"                                # first sight: no window yet
    D._RAW_CACHE.clear()
    reports["icm-demo"] = _line([["icm-demo", 2, -1, 36, 0, 0]])
    ctx.now = pd.Timestamp(T0 + 600, unit="s", tz="UTC")
    out = M.check_mt5_terminal(ctx)
    assert out is not None and out[0].status == "fail" and "6 automatic restarts in the last" in out[0].reason
    D._RAW_CACHE.clear()                                    # healed: up 15 min on the new build, count unchanged
    reports["icm-demo"] = _line([["icm-demo", 1, 900, 36, 0, 0]])
    ctx.now = pd.Timestamp(T0 + 1500, unit="s", tz="UTC")
    out = M.check_mt5_terminal(ctx)
    assert out is not None and out[0].status == "ok", out


def test_one_ssh_per_box_serves_the_drift_and_the_terminal_lines(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch, {"icm-demo": _line([["icm-demo", 1, 30, 42, 7, 1]]),
                                           "vantage-demo": _line([["vantage-demo", 1, 9000, 0, 0, 0],
                                                                  ["vantage-247", 1, 9000, 0, 0, 0]])})
    import pandas as pd
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp(T0, unit="s", tz="UTC"))
    drift = D.check_checkout_drift_mt5(ctx)
    out = M.check_mt5_terminal(ctx)
    assert drift is not None and out is not None
    assert [(c.name, c.status) for c in out] == [("mt5_terminal:icm-demo", "fail"), ("mt5_terminal:vantage-demo", "ok"),
                                                 ("mt5_terminal:vantage-247", "ok")]
    assert len(calls) == 2


def test_alone_it_fetches_once_and_a_failed_box_gives_no_line(tmp_path, monkeypatch):
    import pandas as pd
    calls = _setup(tmp_path, monkeypatch, {"a": _line([["icm-demo", 1, 30, 0, 0, 0]]), "b": None})
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp(T0, unit="s", tz="UTC"))
    out = M.check_mt5_terminal(ctx)
    assert out is not None and [c.name for c in out] == ["mt5_terminal:icm-demo"]
    M.check_mt5_terminal(ctx)
    assert len(calls) == 2                                              # cached per REFRESH_S, failures too


def test_absent_without_the_drift_key(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "DRIFT_SSH_CONFIG", tmp_path / "missing.conf")
    assert M.check_mt5_terminal(SimpleNamespace(state_dir=tmp_path, now=None)) is None  # type: ignore[arg-type]


def test_registered_and_a_fail_alerts():
    from goldbot.ops import health
    assert "check_mt5_terminal" in health.__all__
    assert health._alerting("mt5_terminal:icm-demo", "fail")
