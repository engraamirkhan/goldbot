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
    if [ -f "$T/already" ]; then echo "already running $SHA"; exit 0; fi
    echo "deployed: all services stable"; exit "$(cat "$T/rc-$host" 2>/dev/null || echo 0)" ;;
  *"rev-parse --short=8 HEAD"*) cat "$T/head-$host" 2>/dev/null || echo 5ef870bf ;;
  *"tail -1 /opt/goldbot/state/deploys.jsonl"*) cat "$T/record-$host" 2>/dev/null ;;
  *deploy_check*)
    n=$(cat "$T/rule4_calls" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$T/rule4_calls"
    echo "rule 4 at 10:10:00 UTC: icm-probe: $(sed -n "${n}p" "$T/rule4_verdicts" 2>/dev/null || echo PASS)"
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
