"""Health `checkout_drift:mt5:<name>` (goldbot/ops/checks/checkout_drift.py) and its box half
goldbot/ops/linux/goldbot-drift-report.sh (incident 2026-12-01 prevention, MT5 boxes).

Route: health has never used ssh from the brain to the boxes, and the brain's tunnel key cannot run a command
(`restrict,port-forwarding,...,command="/bin/false"`). A second key, forced to the read-only report command, runs it
as mt5 on each box; the brain reads one fixed-format JSON line over aliases in its own ssh config (hosts never in the
repo). No file in BRIDGE_FILES_RE changes, so a deploy restarts no bridge. WARN and told; never FAIL."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.ops.checks import checkout_drift as C

SCRIPT = Path(__file__).resolve().parents[1] / "goldbot" / "ops" / "linux" / "goldbot-drift-report.sh"
NOW = pd.Timestamp("2026-12-03 12:00", tz="UTC")
A, B = "a" * 40, "b" * 40


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def box(tmp_path: Path) -> Path:
    """A temp checkout laid out as an MT5 box's /opt/goldbot."""
    r = tmp_path / "opt-goldbot"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "a.py").write_text("x = 1\n")
    (r / ".gitignore").write_text("state/\n")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "one")
    (r / "state").mkdir()
    return r


def _record(box: Path, *records: dict[str, str]) -> None:
    (box / "state" / "deploys.jsonl").write_text(
        "".join(json.dumps({"ts": "2026-12-01T10:00:00Z", "role": "mt5", "from": "", "to": "", "detail": "x", **r})
                + "\n" for r in records), encoding="utf-8")


def _report(box: Path, *, original_command: str | None = None) -> dict[str, Any]:
    env = {"PATH": os.environ["PATH"], "GOLDBOT_DRIFT_ROOT": str(box)}
    if original_command is not None:
        env["SSH_ORIGINAL_COMMAND"] = original_command
    out = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=True).stdout
    lines = out.splitlines()
    assert len(lines) == 1, out
    return dict(json.loads(lines[0]))


# ------------------------------------------------------------------ the box half (bash, on a temp repo)
def test_report_clean_and_deployed(box):
    head = _git(box, "rev-parse", "HEAD")
    _record(box, {"result": "deployed", "to": head})
    r = _report(box)
    assert r == {"v": 1, "head": head, "expected": head, "why": "deployed", "changed": 0,
                 "head_age_s": r["head_age_s"], "terms": []} and r["head_age_s"] >= 0   # no terminal units here


def test_report_counts_tracked_changes_and_never_names_them(box):
    _record(box, {"result": "deployed", "to": _git(box, "rev-parse", "HEAD")})
    (box / "a.py").write_text("x = 2\n")
    (box / "untracked-secret-name.txt").write_text("not drift\n")
    line = json.dumps(_report(box))
    assert json.loads(line)["changed"] == 1 and "a.py" not in line and "untracked" not in line


@pytest.mark.parametrize(("records", "why", "expected"), [
    ([{"result": "rolled_back", "from": A, "to": B}], "restored", A),
    ([{"result": "deployed", "to": A}, {"result": "refused", "from": A, "to": B}], "deployed", A),
    ([{"result": "deployed", "to": A}, {"result": "failed", "from": A, "to": B}], "failed", ""),
    ([{"result": "deployed", "to": "not-a-sha; rm -rf /"}], "no_sha", ""),
    ([], "no_record", "")])
def test_report_follows_goldbot_deploys_rule(box, records, why, expected):
    if records:
        _record(box, *records)
    r = _report(box)
    assert (r["why"], r["expected"]) == (why, expected)


def test_report_ignores_the_client_command(box):
    _record(box, {"result": "deployed", "to": _git(box, "rev-parse", "HEAD")})
    assert _report(box, original_command="touch pwned; cat /etc/passwd")["why"] == "deployed"
    assert not (box / "pwned").exists()


def test_report_writes_nothing(box):
    _record(box, {"result": "deployed", "to": _git(box, "rev-parse", "HEAD")})
    (box / "a.py").touch()
    index = box / ".git" / "index"
    before = (index.stat().st_mtime_ns, index.read_bytes())
    _report(box)
    assert (index.stat().st_mtime_ns, index.read_bytes()) == before


def test_report_outside_a_repository_says_git_error(tmp_path):
    (tmp_path / "state").mkdir()
    r = _report(tmp_path)
    assert r["why"] == "git_error" and r["head"] == ""


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_report_script_passes_shellcheck():
    subprocess.run(["shellcheck", str(SCRIPT)], check=True)


def test_no_bridge_file_changes():
    """Deployable in market hours: neither half is a bridge file (goldbot/ops/bridge_files.py)."""
    from goldbot.ops.bridge_files import BRIDGE_FILES_RE
    for f in ("goldbot/ops/linux/goldbot-drift-report.sh", "goldbot/ops/checks/checkout_drift.py",
              "goldbot/ops/linux/mt5_bootstrap.sh", "goldbot/ops/health.py"):
        assert not re.match(BRIDGE_FILES_RE, f), f


# ------------------------------------------------------------------ the brain half
def _cfg(tmp_path: Path, *hosts: str) -> Path:
    p = tmp_path / "drift.conf"
    p.write_text("".join(f"Host {h}\n  HostName 192.0.2.1\n  User mt5\n" for h in hosts)
                 + "Host *\n  BatchMode yes\n", encoding="utf-8")
    return p


def test_aliases_are_read_from_host_lines_only(tmp_path):
    p = _cfg(tmp_path, "goldbot-drift-icm-demo", "goldbot-drift-vantage-demo", "other-box")
    assert C.drift_aliases(p) == ["goldbot-drift-icm-demo", "goldbot-drift-vantage-demo"]
    assert C.drift_aliases(tmp_path / "missing.conf") == []


def _line(**kw: Any) -> str:
    r = {"v": 1, "head": A, "expected": A, "why": "deployed", "changed": 0, "head_age_s": 86_400, **kw}
    return json.dumps(r)


@pytest.mark.parametrize(("kw", "status", "words"), [
    ({}, "ok", "= last deployed"),
    ({"changed": 2}, "warn", "2 tracked change(s)"),
    ({"head": B}, "warn", "not the last deployed"),
    ({"head": B, "head_age_s": 120}, "ok", "deploy in progress"),
    ({"head": B, "why": "failed", "expected": ""}, "ok", "not compared"),
    ({"why": "git_error", "head": "", "changed": -1}, "warn", "can't check"),
    ({"changed": -1}, "warn", "can't check")])
def test_judge_report(kw, status, words):
    c = C.judge_report("icm-demo", _line(**kw))
    assert c.name == "checkout_drift:mt5:icm-demo" and c.status == status and words in c.reason, c


@pytest.mark.parametrize("line", ["", "not json", json.dumps({"v": 2}), _line(head="x" * 40),
                                  _line(why="evil\nline"), _line(changed="1"), "a" * 5000])
def test_a_malformed_report_warns_and_echoes_nothing(line):
    c = C.judge_report("icm-demo", line)
    assert c.status == "warn" and "can't check" in c.reason and "evil" not in c.reason and "xxxx" not in c.reason


class _Stdout:
    """ssh's stdout: the report, then EOF; with `block`, read waits until the process is killed (a hung box)."""

    def __init__(self, out: bytes, block: bool, killed: threading.Event) -> None:
        self._buf = io.BytesIO(out)
        self._block, self._killed = block, killed
        self.reads: list[int] = []

    def read(self, n: int = -1) -> bytes:
        self.reads.append(n)
        if self._block:
            self._killed.wait(5)
            return b""
        return self._buf.read(n)

    def close(self) -> None:
        pass


class _Proc:
    """A Popen stand-in that behaves like ssh at teardown (live 2026-12-01: exit -9 on random boxes): stdout reaches
    EOF before the process has exited; it exits `delay` s later with `code`, or never (`hang`). kill() makes it exit
    -9 at once. poll() is None until it has exited, as Popen's is."""

    def __init__(self, out: bytes, code: int, delay: float = 0.2, hang: bool = False, block: bool = False) -> None:
        self._kill_evt = threading.Event()
        self.stdout = _Stdout(out, block, self._kill_evt)
        self.returncode: int | None = None
        self._code, self._delay, self._hang = code, delay, hang
        self.killed = False
        self.waits: list[float | None] = []
        self.events: list[str] = []

    @property
    def reads(self) -> list[int]:
        return self.stdout.reads

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.events.append("kill")
        self._kill_evt.set()
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        self.events.append("wait")
        if self.returncode is not None:
            return self.returncode
        if self._hang or (timeout is not None and timeout < self._delay):
            raise subprocess.TimeoutExpired("ssh", timeout or 0)
        self.returncode = self._code
        return self._code


class _Spawn:
    """Records each ssh argv and Popen keywords; one (stdout bytes, exit code) or exception per alias."""

    def __init__(self, out: bytes = b"", code: int = 0, per_alias: dict[str, Any] | None = None) -> None:
        self.out, self.code, self.per_alias = out, code, per_alias or {}
        self.calls: list[list[str]] = []
        self.kw: list[dict[str, Any]] = []
        self.procs: list[_Proc] = []

    def __call__(self, argv: list[str], **kw: Any) -> _Proc:
        self.calls.append(argv)
        self.kw.append(kw)
        got = self.per_alias.get(argv[-1], (self.out, self.code))
        if isinstance(got, BaseException):
            raise got
        proc = got if isinstance(got, _Proc) else _Proc(*got)
        self.procs.append(proc)
        return proc


def _ok_line() -> bytes:
    return _line().encode("ascii")


def _poll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawn: _Spawn, *names: str) -> list[Any]:
    monkeypatch.setattr(C, "DRIFT_SSH_CONFIG", _cfg(tmp_path, *(f"goldbot-drift-{n}" for n in names)))
    monkeypatch.setattr(C, "_spawn", spawn)
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    out = C.check_checkout_drift_mt5(ctx)
    assert out is not None
    return out


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    C._MT5_CACHE.clear()


def test_the_ssh_call_is_batch_strict_by_alias_and_bytes_without_stderr(tmp_path):
    """Security I1 (forwardings, agent, local command, control master, host key updates off) and M1 (bytes, no
    stderr: a Latin-1 sshd banner can never be decoded)."""
    spawn = _Spawn(_ok_line())
    C.fetch_report("goldbot-drift-icm-demo", tmp_path / "drift.conf", spawn=spawn)
    argv, kw = spawn.calls[0], spawn.kw[0]
    assert argv[0] == "ssh" and argv[-1] == "goldbot-drift-icm-demo" and argv[-2] == "--"
    for opt in ("BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes", "ForwardAgent=no",
                "PermitLocalCommand=no", "ControlPath=none", "UpdateHostKeys=no",
                "ForkAfterAuthentication=no", "ProxyCommand=none"):   # security L1 on 34da6667
        assert opt in argv, opt
    assert "-F" in argv and str(tmp_path / "drift.conf") in argv
    assert kw.get("stderr") is subprocess.DEVNULL and kw.get("stdout") is subprocess.PIPE
    assert kw.get("stdin") is subprocess.DEVNULL and not kw.get("text") and "encoding" not in kw


def test_ssh_failure_warns_without_its_stderr(tmp_path, monkeypatch):
    out = _poll(tmp_path, monkeypatch, _Spawn(code=255), "icm-demo")
    assert [c.status for c in out] == ["warn"]
    assert "can't check" in out[0].reason and "192.0.2.1" not in out[0].reason and "exit 255" in out[0].reason


def test_non_utf8_stdout_is_one_malformed_warn_not_a_fail(tmp_path, monkeypatch):
    """Security M1: one non-UTF-8 byte raised UnicodeDecodeError out of fetch_report; _guarded made it a FAIL."""
    out = _poll(tmp_path, monkeypatch, _Spawn(b'{"v":1,"head":"\xff\xfe"}\n'), "icm-demo")
    assert [(c.name, c.status) for c in out] == [("checkout_drift:mt5:icm-demo", "warn")]
    assert "malformed" in out[0].reason


def test_non_utf8_stderr_never_reaches_the_check(tmp_path, monkeypatch):
    spawn = _Spawn(_ok_line())
    out = _poll(tmp_path, monkeypatch, spawn, "icm-demo")
    assert spawn.kw[0]["stderr"] is subprocess.DEVNULL                  # the banner goes nowhere
    assert [c.status for c in out] == ["ok"]


def test_one_bad_box_among_good_ones_gives_one_warn(tmp_path, monkeypatch):
    spawn = _Spawn(_ok_line(), per_alias={"goldbot-drift-b": RuntimeError("boom"),
                                          "goldbot-drift-c": (b"\x80\x81", 0)})
    out = _poll(tmp_path, monkeypatch, spawn, "a", "b", "c", "d")
    assert [(c.name.rsplit(":", 1)[1], c.status) for c in out] == [("a", "ok"), ("b", "warn"), ("c", "warn"),
                                                                   ("d", "ok")]
    assert "RuntimeError" in out[1].reason and "boom" not in out[1].reason


def test_an_oversized_report_is_read_to_one_byte_over_the_cap_and_killed(tmp_path, monkeypatch):
    """Security L1: a hostile box cannot stream gigabytes into the Telegram process."""
    spawn = _Spawn(b"a" * (10 * C.MAX_REPORT_BYTES))
    out = _poll(tmp_path, monkeypatch, spawn, "icm-demo")
    assert [c.status for c in out] == ["warn"] and "over" in out[0].reason
    assert spawn.procs[0].reads == [C.MAX_REPORT_BYTES + 1] and spawn.procs[0].killed


def test_ssh_still_tearing_down_after_eof_is_waited_for_not_killed(tmp_path, monkeypatch):
    """Live 2026-12-01: the report arrived, stdout hit EOF, and ssh was killed while it was still exiting, so 1-2
    random boxes per run read "exit -9". After EOF the check waits for the exit and judges the waited code."""
    procs = {f"goldbot-drift-{n}": _Proc(_ok_line(), 0, delay=0.5) for n in ("a", "b", "c")}
    out = _poll(tmp_path, monkeypatch, _Spawn(per_alias=procs), "a", "b", "c")
    assert [c.status for c in out] == ["ok", "ok", "ok"], [c.reason for c in out]
    assert not any(p.killed for p in procs.values())
    assert all(p.waits and p.waits[0] == C.EXIT_WAIT_S for p in procs.values())


def test_a_nonzero_exit_after_eof_is_still_a_failure(tmp_path, monkeypatch):
    proc = _Proc(b"", 255, delay=0.1)
    out = _poll(tmp_path, monkeypatch, _Spawn(per_alias={"goldbot-drift-a": proc}), "a")
    assert out[0].status == "warn" and "exit 255" in out[0].reason and not proc.killed


def test_ssh_that_never_exits_after_eof_is_killed_and_warns(tmp_path, monkeypatch):
    proc = _Proc(_ok_line(), 0, hang=True)
    out = _poll(tmp_path, monkeypatch, _Spawn(per_alias={"goldbot-drift-a": proc}), "a")
    assert out[0].status == "warn" and "did not exit" in out[0].reason and proc.killed


def test_over_the_cap_is_killed_at_once_without_waiting_for_it(tmp_path, monkeypatch):
    proc = _Proc(b"a" * (C.MAX_REPORT_BYTES + 1), 0, hang=True)
    out = _poll(tmp_path, monkeypatch, _Spawn(per_alias={"goldbot-drift-a": proc}), "a")
    assert out[0].status == "warn" and "over" in out[0].reason and proc.killed
    assert proc.events[0] == "kill"                                     # no grace for a box that streams


def test_a_hung_read_is_killed_by_the_timer_and_says_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "SSH_TIMEOUT_S", 0.2)
    proc = _Proc(b"", 0, hang=True, block=True)
    out = _poll(tmp_path, monkeypatch, _Spawn(per_alias={"goldbot-drift-a": proc}), "a")
    assert out[0].status == "warn" and "timed out" in out[0].reason and "exit -9" not in out[0].reason
    assert proc.killed


def test_failures_are_cached_too(tmp_path, monkeypatch):
    spawn = _Spawn(code=255)
    _poll(tmp_path, monkeypatch, spawn, "icm-demo")
    C.check_checkout_drift_mt5(SimpleNamespace(state_dir=tmp_path, now=NOW))  # type: ignore[arg-type]
    assert len(spawn.calls) == 1


def test_results_are_cached_between_polls(tmp_path, monkeypatch):
    spawn = _Spawn(_ok_line())
    first = _poll(tmp_path, monkeypatch, spawn, "icm-demo", "vantage-demo")
    assert [c.name for c in first] == ["checkout_drift:mt5:icm-demo", "checkout_drift:mt5:vantage-demo"]
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    C.check_checkout_drift_mt5(ctx)
    assert len(spawn.calls) == 2                                        # one ssh per box per REFRESH_S
    monkeypatch.setattr(C, "_monotonic", lambda: 10**9)
    C.check_checkout_drift_mt5(ctx)
    assert len(spawn.calls) == 4


def test_judge_report_takes_bytes_and_refuses_non_ascii():
    assert C.judge_report("x", _ok_line()).status == "ok"
    assert C.judge_report("x", _line(why="deployed").encode() + b"\xc3\xa9").status == "warn"


def test_absent_without_the_drift_ssh_config(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "DRIFT_SSH_CONFIG", tmp_path / "missing.conf")
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    assert not C.drift_installed(ctx)
    assert C.check_checkout_drift_mt5(ctx) is None


@pytest.mark.parametrize("kw", [{}, {"changed": 3}, {"head": B}, {"why": "git_error", "head": "", "changed": -1}])
def test_never_fails(kw):
    assert C.judge_report("x", _line(**kw)).status != "fail"


def test_registered_and_tells_the_owner():
    from goldbot.ops import health
    assert "check_checkout_drift_mt5" in health.__all__
    assert health._alerting("checkout_drift:mt5:icm-demo", "warn")


def test_the_bootstrap_installs_the_report_and_a_forced_command_key():
    text = (SCRIPT.parent / "mt5_bootstrap.sh").read_text(encoding="utf-8")
    assert 'install -m 755 -o root -g root "$OPS/goldbot-drift-report.sh" /usr/local/bin/goldbot-drift-report' in text
    assert "goldbot-mt5-authorize-drift" in text
    assert 'restrict,command=\\"/usr/local/bin/goldbot-drift-report\\"' in text


# ------------------------------------------------------------------ the two key wrappers (security M2, L2)
BOOT = SCRIPT.parent / "mt5_bootstrap.sh"
PREFIX = "AAAAC3NzaC1lZDI1NTE5AAAAI"
TUNNEL_KEY = f"ssh-ed25519 {PREFIX}{'T' * 43} goldbot@brain"
DRIFT_KEY = f"ssh-ed25519 {PREFIX}{'D' * 43} goldbot-drift@brain"
OTHER = f"ssh-ed25519 {PREFIX}{'O' * 43} owner@laptop"


def _wrapper(name: str) -> str:
    text = BOOT.read_text(encoding="utf-8")
    m = re.search(rf"cat > /usr/local/bin/{re.escape(name)} <<'WRAP'\n(.*?)\nWRAP\n", text, re.S)
    assert m is not None, name
    return m.group(1)


@pytest.fixture
def mt5_home(tmp_path: Path) -> tuple[Path, Path]:
    """A fake mt5 home and a PATH whose `sudo -u mt5 -H <cmd...>` runs <cmd> with HOME there."""
    home = tmp_path / "home-mt5"
    (home / ".ssh").mkdir(parents=True)
    binp = tmp_path / "bin"
    binp.mkdir()
    sudo = binp / "sudo"
    sudo.write_text('#!/bin/sh\n[ "$1" = -u ] && [ "$2" = mt5 ] && [ "$3" = -H ] || exit 99\nshift 3\n'
                    f'HOME="{home}" exec "$@"\n')
    sudo.chmod(0o755)
    return home, binp


def _authorize(mt5_home: tuple[Path, Path], name: str, *args: str) -> subprocess.CompletedProcess[str]:
    home, binp = mt5_home
    script = binp.parent / f"{name}.sh"
    script.write_text(_wrapper(name))
    env = {"PATH": f"{binp}:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env, timeout=20)


def _keys(mt5_home: tuple[Path, Path]) -> list[str]:
    f = mt5_home[0] / ".ssh" / "authorized_keys"
    return f.read_text().splitlines() if f.exists() else []


def _seed(mt5_home: tuple[Path, Path]) -> None:
    (mt5_home[0] / ".ssh" / "authorized_keys").write_text(
        f'restrict,port-forwarding,permitopen="127.0.0.1:8765",command="/bin/false" {TUNNEL_KEY}\n{OTHER}\n')


@pytest.mark.parametrize("name", ["goldbot-mt5-authorize", "goldbot-mt5-authorize-drift"])
@pytest.mark.parametrize("key", ["ssh-ed25519 AAAA", f"ssh-ed25519 {PREFIX}{'T' * 42}",
                                 f"ssh-ed25519 {PREFIX}{'T' * 44}", f"ssh-ed25519 {PREFIX[:-1]}J{'T' * 43}",
                                 "ssh-ed25519 " + "A" * 68])
def test_a_short_long_or_wrong_body_is_refused_and_nothing_is_removed(mt5_home, name, key):
    _seed(mt5_home)
    before = _keys(mt5_home)
    r = _authorize(mt5_home, name, key)
    assert r.returncode != 0 and "refused" in r.stdout, r
    assert _keys(mt5_home) == before


def test_the_drift_wrapper_refuses_the_tunnel_key(mt5_home):
    _seed(mt5_home)
    before = _keys(mt5_home)
    r = _authorize(mt5_home, "goldbot-mt5-authorize-drift", TUNNEL_KEY)
    assert r.returncode != 0 and "refused" in r.stdout and "tunnel" in r.stdout, r
    assert _keys(mt5_home) == before                                    # the bridge's tunnel line stands


def test_the_tunnel_wrapper_refuses_the_drift_key(mt5_home):
    _seed(mt5_home)
    assert _authorize(mt5_home, "goldbot-mt5-authorize-drift", DRIFT_KEY).returncode == 0
    before = _keys(mt5_home)
    r = _authorize(mt5_home, "goldbot-mt5-authorize", DRIFT_KEY)
    assert r.returncode != 0 and "refused" in r.stdout and "drift" in r.stdout, r
    assert _keys(mt5_home) == before


def test_the_drift_wrapper_adds_its_line_and_replaces_only_its_exact_key(mt5_home):
    _seed(mt5_home)
    assert _authorize(mt5_home, "goldbot-mt5-authorize-drift", DRIFT_KEY).returncode == 0
    assert _authorize(mt5_home, "goldbot-mt5-authorize-drift", DRIFT_KEY).returncode == 0    # idempotent
    keys = _keys(mt5_home)
    assert len(keys) == 3 and keys[0].endswith(TUNNEL_KEY) and keys[1] == OTHER
    assert keys[2] == f'restrict,command="/usr/local/bin/goldbot-drift-report" {DRIFT_KEY}'


def test_the_tunnel_wrapper_still_replaces_its_own_line(mt5_home):
    _seed(mt5_home)
    r = _authorize(mt5_home, "goldbot-mt5-authorize", TUNNEL_KEY, "8765", "8766")
    assert r.returncode == 0, r
    keys = _keys(mt5_home)
    assert len(keys) == 2 and keys[0] == OTHER and 'permitopen="127.0.0.1:8766"' in keys[1]
    assert keys[1].endswith(f'command="/bin/false" {TUNNEL_KEY}')


def test_drift_only_needs_a_full_commit_id():
    r = subprocess.run(["bash", str(BOOT), "--drift-only"], capture_output=True, text=True, timeout=20)
    assert r.returncode == 2 and "40-hex" in r.stdout and "--drift-only" in r.stdout


@pytest.mark.parametrize(("script", "ok", "words"), [
    ('printf "%s\\n" "$R"; exec 1>&-; sleep 0.3; exit 0', True, ""),                 # EOF, then a slow clean exit
    ('printf "%s\\n" "$R"; exec 1>&-; sleep 0.3; exit 3', False, "exit 3"),
    ('printf "%s\\n" "$R"; exec 1>&-; sleep 30', False, "did not exit"),
    ("yes a | head -c 100000", False, "over")])
def test_with_a_real_process(tmp_path, monkeypatch, script, ok, words):
    """The same paths with a real child process (Popen, a closed stdout, a delayed exit) in place of ssh."""
    monkeypatch.setattr(C, "EXIT_WAIT_S", 1.0)
    env = {**os.environ, "R": _line()}

    def spawn(argv: list[str], **kw: Any) -> Any:
        return subprocess.Popen(["sh", "-c", script], env=env, **kw)

    if ok:
        assert C.fetch_report("goldbot-drift-a", tmp_path / "drift.conf", spawn=spawn).strip() == _ok_line()
    else:
        with pytest.raises(C.CantCheck, match=words):
            C.fetch_report("goldbot-drift-a", tmp_path / "drift.conf", spawn=spawn)
