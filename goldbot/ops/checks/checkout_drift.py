"""Checkout drift (prevention of incident 2026-12-01, docs/incidents/2026-12-01-foreign-scratchpad-script-on-brain.md):
an edit to the deployed checkout between deploys, by hand or by a stray script, waits silently until a restart
loads it. Nothing else compares the tree with what goldbot-deploy put there.

  checkout_drift  absent unless this is a deployed checkout: goldbot-deploy's record `state/deploys.jsonl` exists in
                  the state dir of the checkout the running code comes from (/opt/goldbot on the brain, and on an MT5
                  box wherever health runs there); never on a dev tree or a test state dir
                  warn  a tracked file is modified, staged or deleted (`git status --porcelain --untracked-files=no`;
                        untracked files are not drift: logs, raw/, a stray output file)
                  warn  a stray data file in the checkout root: an untracked `*.parquet` or a file named `<stdout>`
                        (diagnostics 2026-12-02: both were found in the brain's checkout, written by a script given a
                        relative or literal output path). Ignored or not (.gitignore covers both, so `git status`
                        never shows them): the root is listed directly, and only when it holds such a name one
                        `git ls-files` with the same timeout drops any that are tracked. Subdirectories are not walked
                  warn  HEAD is not the sha goldbot-deploy last recorded as running (`running_sha`, the same rule as
                        the script's ran_here(): deployed / deployed_degraded / rolled_back_manual run `to`,
                        rolled_back / rollback_reverted restored `from`, refused changes nothing). Not judged after a
                        `failed` record (what runs is unknown; `deploy` FAILs on it) or inside goldbot-deploy's own
                        window (state/deploy_window.json, source goldbot-deploy: HEAD is already the target before
                        the record is written, so health_after would read worse on every deploy). A manual alert
                        window does not hide drift.
                  warn  can't check (no git, not a repository, a timeout): never silent
                  ok    HEAD = the last deployed sha, no tracked change

Never FAIL: drift is not an outage, and a FAIL would page as one. In NOTIFY_ON_WARN: a tracked change in production
code is told the first time it is seen. Read-only: git runs with --no-optional-locks (no index refresh, no
.git/index write) and safe.directory set to the checkout, with a timeout; the record and window are read with a size
cap. Recovery: RUNBOOK "Checkout drift". No order path.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.config import ROOT
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "checkout_drift"
GIT = "git"
GIT_TIMEOUT_S = 10.0
MAX_RECORD_BYTES = 4 << 20
SHOW_PATHS = 5
STRAY_NAMES = ("<stdout>",)
STRAY_SUFFIXES = (".parquet",)
_SHA = re.compile(r"^[0-9a-f]{40}$")
RUNS_TO = ("deployed", "deployed_degraded", "rolled_back_manual")
RUNS_FROM = ("rolled_back", "rollback_reverted")


class CantCheck(Exception):
    """git could not answer."""


def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run([GIT, "--no-optional-locks", "-c", f"safe.directory={repo}", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CantCheck(type(exc).__name__) from exc
    if r.returncode != 0:
        raise CantCheck((r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0][:120])
    return r.stdout


def stray_files(repo: Path) -> list[str]:
    """The checkout root's untracked data files (module docstring), sorted. Raises CantCheck."""
    try:
        names = sorted(p.name for p in repo.iterdir()
                       if (p.name in STRAY_NAMES or p.name.endswith(STRAY_SUFFIXES)) and p.is_file())
    except OSError as exc:
        raise CantCheck(type(exc).__name__) from exc
    if not names:
        return []
    tracked = set(_git(repo, "ls-files", "-z", "--", *(f":(literal){n}" for n in names)).split("\0"))
    return [n for n in names if n not in tracked]


def running_sha(state_dir: Path) -> tuple[str | None, str]:
    """(the sha goldbot-deploy last recorded as running, or None, and why): module docstring."""
    f = state_dir / "deploys.jsonl"
    try:
        with f.open(encoding="utf-8") as fh:
            text = fh.read(MAX_RECORD_BYTES)
    except OSError:
        return None, "no readable deploy record"
    sha: str | None = None
    why = "no readable deploy record"
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        result = str(r.get("result"))
        if result in RUNS_TO or result in RUNS_FROM:
            cand = str(r.get("to" if result in RUNS_TO else "from") or "")
            sha, why = (cand, f"{result} at {r.get('ts')}") if _SHA.match(cand) else (None, f"{result} names no sha")
        elif result == "failed":
            sha, why = None, f"last deploy failed at {r.get('ts')}: what runs is unknown (see `deploy`)"
    return sha, why


def _deploy_in_progress(state_dir: Path, now: pd.Timestamp) -> bool:
    """goldbot-deploy's own window (not a manual alert window) is open at `now`."""
    from goldbot.ops import deploy_window as D
    w = D._read(state_dir / "deploy_window.json")
    t = int(pd.Timestamp(now).timestamp())
    return w is not None and w.source == "goldbot-deploy" and w.start <= t <= w.until


def judge(repo: Path, state_dir: Path, now: pd.Timestamp) -> Check:
    """The rules of the module docstring for the checkout `repo` and its state dir."""
    try:
        head = _git(repo, "rev-parse", "HEAD").strip()
        changed = [ln[3:] for ln in _git(repo, "status", "--porcelain", "--untracked-files=no").splitlines() if ln]
        stray = stray_files(repo)
    except CantCheck as exc:
        return Check(name=NAME, status="warn", reason=f"can't check the checkout {repo}: {exc}")
    warns: list[str] = []
    parts: list[str] = []
    if changed:
        more = f" and {len(changed) - SHOW_PATHS} more" if len(changed) > SHOW_PATHS else ""
        warns.append(f"{len(changed)} tracked change(s) in the deployed checkout: "
                     f"{', '.join(changed[:SHOW_PATHS])}{more}")
    if stray:
        more = f" and {len(stray) - SHOW_PATHS} more" if len(stray) > SHOW_PATHS else ""
        warns.append(f"{len(stray)} stray data file(s) in the checkout root: {', '.join(stray[:SHOW_PATHS])}{more}")
    expected, why = running_sha(state_dir)
    if expected is None:
        parts.append(f"HEAD {head[:8]} not compared ({why})")
    elif head == expected:
        parts.append(f"HEAD {head[:8]} = last deployed ({why})")
    elif _deploy_in_progress(state_dir, now):
        parts.append(f"HEAD {head[:8]}, last recorded {expected[:8]}: deploy in progress, not judged")
    else:
        warns.append(f"HEAD {head[:8]} is not the last deployed {expected[:8]} ({why}): the checkout was moved "
                     "outside goldbot-deploy")
    if warns:
        return Check(name=NAME, status="warn",
                     reason=("; ".join(warns + parts) + "; see RUNBOOK 'Checkout drift'")[:500])
    return Check(name=NAME, status="ok", reason=("no tracked change; " + "; ".join(parts))[:500])


def deployed_checkout(ctx: HealthContext) -> bool:
    """goldbot-deploy's record is in the state dir of the checkout this code runs from."""
    state = Path(ctx.state_dir)
    try:
        return (state / "deploys.jsonl").is_file() and state.resolve().parent == Path(ROOT).resolve()
    except OSError:
        return False


@register_check("global", block=BLOCK_TAIL, pos=52, when=deployed_checkout)
def check_checkout_drift(ctx: HealthContext) -> Check | None:
    """Tracked changes or a HEAD that is not the last deployed sha (module docstring)."""
    if not deployed_checkout(ctx):
        return None
    return judge(Path(ROOT), Path(ctx.state_dir), pd.Timestamp(ctx.now))


# ------------------------------------------------------------------------------------------------ MT5 boxes
# checkout_drift:mt5:<name>  one line per MT5 box, judged on the brain from the box's own report
#   (goldbot/ops/linux/goldbot-drift-report.sh). Route (SRE, 2026-12-01): health had never used ssh from the brain to
#   the boxes, and the tunnel key cannot run a command (`restrict,port-forwarding,...,command="/bin/false"`). A second
#   key on the brain is forced, in mt5's authorized_keys, to the read-only report command (`restrict,command=...`,
#   goldbot-mt5-authorize-drift): no pty, no forwarding, the client's command ignored, run as mt5 (the box checkout's
#   owner; root is never involved). The brain reaches each box only by an alias `goldbot-drift-<name>` in
#   DRIFT_SSH_CONFIG (key, host, user and known_hosts live there, never in the repo). No file of BRIDGE_FILES_RE
#   changes, so a deploy of this restarts no bridge.
#   The box sends one fixed-format line (no path or record text); anything else is "can't check" and echoes nothing.
#   warn  tracked changes on the box; HEAD not the box's last deployed sha (not judged while HEAD is younger than
#         IN_PROGRESS_S: a box deploy writes its record after its bridge checks); can't check (ssh failed: its exit
#         code only, never its stderr, which names the host; a malformed report)
#   ok    HEAD = the box's last deployed sha and no tracked change, or a mismatch not compared (failed record)
#   absent while DRIFT_SSH_CONFIG does not exist (not installed: RUNBOOK "Checkout drift" install steps)
# One ssh per box per REFRESH_S in a long-lived process (the Telegram loop polls every minute); never FAIL.
DRIFT_SSH_CONFIG = Path("/var/lib/goldbot/.ssh/drift.conf")
DRIFT_ALIAS = re.compile(r"^goldbot-drift-([a-z0-9][a-z0-9-]{0,31})$")
REFRESH_S = 600.0
IN_PROGRESS_S = 900
SSH_TIMEOUT_S = 20.0
EXIT_WAIT_S = 5.0          # after EOF, how long ssh may take to exit (teardown) before it is killed (live 2026-12-01)
MAX_REPORT_BYTES = 512
_WHY = ("deployed", "restored", "failed", "no_record", "no_sha", "git_error")
_MT5_CACHE: dict[str, tuple[float, Check]] = {}
# the report bytes of the same ssh (None: it failed), for the checks that read other keys of the one report
# (goldbot/ops/checks/mt5_terminal.py, incident 2026-12-06): one ssh per box per REFRESH_S across all of them
_RAW_CACHE: dict[str, tuple[float, bytes | None]] = {}


def box_report(alias: str) -> bytes | None:
    """The box's report bytes from this REFRESH_S window (fetched now when there is none); None when ssh failed.
    The drift check below fills the cache first (it runs earlier in the report), so this rarely opens an ssh."""
    now = _monotonic()
    hit = _RAW_CACHE.get(alias)
    if hit is not None and now - hit[0] < REFRESH_S:
        return hit[1]
    try:
        raw: bytes | None = fetch_report(alias, DRIFT_SSH_CONFIG, spawn=_spawn)
    except Exception:                 # noqa: BLE001 - the drift line says why; this one says nothing
        raw = None
    _RAW_CACHE[alias] = (now, raw)
    return raw


def _monotonic() -> float:
    import time
    return time.monotonic()


def _spawn(argv: list[str], **kw: Any) -> Any:
    return subprocess.Popen(argv, **kw)


def drift_aliases(config: Path) -> list[str]:
    """The `goldbot-drift-<name>` aliases on the config's Host lines (no wildcard), in file order."""
    try:
        text = config.read_text(encoding="utf-8")[:65536]
    except OSError:
        return []
    out: list[str] = []
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0].lower() == "host":
            out += [w for w in words[1:] if DRIFT_ALIAS.match(w) and w not in out]
    return out


SSH_OPTIONS = ("BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=8", "ClearAllForwardings=yes",
               "ForwardAgent=no", "PermitLocalCommand=no", "ControlPath=none", "UpdateHostKeys=no",   # security I1
               # security L1 on 34da6667: no backgrounded ssh can hold the stdout pipe past the timer, and the boxes
               # are reached directly (no ProxyCommand from drift.conf)
               "ForkAfterAuthentication=no", "ProxyCommand=none")


def fetch_report(alias: str, config: Path, spawn: Callable[..., Any] | None = None) -> bytes:
    """The box's report over ssh by alias, as bytes (security M1: never decoded here; stderr discarded, so a non-ASCII
    sshd banner cannot reach the check). At most MAX_REPORT_BYTES + 1 bytes are read (security L1: a hostile box
    cannot stream into this process). Then:
    * over the cap: killed at once, no grace;
    * EOF inside the cap: ssh is still tearing the session down, so it is waited for up to EXIT_WAIT_S and judged by
      the code it exits with; killed only if it has not exited by then (live 2026-12-01: killing at EOF read
      "exit -9" on 1-2 random boxes per run while a direct ssh exited 0 in 0.3 s);
    * a timer kills it after SSH_TIMEOUT_S in any state (a box that never sends EOF): "timed out", never "exit -9".
    Raises CantCheck."""
    import threading
    argv = ["ssh", "-F", str(config)]
    for opt in SSH_OPTIONS:
        argv += ["-o", opt]
    argv += ["-T", "--", alias]
    try:
        proc = (spawn or _spawn)(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, ValueError) as exc:
        raise CantCheck(f"ssh {alias}: {type(exc).__name__}") from exc
    fired = threading.Event()

    def on_timeout() -> None:
        fired.set()
        proc.kill()

    timer = threading.Timer(SSH_TIMEOUT_S, on_timeout)
    timer.daemon = True
    timer.start()
    data, hung = b"", False
    try:
        data = proc.stdout.read(MAX_REPORT_BYTES + 1)
        if len(data) > MAX_REPORT_BYTES:
            proc.kill()                                  # streaming past the cap: no grace
        elif not fired.is_set():
            try:
                proc.wait(timeout=EXIT_WAIT_S)           # EOF: let ssh finish its teardown and take its exit code
            except subprocess.TimeoutExpired:
                hung = True
                proc.kill()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        proc.stdout.close()
    if len(data) > MAX_REPORT_BYTES:
        raise CantCheck(f"ssh {alias}: report over {MAX_REPORT_BYTES} bytes (nothing of it shown)")
    if fired.is_set():
        raise CantCheck(f"ssh {alias}: timed out after {SSH_TIMEOUT_S:g} s")
    if hung:
        raise CantCheck(f"ssh {alias}: did not exit {EXIT_WAIT_S:g} s after its report")
    if proc.returncode != 0:
        raise CantCheck(f"ssh {alias} exit {proc.returncode}")
    return bytes(data)


def judge_report(name: str, raw: bytes | str) -> Check:
    """One box's line from its report (block comment above). Bytes are decoded as ASCII here: anything else is a
    malformed report (security M1)."""
    cname = f"{NAME}:mt5:{name}"
    bad = Check(name=cname, status="warn", reason="can't check: the box's report is malformed (nothing of it shown); "
                                                  "see RUNBOOK 'Checkout drift'")
    try:
        line = (raw.decode("ascii") if isinstance(raw, bytes) else raw).strip()
    except UnicodeDecodeError:
        return bad
    if len(line) > MAX_REPORT_BYTES or not line.isascii():
        return bad
    try:
        r = json.loads(line)
    except ValueError:
        return bad
    if not isinstance(r, dict) or r.get("v") != 1:
        return bad
    head, expected, why, changed, age = (r.get(k) for k in ("head", "expected", "why", "changed", "head_age_s"))
    if not (isinstance(head, str) and (head == "" or _SHA.match(head)) and isinstance(expected, str)
            and (expected == "" or _SHA.match(expected)) and why in _WHY
            and type(changed) is int and type(age) is int):
        return bad
    if why == "git_error" or changed < 0:
        return Check(name=cname, status="warn", reason="can't check: git on the box could not read its checkout; "
                                                       "see RUNBOOK 'Checkout drift'")
    warns: list[str] = []
    parts: list[str] = []
    if changed:
        warns.append(f"{changed} tracked change(s) in the box's checkout (paths stay on the box)")
    if not expected:
        parts.append(f"HEAD {head[:8]} not compared ({why})")
    elif head == expected:
        parts.append(f"HEAD {head[:8]} = last deployed ({why})")
    elif 0 <= age < IN_PROGRESS_S:
        parts.append(f"HEAD {head[:8]}, last recorded {expected[:8]}: HEAD changed {age} s ago, deploy in progress, "
                     "not judged")
    else:
        warns.append(f"HEAD {head[:8]} is not the last deployed {expected[:8]}: the box's checkout was moved outside "
                     "goldbot-deploy")
    if warns:
        return Check(name=cname, status="warn", reason="; ".join(warns + parts) + "; see RUNBOOK 'Checkout drift'")
    return Check(name=cname, status="ok", reason="no tracked change; " + "; ".join(parts))


def drift_installed(ctx: HealthContext) -> bool:
    return DRIFT_SSH_CONFIG.is_file()


@register_check("global", block=BLOCK_TAIL, pos=53, when=drift_installed)
def check_checkout_drift_mt5(ctx: HealthContext) -> list[Check] | None:
    """Each MT5 box's checkout drift, from its forced-command report (block comment above)."""
    if not drift_installed(ctx):
        return None
    from goldbot.ops.checks.reclaim import reclaimed_boxes
    out: list[Check] = []
    now = _monotonic()
    gone = reclaimed_boxes(ctx)          # P9-RECLAIM-EXPECTED: a reclaimed box has no report to fetch
    for alias in drift_aliases(DRIFT_SSH_CONFIG):
        m = DRIFT_ALIAS.match(alias)
        assert m is not None
        if m.group(1) in gone:
            continue
        hit = _MT5_CACHE.get(alias)
        if hit is not None and now - hit[0] < REFRESH_S:
            out.append(hit[1])
            continue
        _RAW_CACHE[alias] = (now, None)
        try:
            raw = fetch_report(alias, DRIFT_SSH_CONFIG, spawn=_spawn)
            _RAW_CACHE[alias] = (now, raw)
            c = judge_report(m.group(1), raw)
        except CantCheck as exc:
            c = Check(name=f"{NAME}:mt5:{m.group(1)}", status="warn",
                      reason=f"can't check: {exc}; see RUNBOOK 'Checkout drift'")
        except Exception as exc:      # noqa: BLE001 - one box gives one WARN, never a guarded FAIL over all (M1)
            c = Check(name=f"{NAME}:mt5:{m.group(1)}", status="warn",
                      reason=f"can't check: {type(exc).__name__} reading the box's report; see RUNBOOK "
                             "'Checkout drift'")
        _MT5_CACHE[alias] = (now, c)
        out.append(c)
    return out or None
