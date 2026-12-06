"""mt5-liveupdate (goldbot/ops/linux/mt5/mt5-liveupdate.sh), incident 2026-12-06: the broker pushed MT5 build 6380;
the terminal started its LiveUpdate updater and exited 0, systemd emptied the unit's cgroup and killed the updater, so
the update never landed and the terminal restarted 42 times (both ICM bridges down 404 min). The terminal unit's
ExecStopPost now runs the updater again inside the stop, as mt5, and waits for it; plus the install wiring."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "goldbot" / "ops" / "linux"
SCRIPT = LINUX / "mt5" / "mt5-liveupdate.sh"
UNITS = LINUX / "systemd"
HOOK = "/usr/local/libexec/goldbot/mt5-liveupdate.sh"


def _hash(install: str) -> str:
    """MT5's data-folder id: MD5 of the install path, upper-cased, in UTF-16LE (security review LOW-1)."""
    return hashlib.md5(f"C:\\MT5\\{install}".upper().encode("utf-16-le")).hexdigest().upper()


def _updater(install: str = "ICMarkets") -> str:
    return f"C:\\users\\mt5\\AppData\\Roaming\\MetaQuotes\\Terminal\\{_hash(install)}\\liveupdate\\terminal64.exe"


HASH = _hash("ICMarkets")
UPDATER = _updater()
# The layout of a real box log (icm2, logs/20261206.log, read 2026-12-06 through iconv and cat -A): code, level (0, 1,
# ...), time, SOURCE, message, CRLF. The updater line's source is `LiveUpdate` and its message starts `start "`; the
# build line's source is `Terminal`. Login in the Network line is fake.
STARTED = "OS\t0\t00:52:58.120\tTerminal\tMetaTrader 5 x64 build 6370 started for MetaQuotes Ltd."
LU = f'CJ\t0\t00:53:22.105\tLiveUpdate\tstart "{UPDATER}" /update /path:"C:\\MT5\\ICMarkets" /portable'
EXITED = "QS\t0\t00:53:22.900\tTerminal\tTerminal exit with code 0"
UPDATED = "LG\t0\t07:26:41.278\tTerminal\t3 files updated"
NEW = "OS\t0\t07:26:42.054\tTerminal\tMetaTrader 5 x64 build 6380 started for MetaQuotes Ltd."
NETWORK = "FS\t1\t00:51:38.824\tNetwork\t'demo-login': connection to ICMarketsSC-Demo lost"

needs_tools = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("iconv")) or os.geteuid() == 0,
                                 reason="needs bash + iconv, non-root")


def _box(tmp_path: Path, lines: list[str] | None, install: str = "ICMarkets", replace: bool = True,
         sleep_s: float = 0) -> tuple[Path, dict[str, str]]:
    """An install dir with terminal64.exe and today's UTF-16LE log; a fake wine that records its argv and (when
    `replace`) rewrites terminal64.exe as the real updater does."""
    root = tmp_path / "MT5"
    d = root / install
    (d / "logs").mkdir(parents=True)
    (d / "terminal64.exe").write_bytes(b"old build")
    os.utime(d / "terminal64.exe", (1_700_000_000, 1_700_000_000))
    if lines is not None:
        text = "\r\n".join(lines) + "\r\n"
        (d / "logs" / f"{time.strftime('%Y%m%d')}.log").write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
    wine = tmp_path / "wine"
    act = f'printf "new build, longer" > "{d}/terminal64.exe"' if replace else ":"
    wine.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> "{tmp_path}/wine.calls"\nsleep {sleep_s}\n{act}\n')
    wine.chmod(0o755)
    env = {**os.environ, "GOLDBOT_TEST": "1", "MT5_ROOT": str(root), "WINE": str(wine), "WAIT_S": "5",
           "SKIP_RUNNING_CHECK": "1", "EXIT_CODE": "exited", "EXIT_STATUS": "0"}
    return d, env


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)


def _calls(tmp_path: Path) -> list[list[str]]:
    f = tmp_path / "wine.calls"
    return [] if not f.exists() else [c.split("|")[:-1] for c in f.read_text().splitlines() if c]


@needs_tools
def test_an_exit_0_right_after_a_liveupdate_line_runs_the_updater_and_waits_for_the_new_exe(tmp_path):
    d, env = _box(tmp_path, [STARTED, LU, EXITED], sleep_s=1)
    r = _run(env, "stop-post")
    assert r.returncode == 0, r.stderr
    raw = (tmp_path / "wine.calls").read_text()
    assert raw == f"{UPDATER}|/update|/path:C:\\MT5\\ICMarkets|/portable|"     # the logged command, replayed exactly
    assert (d / "terminal64.exe").read_bytes() == b"new build, longer"
    assert "replaced" in r.stdout and "NOT" not in r.stdout


@needs_tools
@pytest.mark.parametrize("exit_env", [{"EXIT_CODE": "killed", "EXIT_STATUS": "TERM"},
                                      {"EXIT_CODE": "exited", "EXIT_STATUS": "1"},
                                      {"EXIT_CODE": "", "EXIT_STATUS": ""}],
                         ids=["stopped", "crashed", "not_from_systemd"])
def test_never_on_a_stop_a_crash_or_outside_the_unit(tmp_path, exit_env):
    _, env = _box(tmp_path, [STARTED, LU, EXITED])
    r = _run({**env, **exit_env}, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == []


@needs_tools
@pytest.mark.parametrize("lines", [[STARTED, EXITED], [STARTED, LU, EXITED, NEW], [], None],
                         ids=["no_liveupdate", "liveupdate_then_new_build_started", "empty_log", "no_log"])
def test_an_ordinary_exit_0_changes_nothing(tmp_path, lines):
    _, env = _box(tmp_path, lines)
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == [] and r.stdout == ""


@needs_tools
@pytest.mark.parametrize("bad", [
    LU.replace(HASH, "NOTAHASH"),
    LU.replace("\\liveupdate\\terminal64.exe", "\\liveupdate\\evil.exe"),
    LU.replace("C:\\users\\mt5\\AppData", "Z:\\tmp"),
    LU.replace("/update", "/update /x"),
    LU.replace("C:\\users", "Z:\\users"),
    LU.replace("C:\\users", "D:\\users"),
    LU.replace("\\users\\mt5\\", "\\users\\..\\"),
    LU.replace("\\users\\mt5\\", "\\users\\root\\"),
    LU.replace('\tLiveUpdate\tstart "', '\tLiveUpdate\tnote: start "'),
    LU.replace("\tLiveUpdate\t", "\tExperts\t"),
    LU.replace("\tLiveUpdate\t", "\tTerminal\t"),
    LU.replace("\tLiveUpdate\t", "\tExperts\tx\tLiveUpdate\t"),
    LU.replace("\tLiveUpdate\tstart", "\tTerminal\tLiveUpdate start"),        # the layout first assumed
    LU.replace("CJ\t0\t", "CJ\tx\t"),
    LU.replace(HASH, HASH.lower()),
], ids=["hash", "exe_name", "outside_appdata", "extra_flag", "drive_z", "drive_d", "dotdot_user", "other_user",
        "mid_line", "other_source", "terminal_source", "injected_columns", "assumed_layout", "bad_level",
        "lowercase_hash"])
def test_an_updater_line_in_any_other_form_is_not_run(tmp_path, bad):
    _, env = _box(tmp_path, [STARTED, bad, EXITED])
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == []
    assert "not in the known form" in r.stdout or r.stdout == "", r.stdout     # or not even seen as pending


@needs_tools
def test_an_updater_of_another_installs_data_folder_is_not_run(tmp_path):
    """The hash must be this install's (MD5 of the upper-cased path in UTF-16LE), not any 32 hex digits."""
    _, env = _box(tmp_path, [STARTED, LU.replace(HASH, _hash("Vantage247")), EXITED])
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == [] and "not this install's updater" in r.stdout


@needs_tools
def test_the_real_incident_hash_is_this_installs():
    assert _hash("ICMarkets") == "81CC3FB1178D0E3AD091A3F0C68D301E"   # the 2026-12-06 log line's folder


@needs_tools
def test_without_an_install_dir_a_box_with_two_installs_is_refused(tmp_path):
    """Code review MEDIUM-1: a vantage drop-in written before the hook has no ExecStopPost, so the template's
    no-argument hook would run in vantage-247's unit with vantage-demo's ICMarkets updater."""
    d, env = _box(tmp_path, [STARTED, LU, EXITED])
    (d.parent / "Vantage247").mkdir()
    (d.parent / "Vantage247" / "terminal64.exe").write_bytes(b"x")
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == [] and "more than one MT5 install" in r.stdout
    r2 = _run(env, "stop-post", "ICMarkets")                     # named explicitly: runs
    assert r2.returncode == 0 and len(_calls(tmp_path)) == 1


@needs_tools
@pytest.mark.parametrize("level", ["0", "1", "12"])
def test_the_real_layout_runs_the_updater_at_any_level_amid_other_sources(tmp_path, level):
    d, env = _box(tmp_path, [NETWORK, STARTED, LU.replace("CJ\t0\t", f"CJ\t{level}\t"), EXITED])
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == [[UPDATER, "/update", "/path:C:\\MT5\\ICMarkets", "/portable"]]
    assert (d / "terminal64.exe").read_bytes() == b"new build, longer"


@needs_tools
def test_an_update_for_another_install_is_not_run(tmp_path):
    _, env = _box(tmp_path, [STARTED, LU.replace("ICMarkets", "Vantage"), EXITED])
    r = _run(env, "stop-post")
    assert r.returncode == 0 and _calls(tmp_path) == [] and "another install" in r.stdout


@needs_tools
def test_a_second_install_updates_its_own_dir_not_icmarkets(tmp_path):
    """Terminal paths differ per box (ADR 0062): the drop-in passes the install dir."""
    line = LU.replace("C:\\MT5\\ICMarkets", "C:\\MT5\\Vantage247").replace(UPDATER, _updater("Vantage247"))
    d, env = _box(tmp_path, [STARTED, line, EXITED], install="Vantage247")
    r = _run(env, "stop-post", "Vantage247")
    assert r.returncode == 0, r.stderr
    assert _calls(tmp_path) == [[_updater("Vantage247"), "/update", "/path:C:\\MT5\\Vantage247", "/portable"]]
    assert (d / "terminal64.exe").read_bytes() == b"new build, longer"


@needs_tools
def test_a_path_matched_in_any_case_and_without_portable_is_replayed_as_logged(tmp_path):
    line = LU.replace('/path:"C:\\MT5\\ICMarkets" /portable', '/path:"c:\\mt5\\icmarkets"')
    _, env = _box(tmp_path, [STARTED, line, EXITED])
    assert _run(env, "stop-post").returncode == 0
    assert _calls(tmp_path) == [[UPDATER, "/update", "/path:C:\\MT5\\ICMarkets"]]


@needs_tools
def test_an_updater_that_does_not_replace_the_exe_is_said_and_never_blocks_the_restart(tmp_path):
    _, env = _box(tmp_path, [STARTED, LU, EXITED], replace=False)
    r = _run(env, "stop-post")
    assert r.returncode == 0 and "NOT replaced" in r.stdout and len(_calls(tmp_path)) == 1


@needs_tools
def test_a_hung_updater_is_waited_for_at_most_wait_s(tmp_path):
    _, env = _box(tmp_path, [STARTED, LU, EXITED], replace=False, sleep_s=30)
    t0 = time.monotonic()
    r = _run({**env, "WAIT_S": "2"}, "stop-post")
    assert r.returncode == 0 and time.monotonic() - t0 < 15
    assert "still runs after 2 s" in r.stdout


@needs_tools
def test_apply_is_the_same_update_by_hand_without_the_exit_gate(tmp_path):
    d, env = _box(tmp_path, [STARTED, LU, EXITED])
    env = {k: v for k, v in env.items() if k not in ("EXIT_CODE", "EXIT_STATUS")}
    r = _run(env, "apply")
    assert r.returncode == 0 and (d / "terminal64.exe").read_bytes() == b"new build, longer"
    _, env2 = _box(tmp_path / "b", [STARTED, EXITED])
    r2 = _run(env2, "apply")
    assert r2.returncode == 2 and "nothing to do" in r2.stdout


@needs_tools
@pytest.mark.parametrize("lines,out", [([STARTED, LU, EXITED, STARTED, LU, EXITED], "2 1"),
                                       ([STARTED, LU, EXITED, NEW], "0 0"), ([STARTED], "0 0"), (None, "0 0"),
                                       # code review LOW-3: starts before the build changed have landed
                                       ([STARTED, LU, EXITED, NEW, LU.replace("6370", "6390"), EXITED], "1 1"),
                                       ([STARTED, LU, EXITED, NEW, STARTED.replace("6370", "6380"), LU], "1 1"),
                                       # an injected line is neither a start nor pending
                                       ([STARTED, LU.replace("\tLiveUpdate\t", "\tExperts\t")], "0 0"),
                                       # the real night: network noise, the loop, then the update landing
                                       ([NETWORK, STARTED, LU, EXITED, STARTED, LU, EXITED], "2 1"),
                                       ([NETWORK, STARTED, LU, EXITED, UPDATED, NEW], "0 0")],
                         ids=["loop", "landed", "no_update", "no_log", "landed_then_new", "same_build_restart",
                              "injected", "real_loop", "real_landed"])
def test_status_counts_liveupdates_and_says_whether_one_is_pending(tmp_path, lines, out):
    _, env = _box(tmp_path, lines)
    r = _run(env, "status")
    assert r.returncode == 0 and r.stdout.strip() == out


@needs_tools
def test_status_without_a_log_dir_is_unknown(tmp_path):
    env = {**os.environ, "GOLDBOT_TEST": "1", "MT5_ROOT": str(tmp_path / "none")}
    assert _run(env, "status").stdout.strip() == "-1 -1"


@needs_tools
@pytest.mark.parametrize("args", [(), ("bogus",), ("stop-post", "../x"), ("status", "a b")])
def test_bad_arguments_are_refused(tmp_path, args):
    _, env = _box(tmp_path, [STARTED, LU, EXITED])
    r = _run(env, *args)
    assert _calls(tmp_path) == []
    assert r.returncode == (0 if args[:1] == ("stop-post",) else 2)


def test_test_overrides_are_ignored_outside_tests():
    src = SCRIPT.read_text()
    assert 'if [ "${GOLDBOT_TEST:-}" != 1 ]; then unset MT5_ROOT WINE WAIT_S SKIP_RUNNING_CHECK; fi' in src


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_clean():
    subprocess.run(["shellcheck", str(SCRIPT)], check=True)


# ------------------------------------------------------------------------------------------------ unit and installs
def _directives(unit: str, key: str) -> list[str]:
    return [ln.split("=", 1)[1].strip() for ln in unit.splitlines() if ln.startswith(f"{key}=")]


def test_the_terminal_unit_runs_the_hook_as_mt5_after_every_stop_and_bounds_it():
    unit = (UNITS / "goldbot-mt5-terminal@.service").read_text()
    # '-': a hook failure never fails the unit; no '+' or '!': it runs as User=mt5, never root
    assert _directives(unit, "ExecStopPost") == [f"-{HOOK} stop-post"]
    assert _directives(unit, "User") == ["mt5"]
    assert _directives(unit, "TimeoutStopSec") == ["90s"]
    wait = int(next(ln for ln in SCRIPT.read_text().splitlines() if ln.startswith("WAIT_S=")).split(":-")[1][:-1])
    assert wait < 90                                                       # the hook ends before systemd's timeout


def test_a_second_install_drop_in_scopes_the_hook_to_its_dir(tmp_path):
    env = {**os.environ, "GOLDBOT_TEST": "1", "GOLDBOT_DROPIN_ROOT": str(tmp_path)}
    subprocess.run(["bash", str(LINUX / "mt5-instance.sh"), "vantage-247", "Vantage247", "8766", "--beside",
                    "vantage-demo", "ICMarkets"], env=env, check=True, capture_output=True)
    term = (tmp_path / "goldbot-mt5-terminal@vantage-247.service.d" / "goldbot-instance.conf").read_text()
    assert f"ExecStopPost=\nExecStopPost=-{HOOK} stop-post Vantage247\n" in term + "\n"
    sib = (tmp_path / "goldbot-mt5-terminal@vantage-demo.service.d" / "goldbot-instance.conf").read_text()
    assert f"ExecStopPost=-{HOOK} stop-post ICMarkets" in sib


@pytest.mark.parametrize("script,line", [
    ("mt5_bootstrap.sh", f'install -m 755 -o root -g root "$OPS/mt5/mt5-liveupdate.sh" {HOOK}'),
    ("mt5-second-terminal.sh", f'install -m 755 -o root -g root "$HERE/mt5/mt5-liveupdate.sh" {HOOK}'),
    ("mt5-box-upgrade.sh", 'install -m 755 -o root -g root "$ops/mt5/mt5-liveupdate.sh" "$LIBEXEC/mt5-liveupdate.sh"'),
])
def test_every_installer_puts_the_hook_root_owned_in_libexec(script, line):
    assert line in (LINUX / script).read_text()
