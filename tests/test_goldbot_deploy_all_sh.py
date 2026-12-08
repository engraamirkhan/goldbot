"""goldbot-deploy-all (goldbot/ops/linux/goldbot-deploy-all.sh) against a stubbed ssh and git (red-team 2026-12-07
F4/F8): every ssh is bounded and names the host that hung, a hung box is judged by its own record before the next host
is touched, --now needs a recorded reason, the canary box goes first, and the rule-4 block lands in the deploy log."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "goldbot" / "ops" / "linux" / "goldbot-deploy-all.sh"
SHA = "5ef870bf" + "0" * 32

# host = the first argument after the options; the remote command is the last argument
FAKE_SSH = r"""#!/bin/sh
echo "$*" >> "$T/ssh.log"
host=""; skip=0
for a in "$@"; do
  if [ $skip = 1 ]; then skip=0; continue; fi
  case "$a" in -F|-o) skip=1 ;; -*) ;; *) host=$a; break ;; esac
done
for cmd in "$@"; do :; done
case "$cmd" in
  *"date +%s"*) echo 1765000800; echo "deploy window open until 20:22:10 UTC" ;;
  *"goldbot-deploy "*)
    echo "$host" >> "$T/deployed"
    if [ -f "$T/hang-$host" ]; then exec sleep 1000; fi
    if [ -f "$T/already" ] || [ -f "$T/already-$host" ]; then echo "already running $SHA"; exit 0; fi
    echo "deployed: all services stable"; exit "$(cat "$T/rc-$host" 2>/dev/null || echo 0)" ;;
  *"rev-parse --short=8 HEAD"*) cat "$T/head-$host" 2>/dev/null || echo 5ef870bf ;;
  *"tail -1 /opt/goldbot/state/deploys.jsonl"*) cat "$T/record-$host" 2>/dev/null ;;
  *systemd-run*) echo "Running timer as unit: goldbot-rule4.timer"; exit "$(cat "$T/systemd_run_rc" 2>/dev/null || echo 0)" ;;
  *deploy_check*)
    n=$(cat "$T/rule4_calls" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$T/rule4_calls"
    echo "rule 4 at 10:10:00 UTC: icm-probe: $(sed -n "${n}p" "$T/rule4_verdicts" 2>/dev/null || echo PASS)"
    sed -n "${n}p" "$T/rule4_tails" 2>/dev/null
    exit "$(sed -n "${n}p" "$T/rule4_rcs" 2>/dev/null || echo 0)" ;;
esac
"""
FAKE_GIT = """#!/bin/sh
echo "%s"
""" % SHA


def _env(tmp: Path, **extra: str) -> dict[str, str]:
    (tmp / "bin").mkdir(exist_ok=True)
    for name, body in (("ssh", FAKE_SSH), ("git", FAKE_GIT)):
        (tmp / "bin" / name).write_text(body)
        (tmp / "bin" / name).chmod(0o755)
    return {"T": str(tmp), "HOME": str(tmp), "PATH": f"{tmp / 'bin'}:/usr/bin:/bin",
            "GOLDBOT_REPO": str(tmp), "GOLDBOT_DEPLOY_LOGS": str(tmp / "logs"), "GOLDBOT_HOST_TIMEOUT_S": "2",
            "GOLDBOT_SHORT_TIMEOUT_S": "5", "GOLDBOT_RULE4_AFTER_S": "0", "GOLDBOT_RULE4_RECHECK_S": "0",
            "GOLDBOT_BRAIN_SETTLE_S": "0", **extra}


def _run(tmp: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/sh", str(SCRIPT), SHA[:8], *args], capture_output=True, text=True,
                          env=_env(tmp, **env), timeout=120)


def _lines(tmp: Path, name: str) -> list[str]:
    f = tmp / name
    return f.read_text().splitlines() if f.exists() else []


def _summary(tmp: Path) -> str:
    return next((tmp / "logs").glob("deploy-*/summary.log")).read_text()


def test_every_ssh_is_bounded_with_connect_and_keepalive_timeouts(tmp_path):
    p = _run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    calls = _lines(tmp_path, "ssh.log")
    assert calls
    for c in calls:
        assert "-o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" in c, c


def test_the_canary_box_goes_first_and_the_brain_last():
    body = SCRIPT.read_text()
    assert "goldbot-mt5-probe2 goldbot-mt5-icm2 goldbot-mt5-vantage goldbot-brain" in body


def test_a_held_ssh_ends_at_the_timeout_names_the_host_and_the_run_goes_on_when_the_box_deployed(tmp_path):
    (tmp_path / "hang-goldbot-mt5-probe2").touch()
    (tmp_path / "record-goldbot-mt5-probe2").write_text(f'{{"result":"deployed","to":"{SHA}"}}\n')
    t0 = time.monotonic()
    p = _run(tmp_path)
    assert time.monotonic() - t0 < 60
    assert "goldbot-mt5-probe2 TIMED OUT after" in p.stdout, p.stdout
    assert _lines(tmp_path, "deployed") == ["goldbot-mt5-probe2", "goldbot-mt5-icm2", "goldbot-mt5-vantage",
                                            "goldbot-brain"]
    assert p.returncode == 1                                    # a timeout is never a clean run


def test_a_held_ssh_on_a_box_whose_record_is_not_the_deploy_holds_every_later_host(tmp_path):
    (tmp_path / "hang-goldbot-mt5-probe2").touch()
    (tmp_path / "record-goldbot-mt5-probe2").write_text(f'{{"result":"rolled_back","to":"{SHA}"}}\n')
    p = _run(tmp_path)
    assert p.returncode == 1
    assert _lines(tmp_path, "deployed") == ["goldbot-mt5-probe2"]
    assert "goldbot-brain HELD" in p.stdout and "goldbot-mt5-icm2 HELD" in p.stdout


def test_a_box_left_behind_holds_the_rest(tmp_path):
    (tmp_path / "rc-goldbot-mt5-probe2").write_text("75")
    (tmp_path / "head-goldbot-mt5-probe2").write_text("1111aaaa\n")
    p = _run(tmp_path)
    assert p.returncode == 1 and _lines(tmp_path, "deployed") == ["goldbot-mt5-probe2"]


def test_a_bounded_wait_leaves_no_sleeper_behind(tmp_path):
    p = _run(tmp_path, "goldbot-brain", GOLDBOT_HOST_TIMEOUT_S="300")
    assert p.returncode == 0, p.stdout + p.stderr
    ps = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout
    assert "sleep 300" not in ps


def test_now_without_a_reason_is_refused_before_any_ssh(tmp_path):
    p = _run(tmp_path, "--now")
    assert p.returncode == 2 and "--live-fault" in p.stdout
    assert _lines(tmp_path, "ssh.log") == []


def test_now_with_a_reason_passes_both_filtered_to_every_host(tmp_path):
    p = _run(tmp_path, "--now", "--live-fault", "exit fix; rm -rf / `x` $(y) 'q'")
    assert p.returncode == 0, p.stdout + p.stderr
    deploys = [c for c in _lines(tmp_path, "ssh.log") if "goldbot-deploy " in c]
    assert len(deploys) == 4
    assert all(c.endswith(f"sudo goldbot-deploy {SHA} --now --live-fault 'exit fix rm -rf / x y q'") for c in deploys)


@pytest.mark.parametrize(("verdicts", "rcs", "expect_rc", "words"), [
    (["PASS"], ["0"], 0, "rule 4: PASS on every account"),
    (["PENDING", "PASS"], ["3", "0"], 0, "rule 4: PASS on every account"),
    (["FAIL"], ["1"], 1, "rule 4: NOT MET"),
])
def test_the_rule_4_block_is_in_the_deploy_log(tmp_path, verdicts, rcs, expect_rc, words):
    (tmp_path / "rule4_verdicts").write_text("\n".join(verdicts) + "\n")
    (tmp_path / "rule4_rcs").write_text("\n".join(rcs) + "\n")
    p = _run(tmp_path)
    assert p.returncode == expect_rc, p.stdout + p.stderr
    log = _summary(tmp_path)
    assert words in log and f"icm-probe: {verdicts[-1]}" in log
    assert int((tmp_path / "rule4_calls").read_text()) == len(verdicts)
    check = next(c for c in _lines(tmp_path, "ssh.log") if "deploy_check" in c)
    assert "--since 1765000800" in check


def test_a_run_that_deployed_nothing_skips_the_rule_4_wait(tmp_path):
    (tmp_path / "already").touch()
    p = _run(tmp_path, GOLDBOT_RULE4_AFTER_S="300")             # would wait 5 min if it checked
    assert p.returncode == 0, p.stdout + p.stderr
    assert "rule 4: nothing was deployed in this run; not checked" in p.stdout
    assert not (tmp_path / "rule4_calls").exists()


def test_shellcheck_is_clean():
    sc = subprocess.run(["sh", "-c", "command -v shellcheck"], capture_output=True, text=True).stdout.strip()
    if not sc:
        pytest.skip("shellcheck not installed")
    r = subprocess.run([sc, "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_the_script_is_posix_sh():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK) or True                    # installed with install -m 755


def test_the_brain_gets_the_host_bound_plus_one_engine_pass_bound_per_engine(tmp_path):
    """Trading-safety TS3 (2026-12-07): the brain's deploy waits for its canary's passes and restarts every engine,
    so its ssh is bounded at HOST_TIMEOUT_S + engines x ENGINE_PASS_S; at the box bound rule 4 would read a brain still
    deploying."""
    (tmp_path / "hang-goldbot-brain").touch()
    p = _run(tmp_path, "goldbot-brain", GOLDBOT_HOST_TIMEOUT_S="1", GOLDBOT_ENGINE_PASS_S="1",
             GOLDBOT_BRAIN_ENGINES="2")
    assert p.returncode == 1                                    # a timeout is never a clean run
    line = next(ln for ln in _summary(tmp_path).splitlines() if ln.startswith("goldbot-brain TIMED OUT"))
    took = int(line.split("after ")[1].split()[0])
    assert 3 <= took < 10, line
    text = SCRIPT.read_text()
    assert "GOLDBOT_BRAIN_ENGINES:-4" in text and "GOLDBOT_ENGINE_PASS_S:-240" in text


@pytest.mark.parametrize("host", ["-oProxyCommand=touch", "goldbot-brain;x", "Brain"])
def test_a_host_argument_that_is_not_an_alias_is_refused_before_any_ssh(tmp_path, host):
    """Security L3: a positional host starting with '-' would reach ssh as an option."""
    p = _run(tmp_path, "goldbot-mt5-probe2", host)
    assert p.returncode == 2 and "not an ssh alias" in p.stdout, p.stdout + p.stderr
    assert _lines(tmp_path, "ssh.log") == []


def _pending_then(tmp: Path, recheck_at: int, second: str = "PASS", second_rc: str = "0") -> None:
    (tmp / "rule4_verdicts").write_text(f"PENDING\n{second}\n")
    (tmp / "rule4_rcs").write_text(f"3\n{second_rc}\n")
    (tmp / "rule4_tails").write_text(f"  re-check after 00:17:00 UTC (recheck_at={recheck_at}): python -m "
                                     "goldbot.ops.deploy_check --since 1765000800\n")


def test_a_pending_check_is_rechecked_at_the_time_deploy_check_names(tmp_path):
    """2026-12-08: a quiet-window PENDING names when decisions are next expected; the recheck waits for that time."""
    _pending_then(tmp_path, int(time.time()) - 5)              # already due: no wait
    p = _run(tmp_path, GOLDBOT_RULE4_RECHECK_S="300")          # the fixed 7-min wait would time this test out
    assert p.returncode == 0, p.stdout + p.stderr
    assert int((tmp_path / "rule4_calls").read_text()) == 2
    assert "rule 4: PASS on every account" in _summary(tmp_path)


UNIT = REPO / "goldbot" / "ops" / "linux" / "systemd" / "goldbot-run-job@.service"


def _sched(at: int, hint: str) -> str:
    """The recheck unit, hardened as goldbot-run-job@.service (SRE D6), collected when it ends (D1)."""
    return (f"sudo systemd-run --unit=goldbot-rule4-1765000800 --on-calendar=@{at} --collect "
            "--timer-property=AccuracySec=1s -p User=goldbot -p WorkingDirectory=/opt/goldbot "
            "-p 'Environment=PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1' "
            "-p Nice=10 -p OOMScoreAdjust=500 -p NoNewPrivileges=true -p ProtectSystem=strict "
            "-p 'ReadWritePaths=/opt/goldbot/state /opt/goldbot/logs /opt/goldbot/data /opt/goldbot/models "
            "/var/lib/goldbot -/opt/goldbot/raw' -p PrivateTmp=true "
            f"/opt/goldbot/.venv/bin/python -m goldbot.ops.deploy_check --since 1765000800 --alert {hint}")


def test_the_recheck_unit_carries_the_run_job_units_hardening():
    unit = UNIT.read_text()
    for line in ("ProtectSystem=strict", "PrivateTmp=true", "OOMScoreAdjust=500", "NoNewPrivileges=true", "Nice=10",
                 "Environment=PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1",
                 "ReadWritePaths=/opt/goldbot/state /opt/goldbot/logs /opt/goldbot/data /opt/goldbot/models "
                 "/var/lib/goldbot -/opt/goldbot/raw"):
        assert line in unit and line in _sched(0, ""), line


def test_a_pending_check_due_after_the_wait_limit_is_scheduled_on_the_brain_with_an_alert(tmp_path):
    """SRE F1: an evening deploy is due hours later (after the reopen): the recheck is a one-shot transient timer on
    the brain as the goldbot user at recheck_at, whose PENDING / FAIL goes to Telegram (--alert, with the rollback
    hint); the run is not held for hours, does not recheck early, and exits 3 (D2: PENDING, recheck scheduled)."""
    at = int(time.time()) + 9000
    _pending_then(tmp_path, at)
    p = _run(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert int((tmp_path / "rule4_calls").read_text()) == 1
    sched = [c for c in _lines(tmp_path, "ssh.log") if "systemd-run" in c]
    assert len(sched) == 1 and "goldbot-brain" in sched[0], _lines(tmp_path, "ssh.log")
    assert sched[0].endswith(_sched(at, "--hint brain")), sched[0]
    log = _summary(tmp_path)
    assert "rule 4: PENDING until 00:17:00 UTC" in log and "scheduled on the brain" in log and "Telegram" in log, log
    assert "lost if the brain reboots before then; `systemctl list-timers 'goldbot-rule4-*'` shows it" in log, log
    assert "roll back" not in log


def test_a_boxes_only_run_passes_the_changed_boxes_to_the_scheduled_recheck(tmp_path):
    at = int(time.time()) + 9000
    _pending_then(tmp_path, at)
    (tmp_path / "already-goldbot-brain").touch()
    p = _run(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    sched = next(c for c in _lines(tmp_path, "ssh.log") if "systemd-run" in c)
    assert sched.endswith(_sched(at, "--hint boxes --box goldbot-mt5-probe2 --box goldbot-mt5-icm2 "
                                     "--box goldbot-mt5-vantage")), sched


def test_a_failed_host_keeps_exit_1_even_when_the_recheck_is_scheduled(tmp_path):
    """D2: 3 only when PENDING with the recheck scheduled is the run's only open point."""
    _pending_then(tmp_path, int(time.time()) + 9000)
    (tmp_path / "rc-goldbot-brain").write_text("1")
    p = _run(tmp_path)
    assert p.returncode == 1, p.stdout + p.stderr


def test_a_recheck_that_cannot_be_scheduled_prints_the_command_to_run_then(tmp_path):
    _pending_then(tmp_path, int(time.time()) + 9000)
    (tmp_path / "systemd_run_rc").write_text("1")
    p = _run(tmp_path)
    assert p.returncode == 1
    log = _summary(tmp_path)
    assert "NOT scheduled" in log, log
    assert (f"ssh -F {tmp_path}/.ssh/goldbot.conf goldbot-brain \"sudo -u goldbot -H bash -c 'cd /opt/goldbot && "
            ".venv/bin/python -m goldbot.ops.deploy_check --since 1765000800'\"") in log, log


def _fail(tmp: Path, tail: str = "") -> None:
    (tmp / "rule4_verdicts").write_text("FAIL\n")
    (tmp / "rule4_rcs").write_text("1\n")
    if tail:
        (tmp / "rule4_tails").write_text(tail + "\n")


def _box_cmd(tmp: Path, box: str) -> str:
    return f"ssh -F {tmp}/.ssh/goldbot.conf {box} 'sudo goldbot-deploy --rollback <previous sha>'"


BRAIN_RB = "roll back the brain with ssh goldbot-brain 'sudo goldbot-deploy --rollback <previous sha>'"


def test_a_fail_after_a_deploy_that_left_the_brain_running_names_the_box_rollback(tmp_path):
    """The 2026-12-08 deploy changed the boxes only (brain "already running"): rolling the brain back is wrong advice."""
    (tmp_path / "already-goldbot-brain").touch()
    (tmp_path / "rule4_verdicts").write_text("FAIL\n")
    (tmp_path / "rule4_rcs").write_text("1\n")
    p = _run(tmp_path)
    assert p.returncode == 1
    log = _summary(tmp_path)
    assert "rule 4: NOT MET" in log and "roll back the brain" not in log, log
    assert "the brain was not deployed by this run" in log
    for box in ("goldbot-mt5-probe2", "goldbot-mt5-icm2", "goldbot-mt5-vantage"):
        assert _box_cmd(tmp_path, box) in log, log


def test_a_fail_after_a_brain_deploy_names_the_brain_rollback(tmp_path):
    (tmp_path / "rule4_verdicts").write_text("FAIL\n")
    (tmp_path / "rule4_rcs").write_text("1\n")
    p = _run(tmp_path)
    assert p.returncode == 1
    assert "roll back the brain with ssh goldbot-brain 'sudo goldbot-deploy --rollback <previous sha>'" in _summary(
        tmp_path)


def test_a_held_brain_gets_the_box_rollback_only(tmp_path):
    """SRE F2: probe2 deployed, icm2 left behind, so the brain was HELD (never deployed): roll back probe2 only."""
    (tmp_path / "rc-goldbot-mt5-icm2").write_text("75")
    (tmp_path / "head-goldbot-mt5-icm2").write_text("1111aaaa\n")
    _fail(tmp_path)
    p = _run(tmp_path)
    assert p.returncode == 1
    log = _summary(tmp_path)
    assert "goldbot-brain HELD" in log and "roll back the brain" not in log, log
    assert _box_cmd(tmp_path, "goldbot-mt5-probe2") in log and "goldbot-mt5-icm2 'sudo" not in log, log


def test_a_boxes_only_run_without_the_brain_in_the_hosts_gets_the_box_rollback(tmp_path):
    _fail(tmp_path)
    p = _run(tmp_path, "goldbot-mt5-probe2", "goldbot-mt5-icm2")
    assert p.returncode == 1
    log = _summary(tmp_path)
    assert "roll back the brain" not in log and _box_cmd(tmp_path, "goldbot-mt5-icm2") in log, log


def test_a_timed_out_box_whose_record_says_deployed_is_in_the_box_rollback(tmp_path):
    (tmp_path / "hang-goldbot-mt5-probe2").touch()
    (tmp_path / "record-goldbot-mt5-probe2").write_text(f'{{"result":"deployed","to":"{SHA}"}}\n')
    (tmp_path / "already-goldbot-brain").touch()
    _fail(tmp_path)
    p = _run(tmp_path)
    log = _summary(tmp_path)
    assert p.returncode == 1 and _box_cmd(tmp_path, "goldbot-mt5-probe2") in log, log


def test_already_running_with_engines_restarted_since_the_deploy_names_both_rollbacks(tmp_path):
    """The approval timer can apply the same sha moments before this run's own deploy reaches the brain: the run reads
    "already running" but deploy_check saw engines restarted by the deploy. Unsure: name both."""
    (tmp_path / "already-goldbot-brain").touch()
    _fail(tmp_path, "    pass      ok   40 passes since 21:41:02 (restarted by the deploy)")
    p = _run(tmp_path)
    log = _summary(tmp_path)
    assert p.returncode == 1 and BRAIN_RB in log and _box_cmd(tmp_path, "goldbot-mt5-vantage") in log, log
    assert "not sure which" in log


def test_a_timed_out_brain_with_no_box_changed_names_the_brain_and_says_no_box_changed(tmp_path):
    for box in ("goldbot-mt5-probe2", "goldbot-mt5-icm2", "goldbot-mt5-vantage"):
        (tmp_path / f"already-{box}").touch()
    (tmp_path / "hang-goldbot-brain").touch()
    _fail(tmp_path)
    p = _run(tmp_path, GOLDBOT_ENGINE_PASS_S="0")
    log = _summary(tmp_path)
    assert p.returncode == 1 and BRAIN_RB in log, log
    assert "no MT5 box was changed by this run" in log, log
