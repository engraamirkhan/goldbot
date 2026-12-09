"""goldbot-deploy (goldbot/ops/linux/goldbot-deploy.sh) against a temporary git repository, a temporary aux.db and a
stubbed systemctl/sudo/curl (BACKLOG 37-40): the rollback steps aux.db back 5 -> 4 with every service stopped and every
row kept, refuses any other unknown version before anything changes, `--rollback` goes only to an older commit that
passed CI or ran here, settings.local.yaml is validated with the TARGET's own Settings model (keys named, values never
shown; unknown keys moved aside only with the owner's flag), and a running scheduler job blocks the deploy.

The script is sourced (its `main` runs only when executed), so the root-run copy gains no test hooks."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "goldbot" / "ops" / "linux" / "goldbot-deploy.sh"


def _bash() -> str | None:
    for b in ("/opt/homebrew/bin/bash", "/usr/local/bin/bash", shutil.which("bash")):
        if not b or not Path(b).exists():
            continue
        out = subprocess.run([b, "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True).stdout.strip()
        if out.isdigit() and int(out) >= 4:
            return b
    return None


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None or shutil.which("git") is None,
                                reason="needs bash >= 4 (associative arrays, mapfile) and git, as on the VMs")

def _ps_works() -> bool:
    """The kill-the-filter harness lists processes with ps; sandboxes (CI-parity sandbox-exec, some containers) forbid it."""
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin"}, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


HARNESS = r"""
set -euo pipefail
export HARNESS_PID=$$
TEST_PATH=$PATH                                    # the script pins PATH (I1); the stubs in $T/bin need the test's
source "$SCRIPT"
export PATH=$TEST_PATH
[ -z "${TEST_POLL_S:-}" ] || POLL_S=$TEST_POLL_S   # fewer fake-clock polls: each one spawns python stubs
[ -z "${TEST_START_CHECK_S:-}" ] || START_CHECK_S=$TEST_START_CHECK_S   # real seconds: `timeout` runs on the wall clock
[ -z "${TEST_KILL_AFTER_S:-}" ] || KILL_AFTER_S=$TEST_KILL_AFTER_S
# the brain's London/New York hold (red-team 2026-12-07 F4) only where a test asks for it: every other test starts its
# fake clock at the wall-clock time, which must never decide whether a brain deploy runs
[ "${TEST_ENGINE_HOLD:-}" = real ] || { ENGINE_HOLD=""; ENGINE_HOLD_FRI=""; }
CHECK_TMP=$T/tmp                                   # the checks' temporary copies, per test (never the shared /tmp)
PROBE=$T/bin/goldbot-bridge-probe                  # MT5 box: the bridge's /health token (present only when a test writes it)
setpriv() {                                         # no uid switch, and the test's env kept, in a test
  echo "setpriv $*" >> "$T/setpriv.log"
  while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done; shift
  if [ "${1:-}" = env ]; then shift; while [ $# -gt 0 ] && { [ "$1" = -i ] || [[ "$1" == *=* ]]; }; do shift; done; fi
  "$@"
}
ROOT=$T/root; VAR=$T/var; LOG=$VAR/deploys.jsonl; LOCK=$T/lock; ROLE_FILE=$T/role; ROLLBACK_FLOOR=$T/floor
APPROVED=$ROOT/state/deploy/approved.json; PY_BRAIN=$PYTHON
STAGE=$T/stage; STAGE_LOCK=$T/stage.lock; WATCH_FILE=$VAR/watch; UV=$T/bin/uv
if [ -n "${FAKE_HEAD:-}" ]; then
  eval "$(declare -f g | sed '1s/^g ()/real_g ()/')"
  g() { if [ "$1 ${2:-}" = "rev-parse HEAD" ]; then echo "$FAKE_HEAD"; else real_g "$@"; fi; }
fi
if [ -n "${FAIL_CHECKOUT_TO:-}" ]; then              # a checkout back to this commit fails (a locked index, a full disk)
  eval "$(declare -f g | sed '1s/^g ()/real_g2 ()/')"
  g() { if [ "$*" = "checkout -q --detach $FAIL_CHECKOUT_TO" ]; then return 1; else real_g2 "$@"; fi; }
fi
if [ -n "${FAIL_GIT_ARGS:-}" ]; then                 # git calls matching this glob fail as a git error (exit 128)
  eval "$(declare -f g | sed '1s/^g ()/real_g3 ()/')"
  # shellcheck disable=SC2053
  g() { if [[ "$*" == $FAIL_GIT_ARGS ]]; then return 128; else real_g3 "$@"; fi; }
fi
id() { echo 0; }
install() { mkdir -p "${@: -1}"; }
flock() { return 0; }
sleep() { echo $(( $(cat "$T/clock") + ${1:-1} )) > "$T/clock"; }      # a fake clock: sleeping only advances it
date() { if [ "${1:-}" = +%s ]; then cat "$T/clock"; else command date "$@"; fi; }
stat() { echo "${STAT_MTIME:-9999999999}"; }    # GNU stat -c %Y, run only through sudo -u (as the owner)
systemd-run() {
  case " $* " in *" --watch "*) echo "$*" >> "$T/watch_spawned"; return 0 ;; esac
  echo "$*" >> "$T/systemd_run.log"
  while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done
  shift
  "$@"
}
sudo() {
  local who=root; while [ $# -gt 0 ]; do case "$1" in -u) who=$2; shift 2 ;; -H) shift ;; *) break ;; esac; done
  echo "$who $*" >> "$T/sudo.log"
  [ -z "${EVIL:-}" ] || printf 'svc\033]0;owned\007\033[2Jout\n' >&2   # service-user output with terminal escapes
  "$@"
}
curl() { case "$*" in *compare/*) cat "$T/compare.json" 2>/dev/null || return 22 ;;
  *commits/*/check-runs*) local a="$*"; local s=${a#*commits/}; s=${s%%/*}; if [ -f "$T/ci-$s.json" ]; then cat "$T/ci-$s.json"; else cat "$T/ci.json"; fi ;;
  *) cat "$T/ci.json" ;; esac; }
systemctl() { echo "$*" >> "$T/systemctl.log"; "$PYTHON" "$T/systemctl_stub.py" "$@"; }
main "$@"
"""

# units: name -> {"enabled": bool, "active": bool}; "fail_at": services report inactive while HEAD is that commit;
# "migrate_at": a (re)start while HEAD is that commit migrates aux.db 4 -> 5, as the new code does on first open;
# "fail_units": unit -> commit ("*" = any): a (re)start of it fails and it stays inactive (an engine whose bridge is
# not logged in); "fail_after_stop": units that ran before and cannot start again once stopped
SYSTEMCTL_STUB = r"""
import fnmatch, json, os, sqlite3, subprocess, sys
T = os.environ["T"]
st_path = os.path.join(T, "units.json")
st = json.load(open(st_path))
args = [a for a in sys.argv[1:] if not a.startswith("--") and a not in ("-p",)]
cmd = args[0]
# a slow-but-healthy engine ("slow_pass": {account: seconds}): its first completed pass lands once the fake clock
# reaches its restart + those seconds, seen by whichever systemctl call comes next (the deploy polls is-active)
_pend = os.path.join(T, "pending_beats.json")
if os.path.exists(_pend):
    _now = int(open(os.path.join(T, "clock")).read())
    _left = {}
    for _acct, (_due, _hb) in json.load(open(_pend)).items():
        if _now >= _due:
            open(os.path.join(T, "root", "state", f"heartbeat_engine-{_acct}.json"), "w").write(json.dumps(_hb))
        else:
            _left[_acct] = (_due, _hb)
    json.dump(_left, open(_pend, "w"))
def norm(n): return n if n.endswith(".service") else n + ".service"
def head(): return subprocess.run(["git", "-C", os.path.join(T, "root"), "rev-parse", "HEAD"], capture_output=True,
                                  text=True).stdout.strip()
def failing(n):
    if n in st.get("fail_after_stop", []) and st["units"].get(n, {}).get("stopped"):
        return True
    w = st.get("fail_units", {}).get(n)
    return w is not None and (w == "*" or w == head())
def up(n):
    u = st["units"].get(n, {})
    return bool(u.get("active")) and head() != st.get("fail_at") and not failing(n)
def state(n):
    return "active" if up(n) else ("failed" if st["units"].get(n, {}).get("failed") else "inactive")
if cmd == "list-units":
    pat = norm(sys.argv[-1])
    want = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--state=")), None)
    for n in st["units"]:
        if fnmatch.fnmatch(n, pat) and (want is None or state(n) in want):
            print(f"{n} loaded {state(n)} x x")
elif cmd == "is-enabled":
    sys.exit(0 if st["units"].get(norm(args[1]), {}).get("enabled") else 1)
elif cmd == "is-active":
    sys.exit(0 if up(norm(args[1])) else 3)
elif cmd == "show":
    if "ActiveState" in sys.argv:
        print("active" if up(norm(args[-1])) else "failed")
    elif "Type" in sys.argv:
        print(st.get("types", {}).get(norm(args[-1]), "simple"))
    elif "ExecStart" in sys.argv:
        print(st.get("exec_start", {}).get(norm(args[-1]), ""))
    elif "Job" in sys.argv:
        print("")                                     # no job queued: an inactive unit is down
    elif "NRestarts" in sys.argv:
        calls = os.path.join(T, "show_calls")
        n = int(open(calls).read()) + 1 if os.path.exists(calls) else 1
        open(calls, "w").write(str(n))
        bump = os.path.exists(os.path.join(T, "bump")) or (os.environ.get("BUMP_AFTER") and n > int(os.environ["BUMP_AFTER"]))
        at = os.path.join(T, "bump_at_clock")          # NRestarts rises once the fake clock reaches this
        bump = bump or (os.path.exists(at) and int(open(os.path.join(T, "clock")).read()) >= int(open(at).read()))
        print(1 if bump else 0)
    else:
        print(0)
elif cmd in ("stop", "start", "restart"):
    marker = os.path.join(T, "killed")
    if cmd == "restart" and os.environ.get("KILL_FILTER") and not os.path.exists(marker):
        # the owner's SSH session drops mid-deploy: the output filter dies and the script gets SIGHUP
        open(marker, "w").close()
        import signal
        hp = int(os.environ["HARNESS_PID"])
        ps = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True).stdout
        procs = {}
        for line in ps.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                procs[int(parts[0])] = (int(parts[1]), parts[2].strip())
        def under(pid):
            while pid in procs and pid > 1:
                pid = procs[pid][0]
                if pid == hp:
                    return True
            return False
        for pid, (_, comm) in procs.items():
            if os.path.basename(comm) == "tr" and under(pid):
                os.kill(pid, signal.SIGTERM)
                open(os.path.join(T, "filter_killed"), "w").close()
        os.kill(hp, signal.SIGHUP)
    if cmd == "stop" and "*" in args[1]:             # a glob stops every loaded unit it matches
        for n in st["units"]:
            if fnmatch.fnmatch(n, norm(args[1])):
                st["units"][n]["active"] = False
        json.dump(st, open(st_path, "w"))
        sys.exit(0)
    if cmd == "stop":
        for n in st.get("activate_on_stop", {}).get(norm(args[1]), []):   # a run-job started meanwhile
            st["units"].setdefault(n, {"enabled": True})["active"] = True
        open(os.path.join(T, "stop_heads"), "a").write(head() + " " + norm(args[1]) + "\n")   # HEAD when it stopped
        st["units"].setdefault(norm(args[1]), {"enabled": False})["stopped"] = True
    st["units"].setdefault(norm(args[1]), {"enabled": False})["active"] = cmd != "stop" and not failing(norm(args[1]))
    if cmd != "stop":
        open(os.path.join(T, "restarted"), "w").close()
    if cmd != "stop" and norm(args[1]).startswith("goldbot-engine@") and not failing(norm(args[1])):
        acct = norm(args[1])[len("goldbot-engine@"):-len(".service")]
        open(os.path.join(T, "engine_starts"), "a").write(acct + " " + head() + "\n")
        if acct not in st.get("no_pass", []):           # its completed passes (goldbot/ops/watchdog.py LoopWatch)
            now = int(open(os.path.join(T, "clock")).read())
            hb = {"ts": now, "started": now, "passes": st.get("passes", {}).get(acct, 2), "phase": "loop"}
            slow = st.get("slow_pass", {}).get(acct)
            if slow:
                pend = json.load(open(_pend)) if os.path.exists(_pend) else {}
                pend[acct] = (now + slow, {**hb, "ts": now + slow})
                json.dump(pend, open(_pend, "w"))
            else:
                open(os.path.join(T, "root", "state", f"heartbeat_engine-{acct}.json"), "w").write(json.dumps(hb))
    if cmd != "stop" and norm(args[1]) == "goldbot-supervisor.service":
        open(os.path.join(T, "root", "state", "supervisor.json"), "w").write("{}")   # its heartbeat
    if cmd != "stop" and head() == st.get("migrate_at"):
        c = sqlite3.connect(os.path.join(T, "root", "state", "aux.db"))
        if c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 4:
            c.execute("INSERT INTO schema_version VALUES (5, 'm5', 0, 4)")
            c.execute("PRAGMA user_version = 5")
            c.commit()
    json.dump(st, open(st_path, "w"))
    if cmd != "stop" and failing(norm(args[1])) and "--no-block" not in sys.argv:
        sys.exit(1)                                   # a blocking (re)start of a unit that never becomes ready
"""

CONFIG_OLD = '''
from pathlib import Path
import yaml
from pydantic import BaseModel, ConfigDict


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Risk(_Section):
    max_risk: float = 0.01


class Telegram(_Section):
    owner_ids: list[int] = []


class Settings(_Section):
    risk: Risk = Risk()
    telegram: Telegram = Telegram()


def load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def settings_dict(path):
    raw = load_yaml(path) or {}
    local = Path(path).with_name("settings.local.yaml")
    return _deep_merge(raw, load_yaml(local) or {}) if local.exists() else raw
'''
CONFIG_NEW = CONFIG_OLD.replace("    max_risk: float = 0.01\n",
                                "    max_risk: float = 0.01\n    min_lot_risk_cap: float | None = None\n")

FAKE_HEALTH = """
import os, shutil, sys
T = os.environ["T"]
args = sys.argv[1:]
assert args[0] == "health", args
out = args[args.index("--out") + 1]
src = os.path.join(T, "health_after.json" if os.path.exists(os.path.join(T, "restarted")) else "health_before.json")
if src.endswith("after.json"):                      # health_after_<n>.json: the n-th report after the restart, if given
    n = int(open(os.path.join(T, "after_calls")).read()) + 1 if os.path.exists(os.path.join(T, "after_calls")) else 1
    open(os.path.join(T, "after_calls"), "w").write(str(n))
    nth = os.path.join(T, f"health_after_{n}.json")
    src = nth if os.path.exists(nth) else src
if not os.path.exists(src):
    sys.exit(2)
shutil.copy(src, out)
"""

# goldbot/ops/bridge_files.py's start check as the MT5 box runs it (through `wine`, stubbed to this Python): exit 0
# "ok", 3 with a problem line, anything else when it could not run; $T/start_check_rc sets the answer
FAKE_START_CHECK = """
import os, sys
T = os.environ["T"]
open(os.path.join(T, "start_check.log"), "a").write(os.getcwd() + " " + " ".join(sys.argv[1:]) + "\\n")
f = os.path.join(T, "start_check_rc")
rc = int(open(f).read()) if os.path.exists(f) else 0
print("ok" if rc == 0 else 'icm-probe: ValueError: "bad" \\\\ <x>')
sys.exit(rc)
"""
FAKE_WINE = """#!/bin/sh
shift
exec "$PYTHON" "$@"
"""

FAKE_NPM = """#!/bin/sh
echo "$PWD $*" >> "$T/npm.log"
case "$1" in
  ci) mkdir -p node_modules ;;
  run) mkdir -p dist && { cat src.txt 2>/dev/null || echo built; } > dist/index.html ;;
esac
"""
FAKE_UV = """#!/bin/sh
echo "$PWD env=$UV_PROJECT_ENVIRONMENT $*" >> "$T/uv.log"
[ -z "$UV_PROJECT_ENVIRONMENT" ] || mkdir -p "$UV_PROJECT_ENVIRONMENT"
"""

# A hang guard only: every wait in the script runs on the fake clock. Measured 2026-11-20 at -n 4 on an idle Mac, the
# slowest single runs take ~60 s of real time (the MT5 8-minute bridge wait, the F2 signal tests), so 120 s failed
# under a loaded machine (the code review's 1-of-45 failure of 70de628d was not reproducible in 4 full runs, 3 orders).
RUN_TIMEOUT_S = 300

UNITS = {"goldbot-supervisor.service": True, "goldbot-engine@icm-demo.service": True, "goldbot-api.service": True,
         "goldbot-scheduler.service": True, "goldbot-telegram.service": True,
         "goldbot-engine@vantage-demo.service": False}          # a loaded but disabled stray instance


def _git_env(home: Path) -> dict[str, str]:
    """A git that reads nothing of the machine it runs on: no global or system config (a runner's or a developer's
    `safe.directory`, hooks path, templates, credential helper), no inherited GIT_DIR / GIT_INDEX_FILE (set when pytest
    runs from a git hook), HOME and the tool PATH pinned."""
    return {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(home), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


def _git(cwd: Path, *args: str) -> str:
    return _run_git(["git", "-C", str(cwd), *args], _git_env(cwd))


def _run_git(argv: list[str], env: dict[str, str]) -> str:
    """Run git; a failure names the command and git's own words (CI #167, #182, #217 failed a bare `git clone` with
    only "exit status 128": the stderr was captured and thrown away, so the cause was never seen)."""
    r = subprocess.run(argv, capture_output=True, text=True, env=env)
    if r.returncode:
        raise AssertionError(f"{' '.join(argv)} exited {r.returncode}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def _clone(origin: Path, root: Path) -> None:
    """The brain box's checkout: a copy of `origin` sharing nothing with it (no hard links into the origin's objects,
    which a protected-hardlinks or cross-device tmp refuses) and run under the same hermetic git as `_git`."""
    _run_git(["git", "clone", "-q", "--no-hardlinks", str(origin), str(root)], _git_env(root.parent))


def _commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def make_aux(path: Path, version: int) -> None:
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, name TEXT, applied_ns INTEGER, "
              "compat_back_to INTEGER)")
    c.executemany("INSERT INTO schema_version VALUES (?, ?, 0, NULL)", [(v, f"m{v}") for v in range(1, version + 1)])
    c.execute("CREATE TABLE notes (x TEXT)")
    c.executemany("INSERT INTO notes VALUES (?)", [("a",), ("b",), ("c",)])
    c.execute(f"PRAGMA user_version = {version}")
    c.commit()
    c.close()


def aux_state(path: Path) -> tuple[int, int, int]:
    c = sqlite3.connect(path)
    try:
        return (c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0],
                c.execute("PRAGMA user_version").fetchone()[0], c.execute("SELECT COUNT(*) FROM notes").fetchone()[0])
    finally:
        c.close()


class Box:
    def __init__(self, tmp: Path, running: str, aux: int | None = 5) -> None:
        self.t = tmp
        self.engine_hold = False          # True: the brain's London/New York hold applies (it follows the fake clock)
        origin = tmp / "origin"
        origin.mkdir(parents=True)
        _git(origin, "init", "-q", "-b", "main")
        base = {"goldbot/__init__.py": "", "goldbot/ops/__init__.py": "", "goldbot/ops/run.py": FAKE_HEALTH,
                "goldbot/ops/bridge_files.py": FAKE_START_CHECK,
                "config/settings.yaml": "risk:\n  max_risk: 0.01\n",
                ".gitignore": "config/settings.local.yaml\nstate/\n"}
        self.c1 = _commit(origin, {**base, "goldbot/config.py": CONFIG_OLD,
                                   "goldbot/db/migrations.py": "MIGRATIONS = (1, 2, 3, 4)\n"}, "old")
        self.c2 = _commit(origin, {"goldbot/config.py": CONFIG_NEW,
                                   "goldbot/db/migrations.py": "MIGRATIONS = (1, 2, 3, 4, 5)\ncompat_back_to = 4\n"},
                          "new: state store step 3")
        _clone(origin, tmp / "root")
        self.root = tmp / "root"
        _git(self.root, "checkout", "-q", "--detach", self.c1 if running == "c1" else self.c2)
        (self.root / "state").mkdir()
        self.aux = self.root / "state" / "aux.db"
        if aux is not None:
            make_aux(self.aux, aux)
        (tmp / "role").write_text("brain\n")
        (tmp / "clock").write_text(str(int(time.time())))
        (tmp / "bin").mkdir()
        (tmp / "tmp").mkdir()
        for name, body in (("npm", FAKE_NPM), ("uv", FAKE_UV)):
            (tmp / "bin" / name).write_text(body)
            (tmp / "bin" / name).chmod(0o755)
        self.origin = origin
        (tmp / "harness.sh").write_text(HARNESS)
        (tmp / "systemctl_stub.py").write_text(SYSTEMCTL_STUB)
        self.units({})
        self.ci("success")

    def units(self, extra: dict) -> None:
        st = {"units": {n: {"enabled": e, "active": e} for n, e in UNITS.items()}, **extra}
        (self.t / "units.json").write_text(json.dumps(st))

    def ci(self, conclusion: str) -> None:
        (self.t / "ci.json").write_text(json.dumps({"check_runs": [{"name": "backend", "conclusion": conclusion},
                                                                   {"name": "frontend", "conclusion": "success"}]}))

    def local(self, text: str) -> Path:
        p = self.root / "config" / "settings.local.yaml"
        p.write_text(text)
        return p

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        # TEST_POLL_S 10 (script: 2): the 90 s fake window is ~45 polls, twice for a failed deploy's recovery, each poll
        # spawning python stubs: ~85 s of real CPU per test, past the 120 s timeout under load. Same fake-clock semantics.
        return {"T": str(self.t), "TEST_POLL_S": "10", "SCRIPT": str(SCRIPT), "PYTHON": sys.executable,
                "PATH": f"{self.t / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": str(self.t), **({"TEST_ENGINE_HOLD": "real"} if self.engine_hold else {}), **(extra or {})}

    def run(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        assert BASH is not None
        return subprocess.run([BASH, str(self.t / "harness.sh"), *args], capture_output=True, text=True,
                              env=self.env(env), timeout=RUN_TIMEOUT_S)

    def head(self) -> str:
        return _git(self.root, "rev-parse", "HEAD")

    def calls(self) -> list[str]:
        f = self.t / "systemctl.log"
        return f.read_text().splitlines() if f.exists() else []

    def actions(self) -> list[str]:
        return [c for c in self.calls() if c.split()[0] in ("stop", "start", "restart")]

    def records(self) -> list[dict]:
        f = self.t / "var" / "deploys.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_manual_rollback_steps_aux_back_with_services_stopped_and_is_audited(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c1
    assert aux_state(box.aux) == (4, 4, 3)                                # every row kept
    rec = box.records()[-1]
    assert (rec["result"], rec["from"], rec["to"]) == ("rolled_back_manual", box.c2, box.c1)
    assert json.loads((box.root / "state" / "deploys.jsonl").read_text().splitlines()[-1]) == rec
    acts = box.actions()
    stops = [a for a in acts if a.startswith("stop")]
    first_start = next(i for i, a in enumerate(acts) if not a.startswith("stop"))
    assert all(acts.index(s) < first_start for s in stops)                # every stop before any start
    names = [s.split()[1] for s in stops]
    assert names.index("goldbot-api.service") < names.index("goldbot-supervisor.service") \
        < names.index("goldbot-engine@icm-demo.service")                  # inputs, supervisor, engines last
    restarts = [a.split()[1] for a in acts if a.startswith("restart")]
    assert restarts[0] == "goldbot-supervisor.service"
    assert "goldbot-engine@vantage-demo.service" not in restarts          # disabled units are never started


def test_automatic_rollback_from_a_schema_5_commit_ends_rolled_back(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    box.units({"fail_at": None, "migrate_at": None})
    st = json.loads((tmp_path / "units.json").read_text())
    st["fail_at"] = st["migrate_at"] = box.c2                            # the new code migrates, then is unstable
    (tmp_path / "units.json").write_text(json.dumps(st))
    p = box.run(box.c2)
    assert p.returncode == 1
    assert box.records()[-1]["result"] == "rolled_back", p.stdout + p.stderr
    assert box.head() == box.c1
    assert aux_state(box.aux) == (4, 4, 3)


def test_an_unknown_aux_version_is_refused_before_anything_changes(tmp_path):
    box = Box(tmp_path, running="c2", aux=6)
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1
    assert box.records()[-1]["result"] == "refused" and "schema 6" in box.records()[-1]["detail"]
    assert box.head() == box.c2 and box.actions() == [] and aux_state(box.aux) == (6, 6, 3)


def test_no_step_back_when_the_target_reads_compat_back_to(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed"
    stops = [a for a in box.actions() if a.startswith("stop")]
    assert stops[0] == "stop goldbot-scheduler" and len(stops) == 6      # the job guard's, then one stop per enabled unit


def test_rollback_goes_only_to_an_older_commit_and_a_forward_deploy_only_forward(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    p = box.run("--rollback", box.c2)
    assert p.returncode == 1 and "older commit" in box.records()[-1]["detail"]
    box2 = Box(tmp_path / "b", running="c2", aux=5)
    p = box2.run(box2.c1)
    assert p.returncode == 1 and "--rollback" in box2.records()[-1]["detail"]
    assert box.head() == box.c1 and box2.head() == box2.c2


def _pr_merge(box: Box, *, main_moved: bool) -> tuple[str, str]:
    """A PR head on a branch off c2, merged into main with a merge commit (GitHub's merge method); with main_moved
    main got another commit first, so the merge's tree is not the PR head's."""
    o = box.origin
    _git(o, "checkout", "-q", "-b", "pr", box.c2)
    head = _commit(o, {"docs/note.md": "pr\n"}, "pr head")
    _git(o, "checkout", "-q", "main")
    if main_moved:
        _commit(o, {"docs/other.md": "main\n"}, "main moved")
    _git(o, "merge", "-q", "--no-ff", "--no-edit", "pr")
    return head, _git(o, "rev-parse", "HEAD")


def test_a_pr_merge_commit_with_the_heads_tree_deploys_on_the_heads_green_ci(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    head, merge = _pr_merge(box, main_moved=False)
    box.ci("failure")                                                    # no CI on the merge commit itself
    (box.t / f"ci-{head}.json").write_text(json.dumps({"check_runs": [{"name": "backend", "conclusion": "success"},
                                                                      {"name": "frontend", "conclusion": "success"}]}))
    p = box.run(merge)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed" and box.head() == merge


def test_a_merge_commit_whose_tree_differs_from_the_pr_head_needs_its_own_ci(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    head, merge = _pr_merge(box, main_moved=True)
    box.ci("failure")
    (box.t / f"ci-{head}.json").write_text(json.dumps({"check_runs": [{"name": "backend", "conclusion": "success"},
                                                                      {"name": "frontend", "conclusion": "success"}]}))
    p = box.run(merge)
    assert p.returncode == 1 and "CI has not passed" in box.records()[-1]["detail"]
    assert box.head() == box.c2


def test_rollback_needs_ci_or_a_previous_run_here(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    box.ci("failure")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1 and "neither passed CI nor ran here" in box.records()[-1]["detail"]
    assert box.head() == box.c2
    with (tmp_path / "var" / "deploys.jsonl").open("a") as f:           # a refusal's "from" proves nothing
        f.write(json.dumps({"result": "refused", "from": box.c1, "to": box.c2}) + "\n")
        f.write(json.dumps({"result": "deployed", "from": box.c1, "to": box.c2}) + "\n")   # nor a deploy's "from"
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1 and "neither passed CI nor ran here" in box.records()[-1]["detail"]
    with (tmp_path / "var" / "deploys.jsonl").open("a") as f:           # c1 was the result of a deploy
        f.write(json.dumps({"result": "deployed", "from": "0" * 40, "to": box.c1}) + "\n")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c1


def test_unknown_local_key_refuses_naming_the_key_never_the_value(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    text = "risk:\n  min_lot_risk_cap: 0.004321\ntelegram:\n  owner_ids: [987654321]\n"
    local = box.local(text)
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1
    detail = box.records()[-1]["detail"]
    assert "risk.min_lot_risk_cap" in detail and "--drop-unknown-local-keys" in detail
    out = p.stdout + p.stderr + json.dumps(box.records())
    assert "0.004321" not in out and "987654321" not in out
    assert box.head() == box.c2 and box.actions() == [] and local.read_text() == text
    assert aux_state(box.aux) == (5, 5, 3)


def test_the_owner_flag_moves_unknown_local_keys_aside(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    text = "risk:\n  min_lot_risk_cap: 0.004321\ntelegram:\n  owner_ids: [987654321]\n"
    local = box.local(text)
    p = box.run("--rollback", box.c1, "--drop-unknown-local-keys")
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c1
    import yaml
    assert yaml.safe_load(local.read_text()) == {"telegram": {"owner_ids": [987654321]}}   # the empty risk: is gone
    baks = list(local.parent.glob("settings.local.yaml.*.bak"))
    assert len(baks) == 1 and baks[0].read_text() == text
    assert "moved aside: risk.min_lot_risk_cap" in box.records()[-1]["detail"]


def test_an_invalid_value_is_never_dropped(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    local = box.local("risk:\n  max_risk: lots\n  min_lot_risk_cap: 0.01\n")
    p = box.run("--rollback", box.c1, "--drop-unknown-local-keys")
    assert p.returncode == 1 and "cannot fix" in box.records()[-1]["detail"]
    assert "risk.max_risk" in box.records()[-1]["detail"]
    assert box.head() == box.c2 and not list(local.parent.glob("*.bak"))


def test_a_running_scheduler_job_blocks_the_deploy_unless_the_owner_interrupts_it(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    (box.root / "state" / "scheduler.json").write_text(json.dumps(
        {"jobs": {"retrain": {"last_started": "2026-10-10T06:00:00+00:00", "last_finished": None},
                  "backup": {"last_started": "2026-10-09T22:15:00+00:00", "last_finished": "2026-10-09T22:16:00+00:00"}}}))
    p = box.run(box.c2)
    assert p.returncode == 1 and "retrain" in p.stdout and "backup" not in p.stdout
    assert box.actions() == [] and box.head() == box.c1
    p = box.run(box.c2, "--interrupt-jobs")
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c2


def _running_retrain_record(box: "Box", locks: dict[str, str] | None) -> None:
    doc: dict[str, Any] = {"jobs": {"self_retrain": {"last_started": "2026-10-10T06:00:00+00:00", "last_finished": None}}}
    if locks is not None:
        doc["locks"] = locks
    (box.root / "state" / "scheduler.json").write_text(json.dumps(doc))


def test_a_running_record_whose_lock_file_exists_and_is_free_is_stale_and_does_not_block_the_deploy(tmp_path):
    """SRE round 2: a scheduler that died mid-job leaves last_started after last_finished, but the kernel released
    its lock. Busy only while the lock is held, or while no lock file exists (an older release that takes none)."""
    box = Box(tmp_path, running="c1", aux=4)
    _running_retrain_record(box, {"self_retrain": "self_retrain"})
    (box.root / "state" / ".job-self_retrain.lock").write_text("")
    flock = tmp_path / "bin" / "flock"                         # util-linux flock: the lock is free
    flock.write_text("#!/bin/sh\nexit 0\n")
    flock.chmod(0o755)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "stale run record: self_retrain" in p.stdout + p.stderr and box.head() == box.c2


@pytest.mark.parametrize("case", ["no lock file", "no lock map", "lock held"])
def test_a_running_record_blocks_the_deploy_while_its_lock_is_held_or_cannot_be_judged(tmp_path, case):
    box = Box(tmp_path, running="c1", aux=4)
    _running_retrain_record(box, None if case == "no lock map" else {"self_retrain": "self_retrain"})
    if case != "no lock file":
        (box.root / "state" / ".job-self_retrain.lock").write_text("")
    flock = tmp_path / "bin" / "flock"
    flock.write_text("#!/bin/sh\nexit 0\n")
    flock.chmod(0o755)
    if case == "lock held":      # held only from the second look on: the run-job check passes, the record check sees it
        flock = tmp_path / "bin" / "flock"
        flock.write_text('#!/bin/sh\nc="$(dirname "$0")/../flock_calls"; n=$(cat "$c" 2>/dev/null || echo 0); '
                         'echo $((n+1)) > "$c"; [ "$n" -lt 1 ]\n')
        flock.chmod(0o755)
    p = box.run(box.c2)
    assert p.returncode == 1 and "self_retrain" in p.stdout, p.stdout + p.stderr
    assert box.actions() == [] and box.head() == box.c1


def test_an_active_run_job_unit_blocks_the_deploy_as_a_running_job_does(tmp_path):
    """SRE 4 (review of b7fa1c8a): goldbot-run-job@<job> runs outside the scheduler's state until it records the run."""
    box = Box(tmp_path, running="c1", aux=4)
    st = json.loads((tmp_path / "units.json").read_text())
    st["units"]["goldbot-run-job@self_retrain.service"] = {"enabled": False, "active": True}
    (tmp_path / "units.json").write_text(json.dumps(st))
    p = box.run(box.c2)
    assert p.returncode == 1 and "run-job" in p.stdout and "self_retrain" in p.stdout, p.stdout + p.stderr
    assert box.actions() == [] and box.head() == box.c1
    assert any("list-units" in c and "goldbot-run-job@*" in c for c in box.calls())


def test_a_held_job_lock_blocks_the_deploy_and_is_tested_as_the_service_user(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    (box.root / "state" / ".job-self_retrain.lock").write_text("")
    (box.root / "state" / ".job-backup.lock").write_text("")
    flock = tmp_path / "bin" / "flock"           # util-linux flock: -n fails on a lock another process holds
    flock.write_text('#!/bin/sh\nfor a; do case "$a" in *.job-self_retrain.lock) exit 1 ;; esac; done\nexit 0\n')
    flock.chmod(0o755)
    p = box.run(box.c2)
    assert p.returncode == 1 and "self_retrain" in p.stdout and "backup" not in p.stdout, p.stdout + p.stderr
    assert box.actions() == [] and box.head() == box.c1
    sudo = (tmp_path / "sudo.log").read_text()
    assert 'goldbot bash -c cd -- "$1/state"' in sudo and "flock -n" in sudo, sudo     # as the service user
    flock.write_text("#!/bin/sh\nexit 0\n")
    assert box.run(box.c2).returncode == 0 and box.head() == box.c2


def _add_units(tmp_path: Path, units: dict[str, dict[str, Any]], **extra: Any) -> None:
    st = json.loads((tmp_path / "units.json").read_text())
    st["units"].update(units)
    st.update(extra)
    (tmp_path / "units.json").write_text(json.dumps(st))


def test_a_failed_run_job_unit_is_neither_stopped_nor_re_run_by_the_next_deploy(tmp_path):
    """SRE HIGH-1 (review round 2): goldbot-run-job@ is a oneshot without [Install], so `is-enabled` says "static"
    (exit 0) and a failed run stays loaded. Listed as a service, the deploy restarted it synchronously: the job ran
    again, the deploy blocked for hours and every unit after it stayed stopped."""
    box = Box(tmp_path, running="c1", aux=4)
    _add_units(tmp_path, {"goldbot-run-job@self_retrain.service": {"enabled": True, "active": False, "failed": True}},
               types={"goldbot-run-job@self_retrain.service": "oneshot"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c2
    assert not [a for a in box.actions() if "run-job" in a], box.actions()


def test_a_static_oneshot_unit_is_stopped_for_the_switch_but_never_restarted_by_the_deploy(tmp_path):
    """A oneshot's restart runs it to the end before the next unit starts; its timer (or the owner) starts it."""
    box = Box(tmp_path, running="c1", aux=4)
    _add_units(tmp_path, {"goldbot-chart-fetch.service": {"enabled": True, "active": False}},
               types={"goldbot-chart-fetch.service": "oneshot"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    acts = [a for a in box.actions() if "chart-fetch" in a]
    assert acts == ["stop goldbot-chart-fetch.service"], acts


def test_a_run_job_that_starts_while_the_scheduler_stops_blocks_the_deploy_and_restarts_the_scheduler(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _add_units(tmp_path, {}, activate_on_stop={"goldbot-scheduler.service": ["goldbot-run-job@backup.service"]})
    p = box.run(box.c2)
    assert p.returncode == 1 and "run-job backup" in p.stdout, p.stdout + p.stderr
    assert box.actions() == ["stop goldbot-scheduler", "start goldbot-scheduler"] and box.head() == box.c1


def test_interrupt_jobs_stops_every_run_job_before_the_checkout_and_says_so(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _add_units(tmp_path, {"goldbot-run-job@self_retrain.service": {"enabled": True, "active": True}},
               types={"goldbot-run-job@self_retrain.service": "oneshot"})
    p = box.run(box.c2, "--interrupt-jobs")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "stopping run-job self_retrain" in p.stdout and box.head() == box.c2
    acts = box.actions()
    assert acts[0] == "stop goldbot-run-job@*", acts            # first: before the switch stops anything else
    assert not [a for a in acts[1:] if "run-job" in a], acts


def test_flags_without_a_target_are_a_usage_error(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    assert box.run("--drop-unknown-local-keys").returncode == 2
    assert box.run("--rollback").returncode == 2
    assert box.run("--rollback", "latest").returncode == 2


def test_the_settings_check_works_with_the_real_settings_model(tmp_path):
    """The validator runs the real goldbot/config.py (settings_dict, Settings, load_yaml) of this checkout."""
    repo = tmp_path / "real"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    files = {rel: (REPO / rel).read_text() for rel in ("goldbot/__init__.py", "goldbot/config.py", "config/owner_decisions/2026Q4-trial-budget.md",
                                                         "config/settings.yaml")}
    sha = _commit(repo, files, "real settings model")
    local = repo / "config" / "settings.local.yaml"
    script = (f'source "{SCRIPT}"; ROOT="{repo}"; ROLE=brain; OWNER=x; PY_BRAIN="{sys.executable}"\n'
              'sudo() { while [ $# -gt 0 ]; do case "$1" in -u) shift 2 ;; -H) shift ;; *) break ;; esac; done; "$@"; }\n'
              f'rc=0; settings_problems {sha} || rc=$?; echo "rc=$rc"\n')
    assert BASH is not None

    def check(text: str) -> str:
        local.write_text(text)
        return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout

    assert check("risk:\n  min_lot_risk_cap: 0.01\n").strip().endswith("rc=0")
    out = check("risk:\n  not_a_key: 0.75\n")
    assert "unknown risk.not_a_key local" in out and "rc=3" in out and "0.75" not in out


def test_ran_here_counts_rolled_back_from_but_never_refused(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    box.ci("failure")
    (tmp_path / "var").mkdir()
    with (tmp_path / "var" / "deploys.jsonl").open("w") as f:          # c1 ran, then was restored after a failure
        f.write(json.dumps({"result": "rolled_back", "from": box.c1, "to": "f" * 40}) + "\n")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr


def test_a_running_commit_that_is_not_a_sha_is_refused(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    p = box.run("--rollback", box.c1, env={"FAKE_HEAD": "--output=/etc/x"})
    assert p.returncode == 1 and "running commit" in box.records()[-1]["detail"]
    assert box.head() == box.c2 and box.actions() == []


def test_the_rollback_floor_blocks_older_targets(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    (tmp_path / "floor").write_text(box.c2 + "\n")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1 and "rollback floor" in box.records()[-1]["detail"]
    assert box.head() == box.c2 and box.actions() == []
    (tmp_path / "floor").write_text("not a sha\n")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1 and "rollback floor" in box.records()[-1]["detail"]
    (tmp_path / "floor").write_text(box.c1 + "\n")                     # the floor itself is allowed
    (tmp_path / "compare.json").write_text(json.dumps({"status": "identical"}))
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr


def test_a_floor_github_cannot_confirm_refuses_the_rollback(tmp_path):
    """Rate limit or offline: with a floor set, the service user's git alone never decides."""
    box = Box(tmp_path, running="c2", aux=5)
    (tmp_path / "floor").write_text(box.c1 + "\n")                     # git says: allowed
    p = box.run("--rollback", box.c1)                                    # no compare.json: curl fails
    assert p.returncode == 1
    assert "GitHub can't confirm the floor" in box.records()[-1]["detail"]
    assert "remove /etc/goldbot/rollback-floor deliberately" in box.records()[-1]["detail"] or \
        "deliberately to proceed" in box.records()[-1]["detail"]
    assert box.head() == box.c2 and box.actions() == []
    (tmp_path / "compare.json").write_text("{not json")                 # an unreadable answer is not a yes
    assert box.run("--rollback", box.c1).returncode == 1


def test_the_heartbeat_is_statted_as_the_service_user(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    assert box.run(box.c2).returncode == 0
    log = (tmp_path / "sudo.log").read_text().splitlines()
    assert any(line.startswith("goldbot stat -c %Y") and "supervisor.json" in line for line in log)
    assert not any(line.startswith("root ") for line in log)


def test_service_user_output_reaches_roots_terminal_without_escapes(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    p = box.run("--rollback", box.c1, env={"EVIL": "1"})
    assert p.returncode == 0, p.stdout + p.stderr
    assert "svc" in p.stdout + p.stderr and "\x1b" not in p.stdout + p.stderr and "\x07" not in p.stdout + p.stderr


@pytest.mark.skipif(not _ps_works(), reason="needs `ps` to find and kill the output filter; the sandbox forbids it")
def test_a_dropped_session_does_not_kill_a_deploy_midway(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    p = box.run("--rollback", box.c1, env={"KILL_FILTER": "1"})
    assert (tmp_path / "filter_killed").exists()                         # the filter really died mid-run
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "rolled_back_manual" and box.head() == box.c1
    assert aux_state(box.aux) == (4, 4, 3)


def test_github_overrides_the_service_users_git_on_the_floor(tmp_path):
    """The floor is checked against GitHub's compare API too (root, independent of the service user's .git)."""
    box = Box(tmp_path, running="c2", aux=5)
    (tmp_path / "floor").write_text(box.c1 + "\n")
    (tmp_path / "compare.json").write_text(json.dumps({"status": "behind"}))    # GitHub: target is older
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1 and "rollback floor" in box.records()[-1]["detail"]
    (tmp_path / "compare.json").write_text(json.dumps({"status": "identical"}))
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr


def _health(path: Path, **statuses: str) -> None:
    path.write_text(json.dumps({"ts": "2026-10-20T09:30:00Z", "status": "ok",
                                "checks": [{"name": n.replace("__", ":"), "status": st, "reason": "x"}
                                           for n, st in statuses.items()]}))


def test_a_deploy_that_worsens_health_is_reported_degraded_not_rolled_back(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", supervisor="ok", daily_cap__icm="warn", news="fail", tick="ok")
    _health(tmp_path / "health_after.json", supervisor="warn", daily_cap__icm="warn", news="fail", tick="ok",
            engine__icm="fail")
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed_degraded" and box.head() == box.c2           # no automatic rollback
    assert "deployed (degraded: engine:icm,supervisor)" in rec["detail"]
    log = (tmp_path / "sudo.log").read_text()
    assert "goldbot bash -c" in log and "health --out" in log                       # run as the service user


def _stop_engine(box: Box) -> None:
    st = json.loads((box.t / "units.json").read_text())
    st["units"]["goldbot-engine@icm-demo.service"] = {"enabled": False, "active": False}
    (box.t / "units.json").write_text(json.dumps(st))


def test_an_engine_stopped_on_purpose_for_the_deploy_is_not_a_degradation(tmp_path):
    """S13: the engine unit is disabled before goldbot-deploy; its heartbeat reads ok in the baseline, stale 90 s later."""
    box = Box(tmp_path, running="c1", aux=4)
    _stop_engine(box)
    _health(tmp_path / "health_before.json", **{"engine_loop:icm-demo": "ok", "engine:icm-demo": "ok", "supervisor": "ok"})
    _health(tmp_path / "health_after.json", **{"engine_loop:icm-demo": "fail", "engine:icm-demo": "warn", "supervisor": "ok"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed" and "engine stopped for the deploy: icm-demo" in rec["detail"]


def test_a_stopped_engine_does_not_hide_another_degraded_check(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _stop_engine(box)
    _health(tmp_path / "health_before.json", **{"engine_loop:icm-demo": "ok", "supervisor": "ok"})
    _health(tmp_path / "health_after.json", **{"engine_loop:icm-demo": "fail", "supervisor": "warn"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed_degraded" and "(degraded: supervisor)" in rec["detail"]
    assert "engine stopped for the deploy: icm-demo" in rec["detail"]


def test_a_stopped_engines_reconcile_failure_is_still_degraded(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _stop_engine(box)
    _health(tmp_path / "health_before.json", **{"engine_loop:icm-demo": "ok", "reconcile:icm-demo": "ok"})
    _health(tmp_path / "health_after.json", **{"engine_loop:icm-demo": "fail", "reconcile:icm-demo": "fail"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed_degraded" and "(degraded: reconcile:icm-demo)" in rec["detail"]


def test_a_running_engine_that_goes_stale_is_still_degraded(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", **{"engine_loop:icm-demo": "ok"})
    _health(tmp_path / "health_after.json", **{"engine_loop:icm-demo": "fail"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed_degraded" and "degraded: engine_loop:icm-demo" in rec["detail"]


def test_an_unchanged_or_better_health_is_a_plain_deploy(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", supervisor="warn", news="fail")
    _health(tmp_path / "health_after.json", supervisor="ok", news="fail")
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed"


def test_the_embedded_comparison_agrees_with_the_health_module(tmp_path):
    import re as _re

    from goldbot.ops import health
    code = _re.search(r"WORSE_PY=\$\(cat <<'PY'\n(.*?)\nPY\n\)", SCRIPT.read_text(), _re.S)
    assert code, "WORSE_PY not found in goldbot-deploy.sh"
    before, after = tmp_path / "b.json", tmp_path / "a.json"
    _health(before, a="ok", b="warn", c="fail", gone="fail")
    _health(after, a="fail", b="ok", c="fail", new="warn", other="ok")
    out = subprocess.run([sys.executable, "-I", "-c", code.group(1), str(before), str(after)], capture_output=True,
                         text=True).stdout.strip()
    expect = health.worsened(health.HealthReport.model_validate_json(after.read_text()),
                             health.HealthReport.model_validate_json(before.read_text()))
    assert out == ",".join(expect) == "a,new"


def test_the_root_reads_the_sha_only_approval_file_the_bot_writes(tmp_path):
    """A15: approved.json holds only {"sha": ...} (who tapped is in the audit log); read_approval needs nothing else."""
    import getpass

    from goldbot.ops.deploy import DeployWatch
    sha = "b" * 40
    w = DeployWatch(tmp_path, tmp_path)
    w.dir.mkdir(parents=True)
    (w.dir / "pending.json").write_text(json.dumps({"sha": sha}))
    assert w.approve(sha)
    assert BASH is not None
    script = (f'source "{SCRIPT}"; APPROVED="{w.dir / "approved.json"}"; OWNER="{getpass.getuser()}"\n'
              'read_approval\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == sha, out.stderr


def test_service_listing_uses_plain_so_a_failed_or_activating_unit_bullet_is_never_read_as_a_name():
    # systemctl prefixes non-active units with "●"; without --plain, awk '{print $1}' returned "●" as a unit name and
    # every deploy was judged unstable and rolled back (2026-10-18, chart-fetch oneshot "activating" every 60 s)
    src = (Path(__file__).resolve().parents[1] / "goldbot/ops/linux/goldbot-deploy.sh").read_text()
    listings = [ln for ln in src.splitlines() if "systemctl list-units" in ln and "awk '{print $1}'" in ln]
    assert listings and all("--plain" in ln for ln in listings)


def test_the_stability_check_skips_timer_driven_oneshot_units():
    # goldbot-chart-fetch.service is a static oneshot fired every 60 s; requiring it "active" for 90 s rolled back
    # every brain deploy (2026-10-18 13:51, 13:55, 14:13 UTC)
    src = (REPO / "goldbot/ops/linux/goldbot-deploy.sh").read_text()
    body = src.split("healthy() {", 1)[1].split("\n}\n", 1)[0]
    assert 'systemctl show -p Type --value "$s")" = oneshot ] && continue' in body
    assert body.index("= oneshot ] && continue") < body.index('systemctl is-active --quiet "$s"')


# ------------------------------------------------------------------ staging, adaptive health window, order
def _web_commit(box: Box, text: str, lock: str | None = None) -> str:
    files = {"web/src.txt": text, "web/package.json": "{}"}
    if lock is not None:
        files["uv.lock"] = lock
    return _commit(box.origin, files, f"web {text}")


def _clock(box: Box) -> int:
    return int((box.t / "clock").read_text())


def _lines(box: Box, name: str) -> list[str]:
    f = box.t / name
    return f.read_text().splitlines() if f.exists() else []


def _last(box: Box) -> str:
    return box.records()[-1]["result"]


def test_stage_prebuilds_without_touching_a_service_and_is_idempotent(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    sha = _web_commit(box, "v1", lock="lock-1")
    before = box.head()
    p = box.run("--stage", sha)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.calls() == [] and box.head() == before and box.records() == []      # no service, no checkout, no log
    d = tmp_path / "stage" / sha
    manifest = dict(x.split("=", 1) for x in (d / "manifest").read_text().splitlines())
    assert manifest["dist"] == "yes" and len(manifest["dist_sha256"]) == 64
    assert (d / "web" / "dist" / "index.html").read_text().strip() == "v1" and not (d / "web" / "node_modules").exists()
    uv = _lines(box, "uv.log")
    assert not (d / ".venv").exists() and len(uv) == 1 and "sync -q --frozen --extra live" in uv[0]
    # the build ran in a memory-capped cgroup as the service user, and nothing in the stage was written by root
    assert "MemoryMax=512M" in _lines(box, "systemd_run.log")[0]
    assert not any(line.startswith("root ") for line in (tmp_path / "sudo.log").read_text().splitlines())
    builds = len(_lines(box, "npm.log"))
    again = box.run("--stage", sha)
    assert again.returncode == 0 and "already staged" in again.stdout and len(_lines(box, "npm.log")) == builds


def test_stage_refuses_anything_but_a_sha_and_a_non_brain_box_and_a_non_fast_forward(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    for bad in ("latest", "abc", "../../etc", "G" * 40, box.c2.upper()):
        assert box.run("--stage", bad).returncode != 0
    assert box.run("--stage").returncode == 2                                  # usage
    assert not (tmp_path / "stage").exists() or not list((tmp_path / "stage").iterdir())
    p = box.run("--stage", box.c1)                                             # older than what runs
    assert p.returncode == 1 and "not a fast-forward" in p.stdout
    (tmp_path / "role").write_text("mt5\n")
    assert box.run("--stage", box.c2).returncode == 1
    assert box.calls() == [] and _lines(box, "npm.log") == []


def test_the_deploy_reuses_a_verified_stage_even_for_the_merge_commit_with_the_same_tree(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    sha = _web_commit(box, "v1")
    assert box.run("--stage", sha).returncode == 0
    _git(box.origin, "commit", "-q", "--allow-empty", "-m", "merge commit with the PR head's tree")
    merge = _git(box.origin, "rev-parse", "HEAD")
    assert merge != sha and _git(box.origin, "rev-parse", f"{merge}^{{tree}}") == _git(box.origin, "rev-parse", f"{sha}^{{tree}}")
    builds = len(_lines(box, "npm.log"))
    p = box.run(merge)
    assert p.returncode == 0, p.stdout + p.stderr
    assert _last(box) == "deployed" and box.head() == merge
    assert len(_lines(box, "npm.log")) == builds                                # no second npm ci / build
    assert "reused the verified stage" in p.stdout
    assert (box.root / "web" / "dist" / "index.html").read_text().strip() == "v1"


def test_a_tampered_or_missing_stage_is_never_used(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    sha = _web_commit(box, "v1")
    assert box.run("--stage", sha).returncode == 0
    (tmp_path / "stage" / sha / "web" / "dist" / "index.html").write_text("evil")      # content no longer matches
    builds = len(_lines(box, "npm.log"))
    p = box.run(sha)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "reused" not in p.stdout and len(_lines(box, "npm.log")) == builds + 2         # npm ci + build as before
    assert (box.root / "web" / "dist" / "index.html").read_text().strip() == "v1"
    # a symlink inside the stage dist is refused too
    box2 = Box(tmp_path / "b", running="c1", aux=4)
    sha2 = _web_commit(box2, "v2")
    assert box2.run("--stage", sha2).returncode == 0
    (tmp_path / "b" / "stage" / sha2 / "web" / "dist" / "link").symlink_to("/etc/passwd")
    p2 = box2.run(sha2)
    assert p2.returncode == 0 and "reused" not in p2.stdout


def test_the_adaptive_window_passes_after_30_s_and_the_deploy_reports_how_long(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    t0 = _clock(box)
    assert box.run(box.c2).returncode == 0
    waited = _clock(box) - t0
    rec = box.records()[-1]
    assert rec["result"] == "deployed" and 30 <= waited < 45 and "after 3" in rec["detail"]
    assert "stable for 90 s" not in rec["detail"]


def test_a_manual_rollback_and_the_recovery_still_wait_the_full_90_s(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    t0 = _clock(box)
    assert box.run("--rollback", box.c1).returncode == 0
    assert _clock(box) - t0 >= 90
    assert not (tmp_path / "watch_spawned").exists()                            # no watcher for a rollback


def test_a_stale_heartbeat_since_the_restart_fails_the_window_and_rolls_back(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    t0 = _clock(box)
    p = box.run(box.c2, env={"STAT_MTIME": "1"})                                # nothing writes a fresh heartbeat
    assert p.returncode == 1
    assert _last(box) in ("rolled_back", "failed")
    assert _clock(box) - t0 >= 90                                               # it waited its 90 s before giving up


def test_a_restart_inside_the_window_rolls_back_at_once(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    t0 = _clock(box)
    p = box.run(box.c2, env={"BUMP_AFTER": "9"})                                # NRestarts rises at the first poll
    assert p.returncode == 1 and _last(box) == "rolled_back" and box.head() == box.c1
    assert _clock(box) - t0 < 60 + 90                                           # fast fail, then the recovery's full wait


def test_the_engine_restarts_right_after_the_supervisor_and_before_the_other_services(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    assert box.run(box.c2).returncode == 0
    order = [a.split()[1] for a in box.actions() if a.startswith("restart")]
    assert order[0] == "goldbot-supervisor.service" and order[1] == "goldbot-engine@icm-demo.service"
    assert set(order[2:]) == {"goldbot-api.service", "goldbot-scheduler.service", "goldbot-telegram.service"}
    assert "goldbot-engine@vantage-demo.service" not in order                  # a disabled stray is never started


def test_the_report_starts_a_watcher_that_rolls_back_a_later_restart_and_otherwise_ends_quietly(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    assert box.run(box.c2).returncode == 0
    assert "--watch" in (tmp_path / "watch_spawned").read_text()
    watch = (tmp_path / "var" / "watch").read_text().splitlines()
    assert watch[0].split()[:2] == [box.c2, box.c1] and "goldbot-engine@icm-demo.service 0" in watch
    assert not any(w.startswith("goldbot-engine@vantage") for w in watch)
    saved = (tmp_path / "var" / "watch").read_text()
    # quiet: the watcher runs to its deadline and changes nothing
    t0 = _clock(box)
    assert box.run("--watch").returncode == 0
    assert _last(box) == "deployed" and box.head() == box.c2 and not (tmp_path / "var" / "watch").exists()
    assert _clock(box) - t0 >= 50
    # a restart after the report: rolled back, audited
    first, rest = saved.split("\n", 1)
    target, previous, _ = first.split()
    (tmp_path / "var" / "watch").write_text(f"{target} {previous} {_clock(box) + 60}\n{rest}")      # a fresh deadline
    (tmp_path / "bump").write_text("")
    (box.root / "state" / "deploy_window.json").unlink()
    p = box.run("--watch")
    assert p.returncode == 1, p.stdout + p.stderr
    assert box.head() == box.c1 and _last(box) in ("rolled_back", "failed")
    w = json.loads((box.root / "state" / "deploy_window.json").read_text())   # ADR 0094: its restarts' alerts held
    assert w["until"] >= _clock(box) + 20 * 60 - 5


def test_a_watcher_for_a_version_that_no_longer_runs_does_nothing(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "watch").write_text(f"{box.c2} {box.c1} 9999999999\ngoldbot-api.service 0\n")
    assert box.run("--watch").returncode == 0 and box.actions() == [] and box.records() == []
    (tmp_path / "var" / "watch").write_text("garbage\n")
    assert box.run("--watch").returncode == 0 and box.actions() == []
    assert box.run("--watch", "extra").returncode == 2


def test_the_heartbeat_service_list_matches_the_health_checks():
    src = SCRIPT.read_text()
    listed = set(next(ln for ln in src.splitlines() if ln.startswith("BEAT_SERVICES=")).split('"')[1].split())
    from goldbot.ops.checks._base import HEARTBEAT_SERVICES
    assert listed == set(HEARTBEAT_SERVICES)


def test_services_stop_before_the_checkout_and_start_after_it_engine_last_out_first_in(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    heads = [x.split() for x in _lines(box, "stop_heads")]
    assert heads and all(h == box.c1 for h, _ in heads)                         # every stop happened on the OLD commit
    names = [n for _, n in heads]
    assert set(names) == {"goldbot-api.service", "goldbot-scheduler.service", "goldbot-telegram.service",
                          "goldbot-supervisor.service", "goldbot-engine@icm-demo.service"}      # enabled units only
    assert names[-1] == "goldbot-engine@icm-demo.service" and names.index("goldbot-supervisor.service") > names.index("goldbot-api.service")
    acts = [a.split()[0] for a in box.actions()]
    assert acts == ["stop"] * len(names) + ["restart"] * len(acts[len(names):])    # all stops, then all (re)starts
    m = re.search(r"engine down for (\d+) s", p.stdout)
    assert m and int(m.group(1)) <= 10 and "engine down" in box.records()[-1]["detail"]


def test_the_rollback_stops_before_restoring_the_old_commit_too(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    box.units({"fail_at": box.c2})                                              # the new commit never becomes healthy
    assert box.run(box.c2).returncode == 1 and _last(box) == "rolled_back"
    acts = [a.split()[0] for a in box.actions()]
    n = acts.index("restart")
    second = acts[n:]
    assert "stop" in second and second.index("stop") < second.index("restart", second.index("stop"))
    heads = [x.split()[0] for x in _lines(box, "stop_heads")]
    assert heads[0] == box.c1 and heads[-1] == box.c2                           # the restore stops on the commit it leaves


def test_the_deploy_check_itself_is_never_a_degradation(tmp_path):
    # the `deploy` check warns about the PREVIOUS deploy record: a degraded deploy made every later one degraded
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", supervisor="ok", deploy="ok")
    _health(tmp_path / "health_after.json", supervisor="ok", deploy="warn")
    assert box.run(box.c2).returncode == 0
    assert _last(box) == "deployed"
    box2 = Box(tmp_path / "b", running="c1", aux=4)                                     # a real one is still named
    _health(tmp_path / "b" / "health_before.json", supervisor="ok", deploy="ok")
    _health(tmp_path / "b" / "health_after.json", supervisor="warn", deploy="warn")
    assert box2.run(box2.c2).returncode == 0
    assert box2.records()[-1]["result"] == "deployed_degraded" and "degraded: supervisor)" in box2.records()[-1]["detail"]


def test_a_transient_engine_warn_right_after_the_restart_is_not_a_degradation(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", supervisor="ok", engine__icm="ok")
    _health(tmp_path / "health_after_1.json", supervisor="ok", engine__icm="warn")     # stale bars right after restart
    _health(tmp_path / "health_after_2.json", supervisor="ok", engine__icm="ok")       # a decision bar later
    _health(tmp_path / "health_after.json", supervisor="ok", engine__icm="ok")
    assert box.run(box.c2).returncode == 0
    assert _last(box) == "deployed"


def test_an_engine_warn_that_persists_after_the_rechecks_is_still_degraded(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _health(tmp_path / "health_before.json", supervisor="ok", engine__icm="ok")
    _health(tmp_path / "health_after.json", supervisor="ok", engine__icm="warn")
    assert box.run(box.c2).returncode == 0
    assert _last(box) == "deployed_degraded" and "engine:icm" in box.records()[-1]["detail"]


# ---------------------------------------------------------------- incident 2026-10-20: a rollback left services stopped
# (docs/incidents/2026-10-20-deploy-rollback-left-services-stopped.md)
FULL_BOX = {"goldbot-news.service": True}
INPUTS = ("goldbot-api.service", "goldbot-scheduler.service", "goldbot-telegram.service", "goldbot-news.service")


def _incident_units(box: Box, fail: dict[str, str], probe: bool = True) -> None:
    """The brain at 11:48: every service running, engine@icm-probe enabled but not yet active (newly enabled)."""
    st: dict[str, Any] = {"units": {n: {"enabled": e, "active": e} for n, e in {**UNITS, **FULL_BOX}.items()},
                          "fail_units": fail}
    if probe:
        st["units"]["goldbot-engine@icm-probe.service"] = {"enabled": True, "active": False}
    (box.t / "units.json").write_text(json.dumps(st))


def _active(box: Box) -> dict[str, bool]:
    st = json.loads((box.t / "units.json").read_text())
    return {n: bool(u.get("active")) and n not in st.get("fail_units", {}) for n, u in st["units"].items()}


def test_incident_a_newly_enabled_engine_blocked_by_its_bridge_does_not_roll_back_or_stop_anything(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _incident_units(box, {"goldbot-engine@icm-probe.service": "*"})
    _health(tmp_path / "health_before.json", supervisor="ok", **{"engine_loop:icm-demo": "ok", "bridge:icm-demo": "ok"})
    _health(tmp_path / "health_after.json", supervisor="ok", **{"engine_loop:icm-demo": "ok", "bridge:icm-demo": "ok",
                                                                 "bridge:icm-probe": "ok", "terminal:icm-probe": "fail",
                                                                 "bridge_compat:icm-probe": "fail"})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed_degraded" and box.head() == box.c2
    assert "engine@icm-probe blocked by its bridge (terminal:icm-probe,bridge_compat:icm-probe)" in rec["detail"]
    act = _active(box)
    assert all(act[u] for u in (*INPUTS, "goldbot-supervisor.service", "goldbot-engine@icm-demo.service"))
    restarts = [a.split()[-1] for a in box.actions() if a.startswith("restart")]
    assert restarts[-1] == "goldbot-engine@icm-probe.service"                   # the new engine last, never blocking
    assert "restart --no-block goldbot-engine@icm-probe.service" in box.calls()
    assert set(INPUTS) <= set(restarts)
    watch = (tmp_path / "var" / "watch").read_text().splitlines()               # the watcher does not judge it either
    assert not any(w.startswith("goldbot-engine@icm-probe") for w in watch)
    assert "pre goldbot-api.service" in watch and "pre goldbot-engine@icm-probe.service" not in watch


def test_a_newly_enabled_engine_down_with_its_bridge_ok_rolls_back_without_being_started_again(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _incident_units(box, {"goldbot-engine@icm-probe.service": "*"})
    _health(tmp_path / "health_before.json", supervisor="ok")
    _health(tmp_path / "health_after.json", supervisor="ok", **{"bridge:icm-probe": "ok", "terminal:icm-probe": "ok"})
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "rolled_back" and box.head() == box.c1
    assert "newly enabled engine@icm-probe did not start and its bridge is ok" in rec["detail"]
    assert "not running: none" in rec["detail"]
    probe = [i for i, a in enumerate(box.actions()) if "icm-probe" in a and a.split()[0] in ("start", "restart")]
    assert len(probe) == 1                                                      # the forward start only, never the rollback's
    act = _active(box)
    assert all(act[u] for u in (*INPUTS, "goldbot-supervisor.service", "goldbot-engine@icm-demo.service"))


def test_a_rollback_after_a_real_failure_restarts_every_service_that_ran_before(tmp_path):
    """The incident's rollback: one engine cannot start on either commit. Before the fix the first failed restart
    ended the start loop, leaving api, scheduler, telegram and news stopped."""
    box = Box(tmp_path, running="c1", aux=4)
    _incident_units(box, {}, probe=False)
    st = json.loads((box.t / "units.json").read_text())
    st["fail_after_stop"] = ["goldbot-engine@icm-demo.service"]                 # ran before, fails from the stop on
    (box.t / "units.json").write_text(json.dumps(st))
    _health(tmp_path / "health_before.json", supervisor="ok")
    _health(tmp_path / "health_after.json", supervisor="ok")
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "failed" and box.head() == box.c1
    assert "not running: engine@icm-demo" in rec["detail"]
    assert "running: supervisor,api,scheduler,telegram,news; not running: engine@icm-demo" in rec["detail"]
    st = json.loads((box.t / "units.json").read_text())
    assert all(st["units"][u]["active"] for u in (*INPUTS, "goldbot-supervisor.service"))
    assert not st["units"]["goldbot-engine@icm-demo.service"]["active"]
    assert "goldbot-engine@vantage-demo.service" not in " ".join(box.actions())  # a disabled stray stays untouched


def test_an_engine_that_was_healthy_before_and_is_not_after_still_rolls_back(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _incident_units(box, {}, probe=False)
    st = json.loads((box.t / "units.json").read_text())
    st["fail_units"] = {"goldbot-engine@icm-demo.service": box.c2}              # only the new code fails
    (box.t / "units.json").write_text(json.dumps(st))
    _health(tmp_path / "health_before.json", supervisor="ok", **{"bridge_compat:icm-demo": "ok"})
    _health(tmp_path / "health_after.json", supervisor="ok", **{"bridge_compat:icm-demo": "fail"})
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "rolled_back" and box.head() == box.c1             # the bridge excuse is for new engines only
    assert "not running: none" in rec["detail"]
    st = json.loads((box.t / "units.json").read_text())
    assert all(st["units"][u]["active"] for u in (*INPUTS, "goldbot-supervisor.service",
                                                  "goldbot-engine@icm-demo.service"))


def test_the_watchers_rollback_brings_back_what_ran_before_and_not_a_new_engine(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    _incident_units(box, {"goldbot-engine@icm-probe.service": "*"})
    _health(tmp_path / "health_before.json", supervisor="ok")
    _health(tmp_path / "health_after.json", supervisor="ok", **{"bridge_compat:icm-probe": "fail"})
    assert box.run(box.c2).returncode == 0
    saved = (tmp_path / "var" / "watch").read_text()
    first, rest = saved.split("\n", 1)
    target, previous, _ = first.split()
    (tmp_path / "var" / "watch").write_text(f"{target} {previous} {_clock(box) + 60}\n{rest}")
    (tmp_path / "bump").write_text("")
    n = len(box.actions())
    p = box.run("--watch")
    assert p.returncode == 1, p.stdout + p.stderr
    assert box.head() == box.c1 and _last(box) in ("rolled_back", "failed")
    assert not any("icm-probe" in a for a in box.actions()[n:] if a.split()[0] in ("start", "restart"))
    st = json.loads((box.t / "units.json").read_text())
    assert all(st["units"][u]["active"] for u in (*INPUTS, "goldbot-supervisor.service",
                                                  "goldbot-engine@icm-demo.service"))


def test_a_failed_git_command_says_why(tmp_path):
    with pytest.raises(AssertionError, match=r"exited 128: .*(does not exist|No such file)"):
        _run_git(["git", "clone", "-q", str(tmp_path / "nope"), str(tmp_path / "root")], _git_env(tmp_path))


def test_the_box_checkout_reads_nothing_of_the_machines_git(tmp_path, monkeypatch):
    """A runner or a hook can export GIT_DIR / GIT_INDEX_FILE or point GIT_CONFIG_GLOBAL at a file that makes any git
    call fail (the bare `git clone` of CI #167, #182, #217 inherited all of it); the box builds on its own."""
    (tmp_path / "bad.gitconfig").write_text("[core\n")                       # unparsable: a bare git exits 128
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "bad.gitconfig"))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "nowhere.idx"))
    box = Box(tmp_path / "box", running="c1")
    assert _git(box.root, "rev-parse", "HEAD") == box.c1
    bare = subprocess.run(["git", "clone", "-q", str(box.origin), str(tmp_path / "bare")], capture_output=True)
    assert bare.returncode != 0                                              # the old call, on the same poisoned env


# ---------------------------------------------------------------- MT5 box: the bridge must answer GET /health
# incident 2026-11-02 (docs/incidents/2026-11-02-multi-instrument.md): the probe box's deploy passed its stability
# window at 18:33:28 while the bridge only answered /health at 18:35:54. On an MT5 box the deploy now passes only once
# every bridge that ran before answers (any terminal token) within BRIDGE_ANSWER_S of the switch; else it rolls back.
FAKE_PROBE = """#!/bin/sh
echo "$*" >> "$T/probe.log"
if [ -f "$T/probe_kill" ] && [ ! -f "$T/probe_killed" ]; then    # the owner's Ctrl-C / a TERM mid-wait
  : > "$T/probe_killed"; kill -"$(cat "$T/probe_kill")" "$HARNESS_PID"; /bin/sleep 1
fi
if [ -f "$T/probe_at_clock" ]; then
  if [ "$(cat "$T/clock")" -ge "$(cat "$T/probe_at_clock")" ]; then echo ok; else echo noanswer; fi
  exit 0
fi
n=$(wc -l < "$T/probe.log" | tr -d ' ')
after=$(cat "$T/probe_after" 2>/dev/null || echo 0)
if [ "$after" -gt 0 ] && [ "$n" -ge "$after" ]; then cat "$T/probe_answer" 2>/dev/null || echo ok; else echo noanswer; fi
"""


SATURDAY_NOON = 1795262400          # 2026-11-21 12:00 UTC: outside the MT5 boxes' market-hours window
WEDNESDAY_NOON = 1795003200         # 2026-11-18 12:00 UTC: inside it (Mon-Fri 07:00-21:00 UTC)


def _mt5_box(tmp_path: Path, *, answer_after: int | None, token: str = "ok", at: int = SATURDAY_NOON,
             running: str = "c1") -> Box:
    box = Box(tmp_path, running=running, aux=None)
    (tmp_path / "role").write_text("mt5\n")
    (tmp_path / "clock").write_text(str(at))
    wine = tmp_path / "bin" / "wine"
    wine.write_text(FAKE_WINE)
    wine.chmod(0o755)
    (tmp_path / "units.json").write_text(json.dumps({"units": {
        "goldbot-bridge@icm-probe.service": {"enabled": True, "active": True}}}))
    if answer_after is not None:
        probe = tmp_path / "bin" / "goldbot-bridge-probe"
        probe.write_text(FAKE_PROBE)
        probe.chmod(0o755)
        (tmp_path / "probe_after").write_text(str(answer_after))
        (tmp_path / "probe_answer").write_text(token + "\n")
    return box


def test_an_mt5_deploy_whose_bridge_never_answers_health_rolls_back_after_8_minutes(tmp_path):
    box = _mt5_box(tmp_path, answer_after=0)                                   # /health never answers
    t0 = _clock(box)
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert box.head() == box.c1
    assert "bridge@icm-probe did not answer GET /health" in rec["detail"]
    # review F3: the old version is back, but its bridge does not answer either: `failed`, which alerts
    assert rec["result"] == "failed" and "bridge@icm-probe not answering GET /health" in rec["detail"]
    assert "CPU, not code" in rec["detail"]
    assert _clock(box) - t0 >= 480                                             # it waited its 8 minutes first
    assert all(ln.split() == ["8765", "20"] for ln in _lines(box, "probe.log"))   # the default port, 20 s each
    assert not (tmp_path / "watch_spawned").exists()


def test_an_mt5_deploy_passes_only_once_the_bridge_answers(tmp_path):
    box = _mt5_box(tmp_path, answer_after=4)                                   # answers on the 4th probe
    t0 = _clock(box)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed" and box.head() == box.c2
    assert len(_lines(box, "probe.log")) == 4 and _clock(box) - t0 < 480
    assert "bridge@icm-probe answers GET /health" in rec["detail"]


def test_a_bridge_that_answers_with_its_terminal_logged_out_still_passes_and_is_named(tmp_path):
    # a login a rollback cannot restore is not a code fault: deployed, and the detail says so
    box = _mt5_box(tmp_path, answer_after=1, token="not_logged_in")
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed" and "terminal not_logged_in" in rec["detail"]


def test_an_mt5_box_without_the_probe_says_the_bridge_was_not_checked(tmp_path):
    box = _mt5_box(tmp_path, answer_after=None)                                # older box: no probe installed
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "bridge /health not checked" in box.records()[-1]["detail"]


def test_the_bridge_port_comes_from_the_watchdogs_unit(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1)
    st = json.loads((tmp_path / "units.json").read_text())
    st["exec_start"] = {"goldbot-bridge-watchdog@icm-probe.service":
                        "{ path=/usr/local/sbin/goldbot-bridge-watchdog ; argv[]=/usr/local/sbin/goldbot-bridge-watchdog "
                        "icm-probe 8766 ; ignore_errors=no }"}
    (tmp_path / "units.json").write_text(json.dumps(st))
    assert box.run(box.c2).returncode == 0
    assert _lines(box, "probe.log") == ["8766 20"]


def test_a_brain_deploy_never_probes_a_bridge(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    probe = tmp_path / "bin" / "goldbot-bridge-probe"
    probe.write_text(FAKE_PROBE)
    probe.chmod(0o755)
    assert box.run(box.c2).returncode == 0 and _lines(box, "probe.log") == []



# ---------------------------------------------------------------- trading-safety review of #319
def test_f1_a_bridge_restarting_after_it_answered_still_rolls_back(tmp_path):
    """F1: answering once is not stable. Answers at 200 s, NRestarts rises at 230 s: rolled back."""
    box = _mt5_box(tmp_path, answer_after=0)
    t0 = _clock(box)
    (tmp_path / "probe_at_clock").write_text(str(t0 + 200))
    (tmp_path / "bump_at_clock").write_text(str(t0 + 230))
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "rolled_back" and box.head() == box.c1, rec
    assert "bridge@icm-probe stopped or restarted" in rec["detail"]


def test_f1_after_the_last_answer_it_waits_stable_s_and_the_watcher_covers_watch_s_more(tmp_path):
    box = _mt5_box(tmp_path, answer_after=0)
    t0 = _clock(box)
    (tmp_path / "probe_at_clock").write_text(str(t0 + 200))
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed"
    assert _clock(box) - t0 >= 200 + 30                                        # STABLE_S after the answer
    deadline = int((tmp_path / "var" / "watch").read_text().split()[2])
    assert deadline >= t0 + 200 + 90                                           # last answer + WATCH_S


@pytest.mark.parametrize("sig", ["INT", "TERM"])
def test_f2_a_signal_while_waiting_for_the_bridge_still_rolls_back_and_records_it(tmp_path, sig):
    box = _mt5_box(tmp_path, answer_after=0)
    (tmp_path / "probe_kill").write_text(sig)
    p = box.run(box.c2)
    assert (tmp_path / "probe_killed").exists()
    assert box.head() == box.c1, p.stdout + p.stderr
    assert box.records() and box.records()[-1]["result"] in ("rolled_back", "failed")


def test_f3_the_rollback_passes_when_the_old_bridge_answers(tmp_path):
    box = _mt5_box(tmp_path, answer_after=0)
    t0 = _clock(box)
    (tmp_path / "probe_at_clock").write_text(str(t0 + 600))                   # answers only after the forward window
    p = box.run(box.c2)
    assert p.returncode == 1
    rec = box.records()[-1]
    assert rec["result"] == "rolled_back" and box.head() == box.c1, rec


def test_l1_the_probe_runs_unprivileged_with_an_empty_environment(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1)
    assert box.run(box.c2).returncode == 0
    calls = _lines(box, "setpriv.log")
    assert calls and all("--reuid=nobody" in c and "-- env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin " in c for c in calls)


# ---------------------------------------------------------------- audit 2026-11-20 (ADR 0094): no bridge restart for
# nothing, and none in market hours unless --now. A deploy that changes no bridge file (goldbot/ops/bridge_files.py's
# BRIDGE_FILES_RE) only moves the checkout after the target's start check passes; one that does is refused Mon-Fri
# 07:00-21:00 UTC (exit 75, nothing changed) unless the owner's or Claude's `--now` says it is a safety fix.
def _ahead(box: Box, files: dict[str, str], msg: str) -> str:
    """A commit on top of origin's main (c2): the box must run c2 for the diff to be this commit's alone."""
    return _commit(box.origin, files, msg)


def test_a_deploy_without_a_bridge_file_moves_the_checkout_and_restarts_nothing(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON, running="c2")               # market hours: still allowed
    c3 = _ahead(box, {"docs/x.md": "doc\n", "goldbot/engine/runner.py": "x = 1\n"}, "brain only")
    p = box.run(c3)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == c3 and box.actions() == []
    rec = box.records()[-1]
    assert rec["result"] == "deployed" and "no bridge file changed" in rec["detail"], rec
    assert _lines(box, "start_check.log") == [f"{box.root} check icm-probe"]  # the target's code, in the checkout
    assert "mt5 " in (tmp_path / "sudo.log").read_text()                      # as the service user, never root
    assert not (tmp_path / "watch_spawned").exists() and _lines(box, "probe.log") == []


def test_a_start_check_that_finds_a_problem_restores_the_checkout_and_refuses(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {"docs/x.md": "doc\n"}, "docs")
    (tmp_path / "start_check_rc").write_text("3")
    p = box.run(c3)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "would not start" in rec["detail"] and box.head() == box.c2
    assert box.actions() == []
    assert '"' not in rec["detail"] and "\\" not in rec["detail"]          # the problem text kept the line valid


@pytest.mark.parametrize("rc", ["124", "137"])
def test_a_start_check_that_times_out_refuses_like_a_problem(tmp_path, rc):
    """Code review LOW3: a hung check (timeout's exit 124; 137 once -k had to KILL it, security L1) is a target whose
    bridge may not start: refused, never a full deploy that would restart the bridges onto it."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {"docs/x.md": "doc\n"}, "docs")
    (tmp_path / "start_check_rc").write_text(rc)
    p = box.run(c3)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "timed out" in rec["detail"] and box.head() == box.c2
    assert box.actions() == []


@pytest.mark.parametrize("rc", ["3", "124", "1"])
def test_a_checkout_that_cannot_be_restored_is_recorded_failed_never_kept(tmp_path, rc):
    """Code review LOW2: the old checkout could not be put back after the start check: `failed`, naming it."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {"docs/x.md": "doc\n"}, "docs")
    (tmp_path / "start_check_rc").write_text(rc)
    p = box.run(c3, env={"FAIL_CHECKOUT_TO": box.c2})
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "failed" and "checkout NOT restored" in rec["detail"], rec
    assert "kept" not in rec["detail"] and box.actions() == []


@pytest.mark.parametrize("case", ["target_crash", "no_temp_dir", "no_enabled_bridge"])
def test_a_start_check_that_cannot_run_restores_the_checkout_and_refuses(tmp_path, case):
    """ADR 0117 (amends 0094), trading-safety ruling 2026-12-01: an unchecked target never reaches a bridge restart. Any
    start-check exit but 0, 3 and a timeout (a crash, no temp dir, no enabled bridge) restores and refuses."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")         # Saturday: a full deploy would be allowed
    c3 = _ahead(box, {"docs/x.md": "doc\n"}, "docs")
    if case == "target_crash":
        (tmp_path / "start_check_rc").write_text("1")
    elif case == "no_temp_dir":
        shutil.rmtree(tmp_path / "tmp")                                       # check_dir_make fails: exit 4
    else:
        (tmp_path / "units.json").write_text(json.dumps({"units": {
            "goldbot-bridge@icm-probe.service": {"enabled": False, "active": False}}}))
    p = box.run(c3)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused", rec
    assert "no bridge file changed, but the target's start check could not run (exit " in rec["detail"], rec
    assert "previous checkout kept, nothing restarted" in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []
    if case == "no_enabled_bridge":
        assert "(exit 4: no enabled bridge)" in rec["detail"], rec


@pytest.mark.parametrize("case", ["dependencies", "no_start_check"])
def test_a_start_check_that_cannot_run_falls_through_only_for_the_ruled_exceptions(tmp_path, case):
    """The exceptions that restore and run the full deploy (with its own rollback), FULL_NOTE naming the case: the
    target changes dependencies (an old venv cannot import it), or has no start check at all."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")         # Saturday: restarts allowed
    if case == "dependencies":
        c3 = _ahead(box, {"pyproject.toml": "[project]\nname = 'x'\n"}, "deps")
        (tmp_path / "start_check_rc").write_text("1")
        why = "the target changes dependencies"
    else:
        _git(box.origin, "rm", "-q", "goldbot/ops/bridge_files.py")
        _git(box.origin, "commit", "-q", "-m", "no start check")
        c3 = _git(box.origin, "rev-parse", "HEAD")
        why = "the target has no start check"
    p = box.run(c3)
    assert p.returncode == 0, (p.stdout + p.stderr, box.records(), box.actions())
    assert box.head() == c3 and any(a.startswith("restart goldbot-bridge@icm-probe") for a in box.actions())
    detail = box.records()[-1]["detail"]
    assert "start check could not run (exit " in detail and why in detail, detail


@pytest.mark.parametrize("case", ["diff_error", "commit_lookup_error"])
def test_a_git_error_in_the_exception_tests_refuses_never_falls_through(tmp_path, case):
    """Security L1 on 1f600ada: `! g ...` is true on any non-zero exit, so a git error (128) took an exception and
    reached a bridge restart. Only `git diff --quiet` exit 1 means a dependency change, and "no start check" needs the
    target commit itself to be readable; any other exit refuses."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")         # Saturday: a full deploy would be allowed
    if case == "diff_error":
        c3 = _ahead(box, {"docs/x.md": "doc\n"}, "docs")
        (tmp_path / "start_check_rc").write_text("1")
        fail = "diff --quiet * -- pyproject.toml uv.lock"
    else:
        _git(box.origin, "rm", "-q", "goldbot/ops/bridge_files.py")   # the start check fails to import: exit 1
        _git(box.origin, "commit", "-q", "-m", "no start check")
        c3 = _git(box.origin, "rev-parse", "HEAD")
        fail = "cat-file -e *^{commit}"
    p = box.run(c3, env={"FAIL_GIT_ARGS": fail})
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused", rec
    assert "the target's start check could not run (exit " in rec["detail"] and "full deploy" not in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []


def test_a_falling_through_deploy_is_still_held_in_market_hours(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON, running="c2")
    c3 = _ahead(box, {"pyproject.toml": "[project]\nname = 'x'\n"}, "deps")
    (tmp_path / "start_check_rc").write_text("1")
    p = box.run(c3)
    assert p.returncode == 75, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "market hours" in rec["detail"] and "dependencies" in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []


def test_the_rollback_exception_is_kept_in_checkout_only():
    """MODE=rollback never reaches checkout_only today (main runs it for MODE=deploy only); the rule keeps the
    exception there too, so a later caller cannot turn a rollback (recovery) into a refusal."""
    body = SCRIPT.read_text().split("\ncheckout_only() {", 1)[1].split("\n}\n", 1)[0]
    assert '[ "$MODE" = rollback ]' in body and "a rollback" in body


@pytest.mark.parametrize("mode", ["rollback", "deploy"])
def test_checkout_only_with_an_unrunnable_check_falls_through_for_a_rollback_and_refuses_a_deploy(mode):
    """ADR 0117 exception 1, called directly (main never calls checkout_only for a rollback today)."""
    assert BASH is not None
    script = (f'source "{SCRIPT}"; set +e; MODE={mode}; CUR={"a" * 40}; TARGET={"b" * 40}; FULL_NOTE=""\n'
              'g() { return 0; }                                 # checkout ok; no dependency change; the check exists\n'
              'bridge_start_check() { printf boom; return 1; }   # the target crashes\n'
              'restore_checkout() { echo restored; }\n'
              'refuse() { echo "REFUSED $*"; exit 1; }\n'
              'log() { echo "LOG $*"; }\n'
              'checkout_only; echo "rc=$? note=$FULL_NOTE"\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    assert out[0] == "restored", out
    if mode == "rollback":
        assert out[1:] == ["rc=1 note=start check could not run (exit 1), full deploy: a rollback; "], out
    else:
        assert out[1:] == ["REFUSED no bridge file changed, but the target's start check could not run (exit 1: boom); "
                           "previous checkout kept, nothing restarted"], out


def test_a_failed_checkout_of_the_target_refuses_and_restarts_nothing(tmp_path):
    """Trading-safety ruling 2026-12-01 (ADR 0117): no fall-through, since the full deploy's switch_to runs the identical
    checkout, only after stopping every unit, and repairs nothing. Here a dirty tracked file the target changes."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")         # Saturday: a full deploy would be allowed
    c3 = _ahead(box, {".gitignore": "config/settings.local.yaml\nstate/\nlogs/\n"}, "ignore logs")
    (box.root / ".gitignore").write_text("local edit\n")
    p = box.run(c3)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused", rec
    assert "no bridge file changed, but the checkout of the target failed (git status as mt5 in " in rec["detail"], rec
    assert "previous checkout kept, nothing restarted" in rec["detail"] and "full deploy" not in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == [] and _lines(box, "start_check.log") == []


@pytest.mark.parametrize("dirty", ["unstaged", "staged"])
def test_a_bridge_deploy_with_tracked_changes_in_the_checkout_refuses_before_stopping_anything(tmp_path, dirty):
    """Trading-safety hardening (ADR 0117): the bridge-files-changed full path checks the target commit and a clean
    tracked tree before stop_all; a switch that would fail is refused while every unit still runs."""
    box = _mt5_box(tmp_path, answer_after=1)                       # runs c1; c2 changes goldbot/config.py
    f = box.root / "goldbot" / "db" / "migrations.py"              # a tracked file c2 also changes
    f.write_text(f.read_text() + "# local edit\n")
    if dirty == "staged":
        _git(box.root, "add", "goldbot/db/migrations.py")
    p = box.run(box.c2)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "tracked changes" in rec["detail"] and "nothing stopped" in rec["detail"], rec
    assert box.head() == box.c1 and box.actions() == []


def test_a_bridge_change_in_market_hours_is_refused_unless_now(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON)
    p = box.run(box.c2)                                                       # c2 changes goldbot/config.py
    assert p.returncode == 75, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "market hours" in rec["detail"] and "--now" in rec["detail"]
    assert box.head() == box.c1 and box.actions() == []
    p = box.run(box.c2, "--now", "--live-fault", "exit fix")
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c2 and box.records()[-1]["result"] == "deployed"
    assert "--now" in box.records()[-1]["detail"] and "live fault: exit fix" in box.records()[-1]["detail"]


@pytest.mark.parametrize("at", [SATURDAY_NOON, WEDNESDAY_NOON - 6 * 3600, WEDNESDAY_NOON + 9 * 3600])
def test_a_bridge_change_outside_market_hours_restarts_the_bridges(tmp_path, at):
    box = _mt5_box(tmp_path, answer_after=1, at=at)                           # Sat noon, Wed 06:00, Wed 21:00
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c2 and any(a.startswith("restart goldbot-bridge@icm-probe") for a in box.actions())


def test_a_bridge_requirements_change_is_a_bridge_change(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON, running="c2")
    c3 = _ahead(box, {"goldbot/ops/linux/mt5-bridge-requirements.txt": "x==1\n"}, "pins")
    assert box.run(c3).returncode == 75 and box.head() == box.c2


def test_an_mt5_rollback_in_market_hours_is_not_held_back(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON)
    _git(box.root, "checkout", "-q", "--detach", box.c2)
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c1


def test_the_brain_ignores_market_hours_and_opens_its_alert_window(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    (tmp_path / "clock").write_text(str(WEDNESDAY_NOON))
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    w = json.loads((box.root / "state" / "deploy_window.json").read_text())
    assert w["source"] == "goldbot-deploy" and w["from"] <= WEDNESDAY_NOON + 5
    assert w["until"] >= _clock(box) + 20 * 60 - 5                          # the report + 20 min
    assert "goldbot " in (tmp_path / "sudo.log").read_text()


def test_a_refused_brain_deploy_opens_no_alert_window(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    box.ci("failure")
    assert box.run(box.c2).returncode == 1
    assert not (box.root / "state" / "deploy_window.json").exists()


def test_now_without_a_target_is_a_usage_error(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    assert box.run("--now").returncode == 2


# ---------------------------------------------------------------- trading-safety LOW A1: the load validators before a
# restart. ops/accounts.load_accounts (shared_arm_problems, cohort_clashes, ...) and exploration.config_for
# (shared_rl_problems) raise on a bad config; a target whose engines would refuse to start must never stop the running
# ones (their time barrier, Friday cut and orphan handling run only while they run). The brain runs both from the
# TARGET's code, as the service user, on a temporary copy, before anything moves or restarts.
FAKE_ACCOUNTS = """
import os
from pathlib import Path
from types import SimpleNamespace
HERE = Path(__file__).resolve()
MODE = (HERE.parents[2] / "config" / "preflight_mode.txt").read_text().strip()
def load_accounts(path=None, *, logins=True):
    with open(os.path.join(os.environ["T"], "preflight.log"), "a") as fh:
        fh.write(f"load logins={logins} {HERE}\\n")
    if MODE == "hang":                              # a slow target, interrupted by a test (TERM honoured)
        import time
        time.sleep(40)
    if MODE == "ignore_term":                       # a hung target: TERM ignored, and a child holding stdout open
        import signal, subprocess, sys, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        subprocess.Popen([sys.executable, "-c",
                          "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(45)"])
        time.sleep(40)
    if MODE == "bad_accounts":
        raise ValueError('config/accounts.yaml: RBR15RL is on icm-demo and icm-probe outside the "variant" cohort')
    return {"icm-demo": SimpleNamespace(account_id="icm-demo", enabled=True),
            "icm-probe": SimpleNamespace(account_id="icm-probe", enabled=True),
            "vantage-demo": SimpleNamespace(account_id="vantage-demo", enabled=False)}
"""
FAKE_EXPLORATION = """
import os
from pathlib import Path
MODE = (Path(__file__).resolve().parents[2] / "config" / "preflight_mode.txt").read_text().strip()
def config_for(acc, *a, **k):
    with open(os.path.join(os.environ["T"], "preflight.log"), "a") as fh:
        fh.write(f"config_for {acc.account_id} state_dir={k.get('state_dir')}\\n")
    if MODE == "bad_rl" and acc.account_id == "icm-probe":
        raise ValueError("icm-probe: shared rl arm RBR15RL registered off a variant account")
    return None
"""


def _validators(box: Box, mode: str) -> str:
    return _commit(box.origin, {"goldbot/ops/accounts.py": FAKE_ACCOUNTS, "goldbot/engine/__init__.py": "",
                                "goldbot/engine/exploration.py": FAKE_EXPLORATION,
                                "config/preflight_mode.txt": mode + "\n"}, f"validators {mode}")


@pytest.mark.parametrize(("mode", "words"), [("bad_accounts", "accounts.yaml"), ("bad_rl", "icm-probe")])
def test_a_target_whose_validators_raise_is_refused_and_nothing_restarts(tmp_path, mode, words):
    box = Box(tmp_path, running="c2", aux=5)
    c3 = _validators(box, mode)
    p = box.run(c3)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "account validators" in rec["detail"] and words in rec["detail"], rec
    assert "nothing restarted" in rec["detail"] and '"' not in rec["detail"]
    assert box.head() == box.c2 and box.actions() == []                  # old checkout, old engines still running
    assert words in p.stdout                                              # the error is printed


def test_the_validators_run_from_the_target_code_as_the_service_user(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    c3 = _validators(box, "good")
    p = box.run(c3)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed" and box.head() == c3
    log = _lines(box, "preflight.log")
    assert log[0].startswith("load logins=False ") and str(box.root) not in log[0]     # a temp copy of the target
    assert log[1:] == ["config_for icm-demo state_dir=None", "config_for icm-probe state_dir=None"]   # enabled only
    sudo = (tmp_path / "sudo.log").read_text()
    assert any(line.startswith("goldbot ") and "-I -c import os, sys" in line for line in sudo.splitlines())
    assert "from goldbot.ops.accounts import load_accounts" in sudo


TIMEOUT_K = shutil.which("timeout")


@pytest.mark.skipif(TIMEOUT_K is None, reason="needs GNU coreutils timeout (-k), as on the VMs")
def test_a_validator_target_that_ignores_sigterm_is_killed_and_refused_as_a_timeout(tmp_path):
    """Security L1: without -k a target that ignores TERM (or leaves a child holding stdout) hangs the deploy and its
    lock forever; timeout -k kills the whole group, and its exit 137 is a timeout like 124."""
    box = Box(tmp_path, running="c2", aux=5)
    c3 = _validators(box, "ignore_term")
    t0 = time.monotonic()
    p = box.run(c3, env={"TEST_START_CHECK_S": "2", "TEST_KILL_AFTER_S": "1"})
    assert time.monotonic() - t0 < 30, "the hung target was not killed"
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "account validators timed out after 2 s" in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []


HANG_ON_IMPORT = """import signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(45)"])
time.sleep(40)
"""


@pytest.mark.skipif(TIMEOUT_K is None, reason="needs GNU coreutils timeout (-k), as on the VMs")
def test_a_settings_check_that_ignores_sigterm_is_killed_and_refused_as_a_timeout(tmp_path):
    """Security L1: the settings check had no timeout at all; now it is bounded as the validators are."""
    box = Box(tmp_path, running="c2", aux=5)
    box.local("risk:\n  max_risk: 0.01\n")
    c3 = _commit(box.origin, {"goldbot/config.py": HANG_ON_IMPORT + CONFIG_NEW}, "settings model hangs on import")
    t0 = time.monotonic()
    p = box.run(c3, env={"TEST_START_CHECK_S": "2", "TEST_KILL_AFTER_S": "1"})
    assert time.monotonic() - t0 < 30, "the hung settings check was not killed"
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "settings.local.yaml check timed out after 2 s" in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []


def test_a_target_without_the_validators_is_noted_not_refused(tmp_path):
    box = Box(tmp_path, running="c1", aux=5)
    p = box.run(box.c2)
    assert "account validators not checked" in p.stdout
    assert not (tmp_path / "preflight.log").exists()


def test_the_deploy_script_is_not_a_bridge_file():
    """A change to goldbot-deploy.sh restarts no MT5 bridge (ADR 0094)."""
    from goldbot.ops.bridge_files import BRIDGE_FILES_RE
    assert not re.match(BRIDGE_FILES_RE, "goldbot/ops/linux/goldbot-deploy.sh")


def test_the_script_pins_and_exports_path(tmp_path):
    """Security I1: the root-run script never resolves a command through the caller's PATH (as goldbot-drift-report)."""
    assert BASH is not None
    script = f'PATH=/nowhere; source "{SCRIPT}"; printf "%s\\n" "$PATH"; /usr/bin/env | /usr/bin/grep "^PATH="'
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env={}, timeout=60)
    assert out.stdout.splitlines() == ["/usr/sbin:/usr/bin:/sbin:/bin", "PATH=/usr/sbin:/usr/bin:/sbin:/bin"], out


def test_every_check_timeout_kills_a_target_that_ignores_term():
    """Security L1: every bound comes from check_timeout (always -k), and every target-code check writes its output
    through owner_run_to (a file, never a `$(...)` pipe a straggler could hold: CI #591, uutils' timeout)."""
    text = SCRIPT.read_text()
    code = "\n".join(line.split(" #", 1)[0] for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert re.findall(r"\b(?:gnu)?timeout +[-\"$0-9]", code) == []                   # no timeout run directly
    assert 't=("$tb" -k "$KILL_AFTER_S" "${1:-$START_CHECK_S}")' in code
    for fn in ("validator_problems", "settings_problems", "bridge_start_check", "health_out"):
        body = text.split(f"\n{fn}() {{", 1)[1].split("\n}\n", 1)[0]
        assert "check_timeout" in body, fn
    for fn in ("validator_problems", "settings_problems", "bridge_start_check"):
        body = text.split(f"\n{fn}() {{", 1)[1].split("\n}\n", 1)[0]
        assert "owner_run_to " in body and '"${t[@]}" "${py[@]}"' in body and "$(as_owner" not in body, fn


@pytest.mark.parametrize(("have", "want"), [(("gnutimeout", "timeout"), "gnutimeout"), (("timeout",), "timeout"),
                                            ((), "")])
def test_check_timeout_prefers_gnu_timeout_which_kills_the_whole_group(tmp_path, have, want):
    """CI #591: on Ubuntu 26.04 `timeout` is uutils', whose KILL reaches only the direct child; GNU's is `gnutimeout`."""
    assert BASH is not None
    for name in have:
        (tmp_path / name).write_text("#!/bin/sh\n")
        (tmp_path / name).chmod(0o755)
    script = f'source "{SCRIPT}"; PATH="{tmp_path}"; t=(); check_timeout; echo "${{t[*]}}"; check_timeout 180; echo "${{t[*]}}"'
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    assert out == ([f"{want} -k 10 300", f"{want} -k 10 180"] if want else ["", ""]), out


def test_owner_run_to_returns_when_the_command_does_even_if_a_straggler_keeps_its_output_open(tmp_path):
    """CI #591: a straggler that outlives the command (uutils' timeout leaves it) holds a file, never the deploy."""
    assert BASH is not None
    script = (f'source "{SCRIPT}"; OWNER=x; as_owner() {{ "$@"; }}\n'
              f'owner_run_to "{tmp_path}" "{tmp_path}/out" bash -c \'(exec sleep 30) & echo hi; echo err >&2\'; '
              f'echo "rc=$?"; owner_read "{tmp_path}/out"\n')
    t0 = time.monotonic()
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60)
    assert time.monotonic() - t0 < 10, "waited for the straggler"
    assert out.stdout.splitlines() == ["rc=0", "hi"] and "err" not in out.stderr, out


def _tmp_copies(box: Box, kind: str) -> list[Path]:
    return sorted((box.t / "tmp").glob(f"goldbot-deploy-{kind}.*"))


@pytest.mark.skipif(TIMEOUT_K is None, reason="needs GNU coreutils timeout (-k), as on the VMs")
@pytest.mark.parametrize("int_ignored", [False, True])
@pytest.mark.parametrize("kind", ["validators", "check"])
def test_an_interrupted_check_leaves_no_temporary_copy_of_the_local_settings(tmp_path, kind, int_ignored):
    """Security L2: a TERM to the deploy's process group (systemctl stop of its unit) while a check runs left
    /tmp/goldbot-deploy-<kind>.* behind, holding a copy of settings.local.yaml. The check's own trap removes it; it runs
    once the bounded check ends (bash runs a trap after the foreground child), and nothing has moved or restarted.
    int_ignored: INT ignored at entry (a non-interactive `cmd &` parent) must not disable the TERM cleanup (security
    follow-up L1: one trap test per signal)."""
    import signal

    def ignore_int() -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    box = Box(tmp_path, running="c2", aux=5)
    box.local("risk:\n  max_risk: 0.01\n")
    if kind == "validators":
        c3 = _validators(box, "hang")
    else:
        c3 = _commit(box.origin, {"goldbot/config.py": HANG_ON_IMPORT + CONFIG_NEW}, "settings model hangs")
    assert BASH is not None
    p = subprocess.Popen([BASH, str(box.t / "harness.sh"), c3], env=box.env({"TEST_START_CHECK_S": "4",
                                                                                "TEST_KILL_AFTER_S": "1"}),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         preexec_fn=ignore_int if int_ignored else None)
    try:
        deadline = time.monotonic() + 60
        while not any((d / "config" / "settings.local.yaml").exists() for d in _tmp_copies(box, kind)):
            assert p.poll() is None and time.monotonic() < deadline, "the check never started"
            time.sleep(0.1)
        time.sleep(1)                                                    # inside the target's check now
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=60)
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
    deadline = time.monotonic() + 30
    while _tmp_copies(box, kind) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _tmp_copies(box, kind) == []
    assert box.head() == box.c2 and box.actions() == []


def test_the_temporary_copy_is_removed_only_when_it_is_the_checks_own():
    """Security L2: the cleanup removes only a mktemp directory of this script's own pattern under CHECK_TMP."""
    assert BASH is not None
    script = (f'source "{SCRIPT}"; OWNER=x; CHECK_TMP=/tmp\n'
              'as_owner() { echo "$*"; }\n'
              'for d in "" / /tmp /opt/goldbot /tmp/goldbot-deploy-validators.abc /tmp/goldbot-deploy-x.abcdef \\\n'
              '    "/tmp/goldbot-deploy-check.abcdef/.." /tmp/goldbot-deploy-check.abcDE9; do\n'
              '  CHECK_DIR=$d; check_dir_drop; echo "[$CHECK_DIR]"; done\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    assert [x for x in out if x.startswith("rm ")] == ["rm -rf -- /tmp/goldbot-deploy-check.abcDE9"], out
    assert all(x == "[]" for x in out if not x.startswith("rm ")), out


@pytest.mark.parametrize(("in_script", "int_at_entry", "ignored"), [
    ("", False, set()),                                     # nothing set: both cleanup traps, both reset after
    ("trap '' INT TERM", False, {"INT", "TERM"}),           # main's F2 window: neither touched
    ("", True, {"INT"}),                                    # INT ignored by the parent (`cmd &`): TERM still cleans up
    ("trap '' TERM", False, {"TERM"}),
])
def test_the_cleanup_traps_are_set_per_signal_and_never_unignore_the_f2_window(tmp_path, in_script, int_at_entry,
                                                                              ignored):
    """Security L2 + follow-up L1 / review F2: each of INT and TERM gets the cleanup trap only when it had none (one
    test per signal, so an inherited INT ignore cannot disable the TERM cleanup), and check_dir_drop resets only the
    traps it set: an ignored signal stays ignored throughout."""
    import signal

    def ignore_int() -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    assert BASH is not None
    script = (f'source "{SCRIPT}"; CHECK_TMP="{tmp_path}"\n'
              'as_owner() { "$@"; }\n'
              f'{in_script}\n'
              'check_dir_make check; [ -d "$CHECK_DIR" ] && echo exists\n'
              'echo "during INT [$(trap -p INT)]"; echo "during TERM [$(trap -p TERM)]"\n'
              'check_dir_drop\n'
              'echo "after INT [$(trap -p INT)]"; echo "after TERM [$(trap -p TERM)]"\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60,
                         preexec_fn=ignore_int if int_at_entry else None).stdout.splitlines()
    assert "exists" in out and list(tmp_path.iterdir()) == []
    for sig, code in (("INT", 130), ("TERM", 143)):
        ign = f"[trap -- '' SIG{sig}]"
        if sig in ignored:
            assert f"during {sig} {ign}" in out and f"after {sig} {ign}" in out, out
        else:
            assert f"during {sig} [trap -- 'check_dir_drop; exit {code}' SIG{sig}]" in out, out
            assert f"after {sig} []" in out, out


def test_a_manual_rollback_with_tracked_changes_refuses_before_stopping_anything(tmp_path):
    """ADR 0117 (decision 2026-12-01): the pre-stop check covers a manual --rollback too. A dirty tree already made the
    rollback's checkout fail, but only after every unit was stopped; refusing first lets the operator clean and retry."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    f = box.root / "goldbot" / "db" / "migrations.py"              # a tracked file the rollback to c1 changes
    f.write_text(f.read_text() + "# local edit\n")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "tracked changes" in rec["detail"] and "nothing stopped" in rec["detail"], rec
    assert box.head() == box.c2 and box.actions() == []


def test_a_now_deploy_refused_at_the_pre_stop_check_does_not_say_restarted(tmp_path):
    """Security I1 (review of d97aefe9): the --now note is added only once the pre-stop check passed, so a refused
    record never reads "bridges restarted ..." next to "nothing stopped"."""
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON)    # market hours; c2 changes goldbot/config.py
    f = box.root / "goldbot" / "db" / "migrations.py"
    f.write_text(f.read_text() + "# local edit\n")
    p = box.run(box.c2, "--now", "--live-fault", "exit fix")
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "tracked changes" in rec["detail"] and "nothing stopped" in rec["detail"], rec
    assert "restarted" not in rec["detail"], rec
    assert box.head() == box.c1 and box.actions() == []


UNTRACKED_REFUSAL = "an untracked file would be overwritten by the target (git status as mt5 in "


@pytest.mark.parametrize(("adds", "untracked"), [
    ("goldbot/ops/newmod.py", "goldbot/ops/newmod.py"),            # the same path
    ("goldbot/ops/pkg/x.py", "goldbot/ops/pkg"),                    # a file where the target has a directory
])
def test_a_bridge_deploy_over_an_untracked_file_refuses_before_stopping_anything(tmp_path, adds, untracked):
    """Security I2: the tracked-changes check ignores untracked files, and `git checkout` refuses to overwrite one only
    after stop_all. A dry run of the same two-way merge (read-tree -m -u -n) refuses first, as the service user."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {adds: "x = 1\n", "goldbot/config.py": CONFIG_NEW + "# bridge change\n"}, "adds a file")
    (box.root / untracked).parent.mkdir(parents=True, exist_ok=True)
    (box.root / untracked).write_text("operator scratch\n")
    p = box.run(c3)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and UNTRACKED_REFUSAL in rec["detail"], rec
    assert rec["detail"].endswith("; nothing stopped"), rec
    assert box.head() == box.c2 and box.actions() == []
    assert (box.root / untracked).read_text() == "operator scratch\n"


def test_a_bridge_deploy_whose_checkout_dry_run_fails_otherwise_refuses_without_blaming_an_untracked_file(tmp_path):
    """A held index.lock (a stale one, or another git process) fails checkout too: refused before stop_all, with the
    generic wording, since no untracked file is involved."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {"goldbot/config.py": CONFIG_NEW + "# bridge change\n"}, "bridge change")
    _git(box.root, "fetch", "-q", "origin")                         # the target is here; only the lock is in the way
    (box.root / ".git" / "index.lock").write_text("")
    p = box.run(c3)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "a dry run of the checkout of the target failed" in rec["detail"], rec
    assert UNTRACKED_REFUSAL not in rec["detail"] and rec["detail"].endswith("; nothing stopped"), rec
    assert box.head() == box.c2 and box.actions() == []


def test_an_untracked_file_the_target_does_not_touch_does_not_block_a_bridge_deploy(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    c3 = _ahead(box, {"goldbot/config.py": CONFIG_NEW + "# bridge change\n"}, "bridge change")
    (box.root / "notes.txt").write_text("operator scratch\n")
    p = box.run(c3)
    assert p.returncode == 0, (p.stdout + p.stderr, box.records(), box.actions())
    assert box.head() == c3 and box.records()[-1]["result"] == "deployed"


def test_a_manual_rollback_over_an_untracked_file_refuses_before_stopping_anything(tmp_path):
    """Security I2, the rollback half: the rollback target has a file the running commit deleted; an untracked copy
    in the working tree would make the rollback's checkout fail after every unit was stopped."""
    box = _mt5_box(tmp_path, answer_after=1, running="c2")
    _git(box.origin, "rm", "-q", "goldbot/db/migrations.py")
    c3 = _commit(box.origin, {"goldbot/config.py": CONFIG_NEW + "# bridge change\n"}, "drops migrations.py")
    _git(box.root, "fetch", "-q", "origin")
    _git(box.root, "checkout", "-q", "--detach", c3)
    (box.root / "goldbot" / "db").mkdir(exist_ok=True)               # git removed the emptied directory
    (box.root / "goldbot" / "db" / "migrations.py").write_text("operator copy\n")
    p = box.run("--rollback", box.c2)
    assert p.returncode == 1, (p.stdout + p.stderr, box.records(), box.actions())
    rec = box.records()[-1]
    assert rec["result"] == "refused" and UNTRACKED_REFUSAL in rec["detail"], rec
    assert box.head() == c3 and box.actions() == []


# ---------------------------------------------------------------- red-team 2026-12-07 F4/A3: staggered, off-session
# engine restarts on the brain, and a reason for every restart in a guarded window
WEDNESDAY_0830 = WEDNESDAY_NOON - 3 * 3600 - 1800   # London open: engine restarts held
WEDNESDAY_1300 = WEDNESDAY_NOON + 3600              # New York open: held
WEDNESDAY_1100 = WEDNESDAY_NOON - 3600              # between the opens: allowed
THREE_ENGINES = {"goldbot-supervisor.service": True, "goldbot-engine@icm-demo.service": True,
                 "goldbot-engine@icm-probe.service": True, "goldbot-engine@vantage-demo.service": True,
                 "goldbot-api.service": True, "goldbot-scheduler.service": True}


def _three_engine_box(tmp_path: Path, at: int = SATURDAY_NOON, running: str = "c1", **extra: object) -> Box:
    box = Box(tmp_path, running=running, aux=4 if running == "c1" else 5)
    (tmp_path / "clock").write_text(str(at))
    st = {"units": {n: {"enabled": e, "active": e} for n, e in THREE_ENGINES.items()}, **extra}
    (tmp_path / "units.json").write_text(json.dumps(st))
    box.engine_hold = True
    return box


def _starts(box: Box) -> list[tuple[str, str]]:
    return [(a, "c1" if h == box.c1 else "c2") for a, h in (ln.split() for ln in _lines(box, "engine_starts"))]


@pytest.mark.parametrize("at", [WEDNESDAY_0830, WEDNESDAY_1300])
def test_a_brain_deploy_in_the_london_or_new_york_open_is_refused_and_changes_nothing(tmp_path, at):
    box = _three_engine_box(tmp_path, at=at)
    p = box.run(box.c2)
    assert p.returncode == 75, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "07:00-10:00 and 12:30-15:30 UTC" in rec["detail"], rec
    assert "--live-fault" in rec["detail"] and "nothing changed" in rec["detail"]
    assert box.head() == box.c1 and box.actions() == []
    assert not (box.root / "state" / "deploy_window.json").exists()


def test_a_brain_deploy_in_a_guarded_window_goes_ahead_with_a_live_fault_reason_and_records_it(tmp_path):
    box = _three_engine_box(tmp_path, at=WEDNESDAY_0830)
    p = box.run(box.c2, "--live-fault", "exit fix \"x\"\\ \x1b[2J;rm")
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]                                     # the line parsed as JSON: the reason is filtered
    assert rec["result"] == "deployed" and box.head() == box.c2
    assert "live fault: exit fix x 2Jrm" in rec["detail"], rec


def test_the_hold_follows_the_clock_not_the_wall_time_in_every_other_test(tmp_path):
    """Without TEST_ENGINE_HOLD the harness clears ENGINE_HOLD: Box starts its fake clock at the wall-clock time, so a
    test run at 12:30-15:30 UTC on a weekday would otherwise be refused (found 2026-12-07 12:30 UTC)."""
    box = Box(tmp_path, running="c1", aux=4)
    (tmp_path / "clock").write_text(str(WEDNESDAY_0830))
    p = box.run(box.c2)
    assert p.returncode == 0 and box.records()[-1]["result"] == "deployed", p.stdout + p.stderr


@pytest.mark.parametrize("at", [WEDNESDAY_1100, SATURDAY_NOON, WEDNESDAY_NOON + 6 * 3600])
def test_a_brain_deploy_outside_the_guarded_windows_needs_no_reason(tmp_path, at):
    box = _three_engine_box(tmp_path, at=at)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c2 and box.records()[-1]["result"] == "deployed"


def test_a_brain_rollback_in_a_guarded_window_is_never_held(tmp_path):
    box = _three_engine_box(tmp_path, at=WEDNESDAY_0830, running="c2")
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.head() == box.c1


def test_now_needs_a_live_fault_reason(tmp_path):
    box = _mt5_box(tmp_path, answer_after=1, at=WEDNESDAY_NOON)
    p = box.run(box.c2, "--now")
    assert p.returncode == 2 and "--live-fault" in p.stdout, p.stdout + p.stderr
    assert box.head() == box.c1 and box.actions() == []
    assert box.run(box.c2, "--now", "--live-fault", "").returncode == 2        # an empty reason is no reason


def test_engines_restart_canary_first_then_the_inputs_then_the_other_engines_after_its_passes(tmp_path):
    box = _three_engine_box(tmp_path)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert _starts(box) == [("icm-probe", "c2"), ("icm-demo", "c2"), ("vantage-demo", "c2")]
    restarts = [c.split()[-1] for c in box.calls() if c.startswith("restart")]
    assert restarts[:2] == ["goldbot-supervisor.service", "goldbot-engine@icm-probe.service"], restarts
    # the inputs come back once the canary passed, before the other engines
    assert restarts.index("goldbot-api.service") < restarts.index("goldbot-engine@icm-demo.service")
    assert "the others back to back after its first passes" in p.stdout


def test_an_engine_without_a_first_pass_rolls_back_before_the_next_engine_runs_the_new_code(tmp_path):
    box = _three_engine_box(tmp_path, no_pass=["icm-probe"])
    t0 = _clock(box)
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "rolled_back" and box.head() == box.c1, rec
    assert "engine@icm-probe: no completed pass within 240 s" in rec["detail"], rec
    assert _clock(box) - t0 >= 240
    starts = _starts(box)
    assert [s for s in starts if s[1] == "c2"] == [("icm-probe", "c2")], starts     # only the canary ran the target
    assert {a for a, v in starts if v == "c1"} == {"icm-probe", "icm-demo", "vantage-demo"}


def test_the_rollback_restarts_engines_without_waiting_for_passes(tmp_path):
    box = _three_engine_box(tmp_path, running="c2", no_pass=["icm-demo", "icm-probe", "vantage-demo"])
    t0 = _clock(box)
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0, p.stdout + p.stderr       # recovery: never gated on a pass
    assert box.head() == box.c1 and _clock(box) - t0 < 240


def test_engine_session_guard_holds_an_approval_and_records_it_once(tmp_path):
    """The Telegram approval path (deploy timer, every minute): in a guarded window the approval is kept and applied
    after it; the refusal is recorded once per target, not every minute."""
    assert BASH is not None
    script = (f'source "{SCRIPT}"; set +e; ROLE=brain; MODE=approval; MANUAL=""; LIVE_FAULT=""; CUR={"a" * 40}\n'
              f'TARGET={"b" * 40}; VAR={tmp_path}; any_engine_enabled() {{ return 0; }}\n'
              'date() { if [ "$1" = +%s ]; then echo ' + str(WEDNESDAY_0830) + '; else command date "$@"; fi; }\n'
              'log() { echo "LOG $1 $4"; }; drop_approval() { echo DROPPED; }\n'
              '(engine_session_guard); echo "rc=$?"; (engine_session_guard); echo "rc=$?"\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    logs = [ln for ln in out if ln.startswith("LOG")]
    assert len(logs) == 1 and logs[0].startswith("LOG refused") and "approval is kept" in logs[0], out
    assert "DROPPED" not in out and out.count("rc=0") == 2, out


# ---------------------------------------------------------------- trading-safety TS1/TS4 (2026-12-07): only the canary
# is gated, without blocking; a Friday-evening hold; per-engine downtime in the record
FRIDAY_2030 = SATURDAY_NOON - 15 * 3600 - 1800      # 2026-11-20 20:30 UTC: the weekend close is near


def _down(rec: dict) -> dict[str, int]:
    """{account: seconds} from the record's "engine down per engine: a 12 s, b 30 s" part."""
    part = rec["detail"].split("engine down per engine: ", 1)[1].split(")", 1)[0]
    return {a: int(v) for a, v, _ in (x.split() for x in part.split(", "))}


def test_only_the_canary_is_restarted_without_blocking_and_gated_the_others_restart_back_to_back(tmp_path):
    box = _three_engine_box(tmp_path)
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    restarts = [c for c in box.calls() if c.startswith("restart") and "goldbot-engine@" in c]
    assert restarts[0] == "restart --no-block goldbot-engine@icm-probe.service", restarts
    assert restarts[1:] == ["restart goldbot-engine@icm-demo.service", "restart goldbot-engine@vantage-demo.service"]
    assert "icm-probe first" in p.stdout and "the others back to back after its first passes" in p.stdout


def test_a_slow_but_healthy_canary_bounds_every_engines_downtime_and_the_record_names_each(tmp_path):
    """N = 3 engines, the canary's first passes land 200 s after its restart (inside ENGINE_PASS_S = 240): the deploy
    goes ahead, the canary's downtime is its own start, and no engine is down longer than the canary's pass plus a
    poll; the stagger costs the others at most ENGINE_PASS_S, never N x ENGINE_PASS_S."""
    box = _three_engine_box(tmp_path, slow_pass={"icm-probe": 200})
    p = box.run(box.c2)
    assert p.returncode == 0, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "deployed", rec
    down = _down(rec)
    assert set(down) == {"icm-probe", "icm-demo", "vantage-demo"}, rec
    assert 200 <= down["icm-probe"] <= 204
    assert max(down.values()) <= 200 + 4 < 240 + 4
    assert f"engine down {max(down.values())} s" in rec["detail"]


def test_a_canary_heartbeat_with_only_its_first_pass_is_not_yet_a_pass(tmp_path):
    """TS4: the first pass runs on the warm start; the gate waits for a second, a pass on live data."""
    box = _three_engine_box(tmp_path, passes={"icm-probe": 1})
    p = box.run(box.c2)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "engine@icm-probe: no completed pass within 240 s" in box.records()[-1]["detail"]


def test_a_brain_deploy_on_friday_evening_is_held_unless_a_live_fault_and_a_rollback_never(tmp_path):
    box = _three_engine_box(tmp_path, at=FRIDAY_2030)
    p = box.run(box.c2)
    assert p.returncode == 75, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "Fri 20:00-22:00 UTC" in rec["detail"], rec
    assert box.head() == box.c1 and box.actions() == []
    p = box.run(box.c2, "--live-fault", "exit fix")
    assert p.returncode == 0 and box.head() == box.c2, p.stdout + p.stderr
    p = box.run("--rollback", box.c1)
    assert p.returncode == 0 and box.head() == box.c1, p.stdout + p.stderr


def test_the_friday_hold_ends_at_the_weekend_close(tmp_path):
    box = _three_engine_box(tmp_path, at=FRIDAY_2030 + 5400)          # 22:00 UTC Friday: market closed
    p = box.run(box.c2)
    assert p.returncode == 0 and box.head() == box.c2, p.stdout + p.stderr


# ---------------------------------------------------------------- 2026-12-09: an unreadable GitHub answer is not a fail
# (one empty check-runs body at 08:16 UTC refused, and dropped, an owner approval of a green commit)
def test_an_unreadable_ci_answer_defers_a_manual_deploy_and_changes_nothing(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    (box.t / "ci.json").write_text("")                                    # an empty body, as on 12-09
    p = box.run(box.c2)
    assert p.returncode == 75, p.stdout + p.stderr
    rec = box.records()[-1]
    assert rec["result"] == "refused" and "GitHub could not confirm CI" in rec["detail"], rec
    assert box.head() == box.c1 and box.actions() == []


def test_a_failed_ci_still_refuses_outright(tmp_path):
    box = Box(tmp_path, running="c1", aux=4)
    box.ci("failure")
    p = box.run(box.c2)
    assert p.returncode == 1 and "CI has not passed" in box.records()[-1]["detail"]


def test_a_merge_commit_with_an_unreadable_own_answer_passes_on_its_green_pr_head(tmp_path):
    box = Box(tmp_path, running="c2", aux=5)
    head, merge = _pr_merge(box, main_moved=False)
    (box.t / "ci.json").write_text("not json")
    (box.t / f"ci-{head}.json").write_text(json.dumps({"check_runs": [{"name": "backend", "conclusion": "success"},
                                                                      {"name": "frontend", "conclusion": "success"}]}))
    p = box.run(merge)
    assert p.returncode == 0, p.stdout + p.stderr
    assert box.records()[-1]["result"] == "deployed" and box.head() == merge


def _ci_runs(tmp_path: Path, answers: list[str]) -> tuple[str, int]:
    """ci_runs_passed with curl answering `answers` in turn ("FAIL" = curl exits 22); (result, curl calls)."""
    assert BASH is not None
    for i, a in enumerate(answers):
        (tmp_path / f"a{i}").write_text(a)
    script = (f'source "{SCRIPT}"; set +e; T={tmp_path}; echo 0 > "$T/n"\n'
              'sleep() { :; }\n'
              'curl() { local n; n=$(cat "$T/n"); echo $((n + 1)) > "$T/n"; [ -f "$T/a$n" ] || return 22\n'
              '  [ "$(cat "$T/a$n")" != FAIL ] || return 22; cat "$T/a$n"; }\n'
              f'echo "R=$(ci_runs_passed {"a" * 40})"; echo "N=$(cat "$T/n")"\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    res = {ln[:2]: ln[2:] for ln in out if ln[:2] in ("R=", "N=")}
    return res["R="], int(res["N="])


GREEN = json.dumps({"check_runs": [{"name": "backend", "conclusion": "success"},
                                   {"name": "frontend", "conclusion": "success"}]})
RED = json.dumps({"check_runs": [{"name": "backend", "conclusion": "failure"},
                                 {"name": "frontend", "conclusion": "success"}]})


@pytest.mark.parametrize(("answers", "want", "calls"), [
    ([GREEN], "yes", 1),
    ([RED], "no", 1),
    (["", "FAIL", GREEN], "yes", 3),                 # retried past an empty body and a network error
    (["", "{}", "FAIL"], "unknown", 3),              # three unreadable answers: never a pass, never a fail
    (['{"check_runs": []}'], "no", 1),               # readable, no runs yet: not passed
])
def test_ci_runs_passed_retries_unreadable_answers(tmp_path, answers, want, calls):
    assert _ci_runs(tmp_path, answers) == (want, calls)


def test_ci_unknown_keeps_an_approval_and_records_it_once(tmp_path):
    assert BASH is not None
    script = (f'source "{SCRIPT}"; set +e; ROLE=brain; MODE=approval; MANUAL=""; CUR={"a" * 40}\n'
              f'TARGET={"b" * 40}; VAR={tmp_path}\n'
              'log() { echo "LOG $1 $4"; }; drop_approval() { echo DROPPED; }\n'
              '(ci_unknown); echo "rc=$?"; (ci_unknown); echo "rc=$?"\n')
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()
    logs = [ln for ln in out if ln.startswith("LOG")]
    assert len(logs) == 1 and "approval is kept" in logs[0] and "GitHub could not confirm CI" in logs[0], out
    assert "DROPPED" not in out and out.count("rc=0") == 2, out


def _ci_script(tmp_path: Path, body: str, now: int = 1_000_000) -> list[str]:
    assert BASH is not None
    script = (f'source "{SCRIPT}"; set +e; ROLE=brain; MODE=approval; MANUAL=""; CUR={"a" * 40}\n'
              f'TARGET={"b" * 40}; VAR={tmp_path}; T={tmp_path}\n'
              f'date() {{ if [ "$1" = +%s ]; then echo {now}; else command date "$@"; fi; }}\n'
              'log() { echo "LOG $1 $4"; }; drop_approval() { echo DROPPED; }\n' + body)
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60).stdout.splitlines()


def test_a_ci_pass_is_remembered_so_a_held_approval_asks_github_once(tmp_path):
    """12-09: a held approval re-checked CI every minute for 41 min and hit GitHub's unauthenticated limit (403)."""
    out = _ci_script(tmp_path, 'ci_passed() { echo x >> "$T/asked"; echo yes; }\n'
                               'echo "A=$(ci_checked)"; echo "B=$(ci_checked)"; echo "N=$(wc -l < "$T/asked")"\n')
    assert "A=yes" in out and "B=yes" in out and "N=1" in [ln.replace(" ", "") for ln in out], out


def test_a_failed_or_unknown_ci_is_not_remembered(tmp_path):
    out = _ci_script(tmp_path, 'ci_passed() { echo x >> "$T/asked"; echo unknown; }\n'
                               'echo "A=$(ci_checked)"; echo "B=$(ci_checked)"; echo "N=$(wc -l < "$T/asked")"\n')
    assert "A=unknown" in out and "B=unknown" in out and "N=2" in [ln.replace(" ", "") for ln in out], out
    assert not (tmp_path / "ci_ok").exists()


def test_after_an_unreadable_answer_the_approval_timer_backs_off_then_asks_again(tmp_path):
    (tmp_path / "ci_unknown").write_text(f"{'b' * 40} 1000000\n")
    soon = _ci_script(tmp_path, 'ci_backoff; echo "rc=$?"\n', now=1_000_000 + 299)
    later = _ci_script(tmp_path, 'ci_backoff; echo "rc=$?"\n', now=1_000_000 + 300)
    other = _ci_script(tmp_path, f'TARGET={"c" * 40}; ci_backoff; echo "rc=$?"\n', now=1_000_000 + 10)
    manual = _ci_script(tmp_path, 'MODE=deploy; ci_backoff; echo "rc=$?"\n', now=1_000_000 + 10)
    assert "rc=0" in soon and "rc=1" in later and "rc=1" in other and "rc=1" in manual


def test_ci_unknown_stamps_the_ask_time_and_logs_once_per_target(tmp_path):
    out = _ci_script(tmp_path, '(ci_unknown); echo "rc=$?"; (ci_unknown); echo "rc=$?"\n', now=1_234_567)
    assert len([ln for ln in out if ln.startswith("LOG")]) == 1 and out.count("rc=0") == 2, out
    assert (tmp_path / "ci_unknown").read_text().split() == ["b" * 40, "1234567"]
