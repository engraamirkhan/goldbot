"""Health `checkout_drift:mt5:<name>` (goldbot/ops/checks/checkout_drift.py) and its box half
goldbot/ops/linux/goldbot-drift-report.sh (incident 2026-12-01 prevention, MT5 boxes).

Route: health has never used ssh from the brain to the boxes, and the brain's tunnel key cannot run a command
(`restrict,port-forwarding,...,command="/bin/false"`). A second key, forced to the read-only report command, runs it
as mt5 on each box; the brain reads one fixed-format JSON line over aliases in its own ssh config (hosts never in the
repo). No file in BRIDGE_FILES_RE changes, so a deploy restarts no bridge. WARN and told; never FAIL."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
                 "head_age_s": r["head_age_s"]} and r["head_age_s"] >= 0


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


class _Run:
    def __init__(self, out: str = "", code: int = 0, err: str = "Connection to 192.0.2.1 refused") -> None:
        self.out, self.code, self.err = out, code, err
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kw: Any) -> Any:
        self.calls.append(argv)
        return SimpleNamespace(returncode=self.code, stdout=self.out, stderr=self.err)


def test_the_ssh_call_is_batch_strict_and_by_alias(tmp_path):
    run = _Run(_line())
    C.fetch_report("goldbot-drift-icm-demo", tmp_path / "drift.conf", run=run)
    argv = run.calls[0]
    assert argv[0] == "ssh" and argv[-1] == "goldbot-drift-icm-demo" and argv[-2] == "--"
    for opt in ("BatchMode=yes", "StrictHostKeyChecking=yes"):
        assert opt in argv
    assert "-F" in argv and str(tmp_path / "drift.conf") in argv


def test_ssh_failure_warns_without_its_stderr(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "DRIFT_SSH_CONFIG", _cfg(tmp_path, "goldbot-drift-icm-demo"))
    monkeypatch.setattr(C, "_run", _Run(code=255))
    C._MT5_CACHE.clear()
    out = C.check_checkout_drift_mt5(SimpleNamespace(state_dir=tmp_path, now=NOW))  # type: ignore[arg-type]
    assert out is not None and [c.status for c in out] == ["warn"]
    assert "can't check" in out[0].reason and "192.0.2.1" not in out[0].reason and "exit 255" in out[0].reason


def test_results_are_cached_between_polls(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "DRIFT_SSH_CONFIG", _cfg(tmp_path, "goldbot-drift-icm-demo", "goldbot-drift-vantage-demo"))
    run = _Run(_line())
    monkeypatch.setattr(C, "_run", run)
    C._MT5_CACHE.clear()
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=NOW)
    first = C.check_checkout_drift_mt5(ctx)
    assert first is not None and [c.name for c in first] == ["checkout_drift:mt5:icm-demo",
                                                             "checkout_drift:mt5:vantage-demo"]
    C.check_checkout_drift_mt5(ctx)
    assert len(run.calls) == 2                                          # one ssh per box per REFRESH_S
    monkeypatch.setattr(C, "_monotonic", lambda: 10**9)
    C.check_checkout_drift_mt5(ctx)
    assert len(run.calls) == 4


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
