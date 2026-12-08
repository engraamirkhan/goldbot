"""The G3 read of 2027-01-15: kill or continue (docs/research/prereg-2026-11-26-g3-read.md, the signed text decides).

Both modes read a COPY of aux.db taken through the SQLite backup API from a `mode=ro` connection (the source file is
never opened for writing; the copy lives in a private temp directory, deleted after):

* `--counts` (the 2026-12-13 dry run, the 2027-01-10 eligibility snapshot, pre-flights): per-arm row counts against
  the card's floors, route A (>= 30 paired days, >= 100 arm candidates) and route B (the signed sr-v2 floors
  n_oos >= 200, n_kept >= 100, n_days >= 10, n_control >= 50), the demo rows decided before 2026-10-01 per broker
  (must be 0), and `--project` linear projections to later cutoffs. G3-0: "counts and eligibility only; no outcome
  field is computed or printed". Every value it prints is an integer, a flag, or a string of an allowlisted format
  (ids, dates, hashes, count reasons): no float, no R, no p, no edge (`assert_counts_only`). It also records the
  FREEZE fingerprint (git head, sha256 of this script, of research/self_retrain.py, of the arm spec files and the
  named-controls source, and of the `--db` file) that the verdict must match.
* `--verdict` (2027-01-15 12:00 UTC, once): refused before that instant and when `<state-dir>/g3_verdict.json` exists
  (created exclusively before anything is read). Exactly one of CONTINUE-A, CONTINUE-B, MAINTENANCE ("if both routes
  pass, the verdict is CONTINUE-B"). G3-D: "evidence that cannot be produced (missed runs, a broken chain, a snapshot
  outage, a script failure) gives MAINTENANCE, never postponed": any failure after the clock gate prints a
  MAINTENANCE verdict with the error. Exit 0 on CONTINUE-A / CONTINUE-B, 3 on MAINTENANCE, 4 when an sr-v3 model is
  active and its qualification is unrecorded or met (the script cannot re-derive sr-v3: adjudicate), 2 on a refusal.

The freeze (handoff 2026-11-30): right after the 2027-01-10 run, copy aux.db with the backup API (and the store the
job read) to a frozen read-only path, run `--counts --db <frozen aux.db> --data-root <frozen read-only store>` at
the read's cutoff (refused from an unknown git head or a dirty checkout) and commit its JSON (the eligibility
snapshot) by 2027-01-10 23:59 UTC in a commit whose parent is the snapshot's git head. Run `--preflight`, then on
01-15 `--verdict`, with `uv run` from `git worktree add <path> <commit that added the snapshot>`, `--db <the same
frozen file> --data-root <the same store>`. `--preflight` runs the verdict's checks at any time and reads no outcome
(exit 0 or 2). Before `g3_verdict.json` is created (no outcome read) the verdict refuses, exit 2, when the state dir
is missing, the snapshot is unreadable or not the card's at the cutoff, a fingerprint hash differs, the frozen copy
is not a rollback-journal file of this schema, or goldbot/, config/, this script, uv.lock or pyproject.toml at HEAD
differ from the snapshot's git head (`code_drift`); it then writes {"in_progress": <utc>} first and refuses while
that marker is there (an empty or invalid file reads MAINTENANCE). Route A refuses a
snapshot whose bytes are not its last version committed by the deadline (`snapshot_git_problem`), or whose arm ids,
route-A file hash or module hash differ from the closed set's.

Route A (G3-A, ruling D20): per eligible arm of the set closed on 2026-12-06 (`--route-a`, default
config/research/g3_route_a.yaml), each candidate's r2 net R clipped at +-10 R and kept in; arm and twin averaged per
session day; d_t = arm_t - twin_t on days both exist; statistic mean(d_t); a stationary bootstrap (mean block 5,
B = 10,000) of the ordered paired-day series, one numpy default_rng(20270115) stream, arms in arm_id order;
p = (1 + #{boot mean <= 0}) / (1 + B); Holm across the eligible arms at alpha 0.025 one-sided; and the arm's own mean
net R per candidate > 0. An arm retired after the close (flag, or a spec retired_day after 2026-12-06) stays in the
Holm family at p = 1, a fail. `insufficient` is decided from the 01-10 counts snapshot before any row is read, and
books 0 K. An arm whose card merged after the close, or retired on or before it, is not eligible (0 K).

Route B (G3-B): after the 2027-01-10 run (data cutoff 2027-01-08 21:00 UTC), at least one sr-v2 `self_retrain_models`
row of that run is `active`, every broker's latest run at that cutoff (recorded or configured broker) is `ok` with its
K rows written, and "the evaluator re-derives the passing run by re-running the frozen module at the same cutoff; the
decision must reproduce": the weekly job's own inputs rebuilt on the frozen copy at the run's slot, `load_rows` +
`read_arms` with the ACTIVE set as it stood before the run (`pre_run_active`, not today's) and that week's passers, and
one `decide(serve=True)` (a stored ACTIVE row already proves serving was on). A stored ACTIVE row counts only when the
re-derived decision is ACTIVE too. sr-v3 (`--sr-v3`, the closed record of its three dates) counts only when quant
signed by 2026-12-06, the spec merged by 2026-12-18 and its first run by 2026-12-20.

Integrity (G3-C): only demo rows are read (exploration_obs / exploration_replay carry no synthetic, dense, augmented
or phase-offset row). Any row decided before 2026-10-01 (the sealed holdout 2025-10-01..2026-09-30, the confirm window
and test_old all lie before it) or a label still open into the holdout is refused (`holdout_guard`). Quarantined,
void and capped-day rows are excluded as in sr-v2; no day is dropped by hand.

  python scripts/research/g3_read.py --counts --state-dir /opt/goldbot/state [--db FROZEN] [--cutoff 2026-12-04T21:00Z]
      [--route-a FILE] [--project 2026-12-25T21:00Z 2027-01-01T21:00Z 2027-01-08T21:00Z] [--json OUT]
  python scripts/research/g3_read.py --verdict --state-dir /opt/goldbot/state --db FROZEN --snapshot COUNTS.json
      [--route-a FILE] [--sr-v3 FILE]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
import yaml
from pydantic import model_validator

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data import holdout_guard as G
from goldbot.db.connection import Database
from goldbot.research import self_retrain as sr
from goldbot.research.arms import REPO_ROOT
from goldbot.research.exploration_data import GOLD, REPLAY_V2, read_obs

CARD = "docs/research/prereg-2026-11-26-g3-read.md"
READ_AT = pd.Timestamp("2027-01-15 12:00", tz="UTC")           # G3-0: the read, once
READ_CUTOFF = pd.Timestamp("2027-01-08 21:00", tz="UTC")       # G3-0: only labels resolved by then count
SET_CLOSED = dt.date(2026, 12, 6)                              # G3-A: the eligible set is closed on 2026-12-06
CLOSE_END = pd.Timestamp("2026-12-07 00:00", tz="UTC")         # "merged on or before 2026-12-06"
SNAPSHOT_DEADLINE = "2027-01-10T23:59:59+00:00"                  # the 01-10 snapshot committed by then (git --before)
DEMO_FROM = G.HOLDOUT_END                                      # no judged row before the holdout's end
VERDICTS = ("CONTINUE-A", "CONTINUE-B", "MAINTENANCE")
VERDICT_FILE = "g3_verdict.json"                               # <state-dir>: created exclusively, the read is once
ROUTE_A_DEFAULT = REPO_ROOT / "config" / "research" / "g3_route_a.yaml"
# route A (G3-A), fixed at signing
CLIP_R = 10.0
MIN_PAIRED_DAYS = 30
MIN_ARM_CANDIDATES = 100
ALPHA_A = 0.025
MEAN_BLOCK = 5.0
BOOT_A = 10_000
SEED_A = 20270115
# route B (G3-B): the signed sr-v2 card and its SPEC_VERSION code decide
SPEC_B = "sr-v2"
FLOORS_B: dict[str, int] = {"n_oos": sr.MIN_OOS, "n_kept": sr.MIN_KEPT, "n_days": sr.MIN_OOS_DAYS,
                            "n_control": sr.MIN_CONTROL}
FLOORS_A: dict[str, int] = {"n_arm_candidates": MIN_ARM_CANDIDATES, "n_paired_days": MIN_PAIRED_DAYS}
# a run's status changes are written in its own `apply` transaction, just before its run row (run_ns)
RUN_WRITE_WINDOW = pd.Timedelta(minutes=15)
# sr-v3 (G3-B): counts only when quant-signed by 12-06, spec frozen and merged by 12-18, first run by 12-20
SR_V3_BY = {"quant_signed": dt.date(2026, 12, 6), "spec_merged": dt.date(2026, 12, 18),
            "first_run": dt.date(2026, 12, 20)}
RATE_DAYS = 10                  # projections: the last 10 days' rate before the counts cutoff
# what counts mode may never print (G3-0): any outcome of a row, its statistic, or its model score
OUTCOME_KEYS = frozenset({"r", "d", "p", "sim_r", "label_sim_r", "label_mid_r", "label_r1", "mean_all", "mean_kept",
                          "mean_control", "mean_arm", "mean_d", "edge_vs_nomodel", "edge_vs_control", "edge_gross",
                          "edge_r1", "p_nomodel", "p_control", "p_holm", "p_raw", "auc", "boot_no_kept",
                          "dup_bar_share", "forward", "confirm"})
# the string formats counts mode may print (fullmatch), never one holding a decimal number
COUNT_STRINGS = tuple(re.compile(p) for p in (
    r"[A-Za-z0-9_\-./:+]*",                                    # ids, dates, timestamps, paths, hashes, error:Name
    r"n_\w+ \d+ < \d+",                                        # a floor not met
    r"not in the 01-10 counts snapshot", r"none given", r"live aux\.db, not frozen",
    r"closed \d{4}-\d{2}-\d{2}, \d+ arm\(s\)",
    r"not eligible: [A-Za-z0-9 _\-:+,()]+",
))
DECIMAL = re.compile(r"\d\.\d")
FROZEN_KEYS = ("script_sha256", "module_sha256", "spec_arms_sha256", "exploration_arms_sha256",
               "named_controls_source_sha256", "db_sha256")
POWER_NOTE = ("A1/A22 (amendment): a route-A pass at 100 candidates has about 6 % power for a true +0.05 R excess; "
              "route B's forward check on 30 rows is a harm check (a true +0.05 R edge fails it 39-41 % of the time, "
              "a true -0.10 R edge passes it 29-32 %), not a confirmation")


# ---------------------------------------------------------------------------------------------- the closed records
class TwinnedArm(FrozenRecord):
    """One route-A arm of the set closed on 2026-12-06 (G3-A): its card, merge, and side- and hour-matched replay twin.
    Rows are read on `broker` only (evidence is never pooled across brokers, ADR 0043) and from `merged_utc` on
    (candidates decided before the card merged are not forward rows of the card). A card merged after the close loads
    and is not eligible (`not_eligible`), never a crash."""
    arm_id: str
    broker: str
    card: str
    merge_sha: str
    merged_utc: UtcTimestamp
    twin_id: str
    retired_after_close: bool = False    # "an arm retired after that stays in the Holm family and reads as fail"


class RouteASet(FrozenRecord):
    """The closed eligible set (`--route-a` YAML: closed_on, arms). Empty is a valid set (route A then cannot pass)."""
    closed_on: dt.date
    arms: tuple[TwinnedArm, ...] = ()

    @model_validator(mode="after")
    def _unique_arms(self) -> RouteASet:
        ids = [a.arm_id for a in self.arms]
        if len(ids) != len(set(ids)):
            raise ValueError(f"route-A set names an arm twice: {sorted({i for i in ids if ids.count(i) > 1})}")
        return self


class SrV3Record(FrozenRecord):
    """The closed record of sr-v3's three G3-B dates (None: not met)."""
    quant_signed: dt.date | None = None
    spec_merged: dt.date | None = None
    first_run: dt.date | None = None


def load_route_a(path: Path | None) -> RouteASet | None:
    if path is None:
        return None
    return RouteASet.model_validate(yaml.safe_load(Path(path).read_text()) or {})


def sr_v3_status(record: SrV3Record | None) -> dict[str, Any]:
    """{counted, why}: sr-v3 counts for route B only when all three G3-B dates were met."""
    if record is None:
        return {"counted": False, "why": "no sr-v3 record given"}
    late = [f"{k} {getattr(record, k) or 'not met'} (by {by})" for k, by in SR_V3_BY.items()
            if getattr(record, k) is None or getattr(record, k) > by]
    return {"counted": not late, "why": "; ".join(late) if late else "all three G3-B dates met"}


def arm_eligibility(arm: TwinnedArm, rules: Mapping[str, Mapping[str, Any]]) -> tuple[str | None, bool]:
    """(why not eligible or None, retired after the close). Retired: the record's flag or a spec retired_day after
    2026-12-06; a retired_day on or before it means the arm was never eligible."""
    if arm.merged_utc >= CLOSE_END:
        return f"not eligible: card merged {arm.merged_utc.isoformat()} after the {SET_CLOSED} close", False
    rd = (rules.get(arm.arm_id) or {}).get("retired_day")
    day = pd.Timestamp(str(rd)).date() if rd is not None else None
    if day is not None and day <= SET_CLOSED:
        return f"not eligible: retired {day} on or before the {SET_CLOSED} close", False
    return None, arm.retired_after_close or day is not None


# ---------------------------------------------------------------------------------------------- integrity
def copy_ro(src: Path, dst_dir: Path) -> Path:
    """aux.db copied through the backup API from a read-only connection (consistent, never a write to `src`)."""
    dst = dst_dir / "aux.db"
    with sqlite3.connect(f"file:{quote(str(src))}?mode=ro", uri=True, timeout=30) as s, sqlite3.connect(dst) as d:
        s.backup(d)
        # the copy keeps the source's WAL flag; a WAL file in a read-only (frozen) directory cannot be opened
        d.execute("PRAGMA journal_mode=DELETE")
    return dst


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else "missing"


def fingerprint(db_file: Path | None) -> dict[str, str]:
    """What the 01-10 snapshot freezes and the verdict must match (FROZEN_KEYS; the git head is reported only)."""
    from goldbot.ops import jobs
    try:
        head = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        head = "unknown"
    return {"git_head": head, "script_sha256": _sha(Path(__file__)), "module_sha256": _sha(Path(sr.__file__)),
            "spec_arms_sha256": _sha(REPO_ROOT / "config" / "spec_arms.yaml"),
            "exploration_arms_sha256": _sha(REPO_ROOT / "config" / "exploration_arms.yaml"),
            "named_controls_source_sha256": _sha(Path(jobs.__file__)),
            "db_sha256": _sha(db_file) if db_file is not None else "live aux.db, not frozen"}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, timeout=60)


def snapshot_git_problem(path: Path) -> str | None:
    """None when the snapshot file is byte-for-byte its last version committed by 2027-01-10 23:59:59 UTC (committer
    date) and has no uncommitted change; else why not (untracked, committed late, edited after the deadline)."""
    p = Path(path).resolve()
    try:
        if _git(p.parent, "status", "--porcelain", "--", p.name).stdout.strip() and \
                _git(p.parent, "ls-files", "--error-unmatch", "--", p.name).returncode == 0:
            return "the counts snapshot has an uncommitted change"
        c = _git(p.parent, "log", "-1", f"--before={SNAPSHOT_DEADLINE}", "--format=%H", "--", p.name)
        commit = c.stdout.decode().strip()
        if c.returncode != 0 or not commit:
            return f"the counts snapshot was not committed to git by {SNAPSHOT_DEADLINE}"
        shown = _git(p.parent, "show", f"{commit}:./{p.name}")
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git unavailable: {type(exc).__name__}"
    if shown.returncode != 0 or shown.stdout != p.read_bytes():
        return f"the counts snapshot differs from its commit {commit[:12]} of the deadline"
    return None


CODE_PATHS = ("goldbot/", "config/", "scripts/research/g3_read.py", "uv.lock", "pyproject.toml")


def code_dirty() -> str | None:
    """None when CODE_PATHS have no uncommitted or untracked change in the checkout goldbot is imported from."""
    try:
        dirty = _git(REPO_ROOT, "status", "--porcelain", "--", *CODE_PATHS)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git unavailable: {type(exc).__name__}"
    if dirty.returncode != 0 or dirty.stdout.strip():
        return "uncommitted change in goldbot/, config/, the script, uv.lock or pyproject.toml"
    return None


def code_drift(base: str) -> str | None:
    """None when CODE_PATHS (goldbot/, config/, this script, uv.lock, pyproject.toml) at HEAD, committed and in the
    working tree, equal the snapshot's git head `base`: the verdict runs the code the snapshot ran (quant R2).
    `base` comes from the snapshot JSON: only a full 40-hex sha reaches git (security 2026-11-30: an option-shaped
    value such as `--output=<path>` would write a file and compare HEAD with itself)."""
    if not re.fullmatch(r"[0-9a-f]{40}", base or ""):
        return f"snapshot head {base[:12]!r} is not a full commit sha: cannot compare"
    try:
        diff = _git(REPO_ROOT, "diff", "--quiet", base, "HEAD", "--", *CODE_PATHS)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git unavailable: {type(exc).__name__}"
    if diff.returncode == 1:
        return f"{', '.join(CODE_PATHS)} at HEAD differs from the snapshot head {base[:12]}"
    if diff.returncode != 0:
        return f"cannot compare with the snapshot head {base[:12]}"
    return code_dirty()


def module_root_problem() -> str | None:
    """The goldbot package must be imported from this script's own checkout (PYTHONPATH=<worktree>), else the
    drift check reads one tree and the code runs from another."""
    here = Path(__file__).resolve().parents[2]
    return None if Path(REPO_ROOT).resolve() == here else f"goldbot imported from {REPO_ROOT}, script in {here}"


def sealed_rows(db: Database, broker: str) -> int:
    """The broker's demo rows decided before 2026-10-01 (a count: no row is read)."""
    with db.connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM exploration_obs WHERE broker = ? AND decision_ns < ?",
                                (broker, int(DEMO_FROM.value))).fetchone()[0])


def refuse_sealed(db: Database, broker: str) -> None:
    """G3-C: the read never reads the holdout, the confirm window or test_old. A demo row decided before 2026-10-01
    (all of them lie before it) is refused outright, never filtered (HoldoutSealed)."""
    n = sealed_rows(db, broker)
    if n:
        raise G.HoldoutSealed(f"g3 read: {n} {broker} row(s) decided before {DEMO_FROM.date()} (holdout, confirm "
                              "window or test_old): refused")


def assert_counts_only(tree: Any, path: str = "") -> None:
    """Counts mode prints integers, flags, None and allowlisted strings only: a float, an outcome key or a string of
    another format (or holding a decimal number) anywhere raises."""
    if isinstance(tree, Mapping):
        for k, v in tree.items():
            if str(k) in OUTCOME_KEYS:
                raise ValueError(f"g3 counts: outcome key {path}/{k} refused")
            assert_counts_only(str(k), f"{path}/<key>")
            assert_counts_only(v, f"{path}/{k}")
    elif isinstance(tree, (list, tuple)):
        for i, v in enumerate(tree):
            assert_counts_only(v, f"{path}[{i}]")
    elif isinstance(tree, (float, np.floating)):
        raise ValueError(f"g3 counts: a float at {path} refused (no outcome in counts mode)")
    elif isinstance(tree, str):
        if DECIMAL.search(tree) or not any(p.fullmatch(tree) for p in COUNT_STRINGS):
            raise ValueError(f"g3 counts: string {tree!r} at {path} is not an allowlisted format")
    elif tree is not None and not isinstance(tree, (bool, int, np.integer)):
        raise ValueError(f"g3 counts: a {type(tree).__name__} at {path} refused")


# ---------------------------------------------------------------------------------------------- the job's inputs
def job_inputs(ctx: Any, db: Database, slot: pd.Timestamp) -> dict[str, Any]:
    """The weekly job's own inputs for `compute_broker` (goldbot/ops/jobs.py `self_retrain`, same calls in the same
    order, on the copy): evidence hold-outs, named controls, arm rules, capped book days, the nominal-snapshot audit
    (its failure admits no nominal snapshot, as in the job), and the brokers (recorded ones and configured ones)."""
    from goldbot.ops import jobs
    from goldbot.research.snapshot_audit import audit
    with db.connection() as conn:
        seen = {str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs WHERE broker IS NOT NULL")}
        accounts = {str(a) for (a,) in conn.execute("SELECT DISTINCT account_id FROM exploration_obs")}
    _, held = jobs.evidence_exclusions(ctx, db, slot)
    controls, rules = jobs.named_controls(), sr.arm_rules()
    capped = sr.capped_days(ctx.store, accounts, start=sr.CAP_FROM, end=slot)
    try:
        audited = audit(db, ctx.store, since=sr.NOMINAL_FROM, symbol_of=jobs.gold_symbols(ctx.accounts))
        nominal_ok, rank3, audit_state = set(audited["clean"]), set(audited.get("rank3_beyond_24h", set())), "ok"
    except Exception as exc:  # noqa: BLE001 - as the job: written-pit rows only, reported
        nominal_ok, rank3, audit_state = set(), set(), f"error:{type(exc).__name__}"
    holdout = ctx.settings.research.holdout_window()
    if holdout != (G.HOLDOUT_START, G.HOLDOUT_END):
        raise G.HoldoutSealed(f"g3 read: settings holdout {holdout} is not the sealed "
                              f"{G.HOLDOUT_START.date()}..{G.HOLDOUT_END.date()}: refused")
    # quant C2 (prereg-amendment-2026-12-07-rbr15-control-erratum.md): the job's own count-only pairs, per broker
    count_only = sr.count_only_arms(ctx.accounts)
    return {"brokers": sorted(seen | {str(a.broker) for a in ctx.accounts}), "held": held, "controls": controls,
            "rules": rules, "capped": capped, "nominal_ok": nominal_ok, "rank3": rank3, "holdout": holdout,
            "audit": audit_state, "count_only": count_only}


def _read_kwargs(inp: Mapping[str, Any]) -> dict[str, Any]:
    return {"holdout": inp["holdout"], "held_out": inp["held"], "nominal_ok": inp["nominal_ok"],
            "capped": inp["capped"], "rank3_beyond_24h": inp["rank3"]}


# ---------------------------------------------------------------------------------------------- route A
def route_a_rows(db: Database, arm: TwinnedArm, *, cutoff: pd.Timestamp, held: Collection[str],
                 capped: Collection[tuple[str, str]], with_r: bool = True) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(arm rows, twin rows): the broker's gold candidates with an r2 label resolved and a full horizon by `cutoff`,
    not quarantined, void or held out (`read_obs` posterior), not on a capped book day, decided from the card's merge.
    Columns: arm_id, session_day, decision_utc, and (`with_r`) r = the r2 net R clipped at +-CLIP_R. Counts mode
    passes with_r=False: only whether a label exists is used."""
    refuse_sealed(db, arm.broker)
    obs = read_obs(db, broker=arm.broker, as_of=cutoff, evidence="posterior", held_out=held, instrument=GOLD,
                   replay_version=REPLAY_V2)
    obs = obs[obs["label_sim_r"].notna() & obs["arm_id"].astype(str).isin({arm.arm_id, arm.twin_id})]
    obs = obs.reset_index(drop=True)
    G.refuse_labels(obs, what="g3 route A")
    if len(obs):
        day = pd.to_datetime(obs["decision_utc"], utc=True).dt.strftime("%Y-%m-%d")
        cap = {(str(a), str(d)) for a, d in capped}
        hit = np.array([(str(a), d) in cap for a, d in zip(obs["account_id"], day, strict=True)], dtype=bool)
        dec = pd.to_datetime(obs["decision_utc"], utc=True)
        keep = ~hit & ~np.asarray(sr.horizon_end(obs) > cutoff, dtype=bool) & (dec >= arm.merged_utc).to_numpy()
        obs = obs[keep].reset_index(drop=True)
    out = pd.DataFrame({"arm_id": obs["arm_id"].astype(str), "session_day": obs["session_day"].astype(str),
                        "decision_utc": obs["decision_utc"]})
    if with_r:
        out["r"] = np.clip(obs["label_sim_r"].to_numpy(dtype=float), -CLIP_R, CLIP_R)
    return (out[out["arm_id"] == arm.arm_id].reset_index(drop=True),
            out[out["arm_id"] == arm.twin_id].reset_index(drop=True))


def route_a_counts(arm_rows: pd.DataFrame, twin_rows: pd.DataFrame) -> dict[str, int]:
    """Label-blind: candidates and the days on which both arm and twin have one."""
    both = set(arm_rows["session_day"]) & set(twin_rows["session_day"])
    return {"n_arm_candidates": int(len(arm_rows)), "n_twin_candidates": int(len(twin_rows)),
            "n_paired_days": len(both)}


def insufficient_a(counts: Mapping[str, Any] | None) -> str | None:
    """Why an arm is `insufficient` (G3-A pass item 1), from the 01-10 snapshot's counts; None when it is not."""
    if counts is None:
        return "not in the 01-10 counts snapshot"
    for k, floor in FLOORS_A.items():
        if int(counts.get(k) or 0) < floor:
            return f"{k} {int(counts.get(k) or 0)} < {floor}"
    return None


def paired_days(arm_rows: pd.DataFrame, twin_rows: pd.DataFrame) -> np.ndarray:
    """d_t = arm day mean - twin day mean on the days both exist, in session-day order."""
    a = arm_rows.groupby("session_day")["r"].mean()
    t = twin_rows.groupby("session_day")["r"].mean()
    both = sorted(set(a.index) & set(t.index))
    return (a.loc[both].to_numpy(dtype=float) - t.loc[both].to_numpy(dtype=float)) if both else np.zeros(0)


def stationary_means(d: np.ndarray, rng: np.random.Generator, *, boot: int = BOOT_A,
                     mean_block: float = MEAN_BLOCK) -> np.ndarray:
    """`boot` means of stationary-bootstrap resamples of the ordered series `d` (pairs kept together): each draw walks
    forward one day at a time and with probability 1 / mean_block restarts at a uniform day, wrapping at the end
    (research/autodisc/stats.py `stationary_bootstrap_indices`, drawing from the shared stream `rng`)."""
    n = len(d)
    restart = rng.random((boot, n)) < 1.0 / mean_block
    restart[:, 0] = True
    jump = rng.integers(0, n, (boot, n))
    pos = np.arange(n)
    last = np.maximum.accumulate(np.where(restart, pos, 0), axis=1)
    idx = (np.take_along_axis(jump, last, axis=1) + (pos - last)) % n
    return np.asarray(d[idx].mean(axis=1), dtype=float)


def route_a(units: Mapping[str, tuple[pd.DataFrame, pd.DataFrame]], *, snapshot: Mapping[str, Any],
            retired: Collection[str] = frozenset(), ineligible: Mapping[str, str] | None = None,
            boot: int = BOOT_A) -> dict[str, Any]:
    """G3-A over the closed set: `units` arm_id -> (arm rows, twin rows); `snapshot` arm_id -> its 01-10 counts.
    In order: a not-eligible arm is out (0 K); a retired-after-close arm stays in the Holm family at p = 1, a fail,
    whatever its counts; an insufficient arm is decided from the snapshot and reads no outcome (0 K); the others in
    arm_id order on one default_rng(SEED_A) stream. Holm across the family."""
    rng = np.random.default_rng(SEED_A)
    arms: dict[str, dict[str, Any]] = {}
    family: dict[str, float] = {}
    for arm_id in sorted(units):
        if arm_id in (ineligible or {}):
            arms[arm_id] = {"status": "not_eligible", "reason": (ineligible or {})[arm_id], "k": 0}
            continue
        if arm_id in retired:
            arms[arm_id] = {"status": "fail", "reason": "retired after the 2026-12-06 close", "k": 1}
            family[arm_id] = 1.0
            continue
        why = insufficient_a(snapshot.get(arm_id))
        if why is not None:
            arms[arm_id] = {"status": "insufficient", "reason": why, "k": 0}
            continue
        a, t = units[arm_id]
        d = paired_days(a, t)
        means = stationary_means(d, rng, boot=boot) if len(d) else np.zeros(0)
        p = float((1 + int((means <= 0).sum())) / (1 + boot)) if len(d) else 1.0
        arms[arm_id] = {"n_arm_candidates": int(len(a)), "n_paired_days": int(len(d)), "mean_d": float(d.mean())
                        if len(d) else None, "mean_arm": float(a["r"].mean()) if len(a) else None, "p_raw": p, "k": 1}
        family[arm_id] = p
    adj = sr.holm(family)
    for arm_id, p_adj in adj.items():
        v = arms[arm_id]
        v["p_holm"] = p_adj
        if v.get("status") == "fail":
            continue
        fails = []
        if p_adj > ALPHA_A:
            fails.append(f"Holm p {p_adj:.4f} > {ALPHA_A}")
        if v["mean_arm"] is None or v["mean_arm"] <= 0:
            fails.append(f"arm mean net R {v['mean_arm']} <= 0")
        v["status"], v["reason"] = ("pass", "") if not fails else ("fail", "; ".join(fails))
    return {"arms": arms, "k": len(family), "passed": sorted(a for a, v in arms.items() if v["status"] == "pass")}


# ---------------------------------------------------------------------------------------------- route B
def _count_spec() -> sr.Spec:
    """sr-v2 with only its counts computed (quant Q2's `count_metrics`): the same rows, folds and floors."""
    return sr.SR_V2.model_copy(update={"oos_judged_only": True})


def route_b_counts(db: Database, inp: Mapping[str, Any], *, cutoff: pd.Timestamp,
                   project: Sequence[pd.Timestamp] = (), ends: Mapping[str, pd.Timestamp] | None = None
                   ) -> dict[str, Any]:
    """Per broker: the funnel counts, and per strategy arm its sr-v2 OOS counts against the signed floors, with
    linear projections to `project` cutoffs from the last RATE_DAYS days' rows (capped at the arm's end_utc).
    No outcome is computed: the walk-forward fits (they decide n_kept) but no mean, edge or p is taken."""
    out: dict[str, Any] = {}
    for broker in inp["brokers"]:
        refuse_sealed(db, broker)
        rows, counts = sr.load_rows(db, broker=broker, cutoff=cutoff, spec=_count_spec(), **_read_kwargs(inp))
        arms = sr.read_arms(rows, named_controls=inp["controls"], rules=inp["rules"], cutoff=cutoff,
                            spec=_count_spec(), count_only=inp["count_only"].get(broker, frozenset())) \
            if len(rows) else {}
        strat = rows[~rows["is_control"].astype(bool)].copy() if len(rows) else rows
        if len(strat):
            strat["arm_id"] = strat["arm_id"].astype(str).map(lambda a: sr.HISTORY_OF.get(a, a))
        since = cutoff - pd.Timedelta(days=RATE_DAYS)
        per_arm: dict[str, Any] = {}
        for arm, v in sorted(arms.items()):
            m = {k: int(v["metrics"].get(k) or 0) for k in (*FLOORS_B, "n_rows")}
            why = sr.eligible(m)
            row: dict[str, Any] = {**m, "prenamed": arm in sr.PRENAMED, "meets_floors": why is None,
                                   "short_of": why}
            if project:
                mine = strat[(strat["arm_id"] == arm) & (pd.to_datetime(strat["decision_utc"], utc=True) > since)]
                ctrl = sr.control_rows(rows, arm, named=inp["controls"], since=since, rules=inp["rules"])
                rate = {"rows": len(mine), "days": int(mine["session_day"].nunique()) if len(mine) else 0,
                        "control": len(ctrl)}
                row["rate_last_10d"] = rate
                row["projected"] = {f"{t:%Y-%m-%d}": project_counts(m, rate, cutoff=cutoff, target=t,
                                                                    end=(ends or {}).get(arm)) for t in project}
            per_arm[arm] = row
        out[broker] = {"funnel": {k: int(v) for k, v in counts.items() if k != "by_tf"}, "arms": per_arm}
    return out


def project_counts(now: Mapping[str, int], rate: Mapping[str, int], *, cutoff: pd.Timestamp, target: pd.Timestamp,
                   end: pd.Timestamp | None) -> dict[str, Any]:
    """Linear: each count plus its last-RATE_DAYS rate times the calendar days to `target` (no rows after the arm's
    `end`). n_kept keeps today's kept share (2/3 by construction, `DROP_SHARE`, when nothing is out of sample yet).
    Integers (floored) and the floors' verdict; an estimate, never a read."""
    stop = min(target, end) if end is not None else target
    span = max((stop - cutoff) / pd.Timedelta(days=1), 0.0)
    f = span / RATE_DAYS
    n_oos = now["n_oos"] + int(rate["rows"] * f)
    share = now["n_kept"] / now["n_oos"] if now["n_oos"] else 1.0 - sr.DROP_SHARE
    got = {"n_oos": n_oos, "n_kept": int(n_oos * share), "n_days": now["n_days"] + int(rate["days"] * f),
           "n_control": now["n_control"] + int(rate["control"] * f)}
    return {**got, "meets_floors": sr.eligible(got) is None}


def arm_ends(paths: Sequence[Path] | None = None) -> dict[str, pd.Timestamp]:
    """Each spec row's params.end_utc (the arm records no candidate after it)."""
    if paths is None:
        paths = [REPO_ROOT / "config" / "spec_arms.yaml", REPO_ROOT / "config" / "exploration_arms.yaml"]
    out: dict[str, pd.Timestamp] = {}
    for p in paths:
        if not Path(p).exists():
            continue
        for r in (yaml.safe_load(Path(p).read_text()) or {}).get("arms", []):
            end = ((r.get("params") or {}).get("end_utc") if isinstance(r, dict) else None)
            if end and "id" in r:
                t = pd.Timestamp(str(end))
                out[str(r["id"])] = t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")
    return out


def pre_run_active(db: Database, broker: str, *, run_id: str, run_ns: int) -> dict[str, dict[str, Any]]:
    """The broker's ACTIVE models as they stood when the run started (what `active_models` returned to the job):
    models of earlier runs that are still active (whatever their activation: `active_models` has no such filter),
    or whose status the run itself changed
    (superseded or demoted inside its own write, RUN_WRITE_WINDOW before its run row). The latest activation per arm."""
    lo = int(run_ns - RUN_WRITE_WINDOW.value)
    with db.connection() as conn:
        got = conn.execute(
            "SELECT arm_id, model_version, activation_ns, model FROM self_retrain_models WHERE broker = ? AND "
            "run_id != ? AND (status = 'active' OR (status IN ('superseded', 'demoted') AND "
            "status_ns BETWEEN ? AND ?)) ORDER BY activation_ns",
            (broker, run_id, lo, int(run_ns))).fetchall()
    return {str(a): {"model_version": v, "activation_ns": int(t), "model": sr._model(m)} for a, v, t, m in got}


def latest_runs(db: Database, cutoff: pd.Timestamp) -> dict[str, tuple[Any, ...]]:
    """The latest sr-v2 run row per broker at `cutoff` (run_id is spec-broker-cutoff, written INSERT OR REPLACE, so a
    retry replaces the row; ordered by run_ns as `previous_passes` reads it, should two ever exist)."""
    with db.connection() as conn:
        runs = conn.execute("SELECT run_id, broker, status, slot_ns, run_ns, detail FROM self_retrain_runs WHERE "
                            "spec_version = ? AND cutoff_ns = ? ORDER BY run_ns", (SPEC_B, int(cutoff.value))).fetchall()
    return {str(r[1]): tuple(r) for r in runs}


def route_b(db: Database, ctx: Any, *, cutoff: pd.Timestamp = READ_CUTOFF) -> dict[str, Any]:
    """G3-B: the latest sr-v2 run of `cutoff` per broker; a pass needs every recorded or configured broker's run `ok`
    with K rows written, at least one ACTIVE row of those runs now, and the re-derived decision (the frozen module
    re-run on the job's inputs at the run's slot, with the pre-run ACTIVE set) ACTIVE for it."""
    if sr.SPEC_VERSION != SPEC_B:
        raise RuntimeError(f"self_retrain SPEC_VERSION {sr.SPEC_VERSION} is not the signed {SPEC_B}: refused")
    runs = latest_runs(db, cutoff)
    with db.connection() as conn:
        seen = {str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs WHERE broker IS NOT NULL "
                                                 "AND decision_ns <= ?", (int(cutoff.value),))}
        other = int(conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE status = 'active' AND spec_version "
                                 "!= ?", (SPEC_B,)).fetchone()[0])
    expected = seen | {str(a.broker) for a in ctx.accounts}
    res: dict[str, Any] = {"cutoff": cutoff.isoformat(), "runs": {}, "missing": sorted(expected - set(runs)),
                           "active": [], "reproduced": [], "active_other_spec": other, "skipped": [], "passed": False}
    if not runs:
        return res | {"reason": f"no {SPEC_B} run with cutoff {cutoff.isoformat()} (missed run: MAINTENANCE)"}
    fails = []
    for broker, (run_id, _b, status, _slot, _run_ns, detail) in sorted(runs.items()):
        k_ok = bool((json.loads(detail or "{}") or {}).get("k_ok", False))
        res["runs"][broker] = {"run_id": run_id, "status": status, "k_ok": k_ok}
        if status == "ok" and (skip := sr.skip_of({"detail": detail})) is not None:
            # stored `ok` (prereg section 3 note 2026-12-02: no pair read), never counted silently as a clean read
            res["runs"][broker]["skip"] = skip
            res["skipped"].append(broker)
        if status != "ok":
            fails.append(f"{broker} run {status} (a failed broker read: fail closed)")
        elif not k_ok:
            fails.append(f"{broker} K rows not written")
    fails += [f"{b}: no run at the cutoff" for b in res["missing"]]
    ids = [str(r[0]) for r in runs.values()]
    with db.connection() as conn:
        active = conn.execute(f"SELECT broker, arm_id, model_version FROM self_retrain_models WHERE spec_version = ? "
                              f"AND status = 'active' AND run_id IN ({', '.join('?' * len(ids))}) ORDER BY broker, "
                              "arm_id", (SPEC_B, *ids)).fetchall()
    res["active"] = [{"broker": str(b), "arm": str(a), "model_version": str(v)} for b, a, v in active]
    if fails:
        return res | {"reason": "; ".join(fails)}
    if not active:
        return res | {"reason": "no ACTIVE model after the run"}
    slots = {int(r[3]) for r in runs.values()}
    if len(slots) != 1:
        return res | {"reason": f"the brokers' runs have {len(slots)} slots: not one run"}
    slot = pd.Timestamp(slots.pop(), unit="ns", tz="UTC")
    inp = job_inputs(ctx, db, slot)
    reads = []
    for broker in sorted(runs):
        refuse_sealed(db, broker)
        run_id, _b, _s, _slot, run_ns, _d = runs[broker]
        pre = pre_run_active(db, broker, run_id=str(run_id), run_ns=int(run_ns))
        rows, counts = sr.load_rows(db, broker=broker, cutoff=cutoff, **_read_kwargs(inp))
        arms = sr.read_arms(rows, named_controls=inp["controls"], rules=inp["rules"], cutoff=cutoff, active=pre,
                            passes=sr.previous_passes(db, broker, cutoff),
                            count_only=inp["count_only"].get(broker, frozenset()))
        reads.append({"broker": broker, "counts": counts, "arms": arms, "active": pre})
    decisions = sr.decide(reads, serve=True)
    res["reproduced"] = [a for a in res["active"] if (decisions.get((a["broker"], a["arm"])) or {}).get("status")
                         == "active"]
    res["nominal_audit"] = inp["audit"]
    res["passed"] = bool(res["reproduced"])
    skipped = "; ".join(f"{b} skipped ({res['runs'][b]['skip']})" for b in res["skipped"])
    return res | {"reason": "; ".join(x for x in ("" if res["passed"] else "stored ACTIVE decision(s) did not "
                                                  "reproduce", skipped) if x)}


# ---------------------------------------------------------------------------------------------- the read
def verdict(a_passed: bool, b_passed: bool) -> str:
    """G3-0: exactly one; both routes passing reads CONTINUE-B."""
    return "CONTINUE-B" if b_passed else ("CONTINUE-A" if a_passed else "MAINTENANCE")


def exit_code(out: Mapping[str, Any]) -> int:
    """4: adjudicate sr-v3 (only when it could change the verdict); 3 iff MAINTENANCE; else 0."""
    if out.get("adjudicate") and out["verdict"] != "CONTINUE-B":
        return 4
    return 3 if out["verdict"] == "MAINTENANCE" else 0


def _ctx(state_dir: Path, data_root: str | None) -> Any:
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.ops.accounts import enabled_accounts
    settings = load_settings()
    return SimpleNamespace(settings=settings, store=Store(data_root or settings.data_root), state_dir=state_dir,
                           accounts=enabled_accounts(logins=False))


def counts(db: Database, ctx: Any, *, cutoff: pd.Timestamp, route_a_set: RouteASet | None,
           project: Sequence[pd.Timestamp] = (), fp: Mapping[str, str] | None = None,
           route_a_sha256: str = "none") -> dict[str, Any]:
    """Counts mode (G3-0 dry run and the 01-10 snapshot): integers, flags and allowlisted strings only."""
    if cutoff > READ_CUTOFF:
        raise ValueError(f"counts cutoff {cutoff} is after the read's data cutoff {READ_CUTOFF}")
    inp = job_inputs(ctx, db, cutoff)
    sealed = {b: sealed_rows(db, b) for b in inp["brokers"]}
    out: dict[str, Any] = {"card": CARD, "cutoff": cutoff.isoformat(), "fingerprint": dict(fp or fingerprint(None)),
                           "rows_before_2026_10_01": sealed, "floors_route_a": FLOORS_A, "floors_route_b": FLOORS_B,
                           "nominal_audit": inp["audit"], "route_a": {}, "route_a_sha256": route_a_sha256,
                           "route_a_ids": sorted(a.arm_id for a in route_a_set.arms) if route_a_set else []}
    out["route_b"] = route_b_counts(db, inp, cutoff=cutoff, project=project, ends=arm_ends())
    for arm in (route_a_set.arms if route_a_set else ()):
        why, retired = arm_eligibility(arm, inp["rules"])
        if why is not None:
            out["route_a"][arm.arm_id] = {"not_eligible": why}
            continue
        a, t = route_a_rows(db, arm, cutoff=cutoff, held=inp["held"], capped=inp["capped"], with_r=False)
        c = route_a_counts(a, t)
        out["route_a"][arm.arm_id] = {**c, "twin_id": arm.twin_id, "broker": arm.broker,
                                      "retired_after_close": retired, "insufficient": insufficient_a(c)}
    out["route_a_set"] = "none given" if route_a_set is None else f"closed {route_a_set.closed_on}, " \
                                                                  f"{len(route_a_set.arms)} arm(s)"
    assert_counts_only(out)
    return out


def _check_snapshot_a(route_a_set: RouteASet, snapshot: Mapping[str, Any], *, fp: Mapping[str, str],
                      route_a_sha256: str, problem: str | None) -> None:
    """The 01-10 snapshot belongs to this closed set: tracked in git by 2027-01-10 23:59 UTC, same arm ids, same
    route-A file and module hashes, at the read's cutoff."""
    if route_a_set.closed_on != SET_CLOSED:
        raise ValueError(f"eligible set closed {route_a_set.closed_on}, the card closes it {SET_CLOSED}")
    if snapshot.get("cutoff") != READ_CUTOFF.isoformat() or snapshot.get("card") != CARD:
        raise ValueError("the counts snapshot is not the card's 01-10 snapshot at the read's cutoff")
    if problem is not None:
        raise ValueError(problem)
    if list(snapshot.get("route_a_ids") or []) != sorted(a.arm_id for a in route_a_set.arms):
        raise ValueError("the snapshot's route-A arms are not the closed set's")
    if snapshot.get("route_a_sha256") != route_a_sha256:
        raise ValueError("the route-A file changed since the snapshot")
    if (snapshot.get("fingerprint") or {}).get("module_sha256") != fp.get("module_sha256"):
        raise ValueError("research/self_retrain.py changed since the snapshot")


def read(db: Database, ctx: Any, *, route_a_set: RouteASet, snapshot: Mapping[str, Any], now: pd.Timestamp,
         fp: Mapping[str, str], route_a_sha256: str, snapshot_problem: str | None,
         sr_v3: SrV3Record | None = None) -> dict[str, Any]:
    """Verdict mode. Refused before READ_AT (no outcome is computed early). A frozen fingerprint that differs from
    the snapshot's reads MAINTENANCE before either route; any other failure to produce a route's evidence reads as
    that route not passing and is reported (G3-D)."""
    if now < READ_AT:
        raise PermissionError(f"g3 verdict: the read is {READ_AT.isoformat()}, now {now.isoformat()}: refused "
                              "(counts mode only before it)")
    out: dict[str, Any] = {"card": CARD, "read_at": now.isoformat(), "cutoff": READ_CUTOFF.isoformat(),
                           "fingerprint": dict(fp), "power": POWER_NOTE, "errors": {}}
    frozen = snapshot.get("fingerprint") or {}
    out["git_head_matches_snapshot"] = frozen.get("git_head") == fp.get("git_head")
    differ = [k for k in FROZEN_KEYS if frozen.get(k) != fp.get(k)]
    if fp.get("db_sha256") == "live aux.db, not frozen":
        differ.append("db_sha256 (no frozen copy given)")
    if differ:
        out["errors"]["freeze"] = f"differs from the 01-10 snapshot: {', '.join(differ)}"
        out["verdict"] = "MAINTENANCE"
        return out
    a_ok = b_ok = False
    try:
        _check_snapshot_a(route_a_set, snapshot, fp=fp, route_a_sha256=route_a_sha256, problem=snapshot_problem)
        inp = job_inputs(ctx, db, READ_CUTOFF)
        snap = snapshot.get("route_a") or {}
        units: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
        retired: set[str] = set()
        ineligible: dict[str, str] = {}
        for arm in route_a_set.arms:
            why, ret = arm_eligibility(arm, inp["rules"])
            units[arm.arm_id] = (pd.DataFrame(), pd.DataFrame())
            if why is not None:
                ineligible[arm.arm_id] = why
            elif ret:
                retired.add(arm.arm_id)
            elif insufficient_a(snap.get(arm.arm_id)) is None:   # decided from the snapshot: no row read otherwise
                units[arm.arm_id] = route_a_rows(db, arm, cutoff=READ_CUTOFF, held=inp["held"], capped=inp["capped"])
        out["route_a"] = route_a(units, snapshot=snap, retired=retired, ineligible=ineligible)
        a_ok = bool(out["route_a"]["passed"])
    except Exception as exc:  # noqa: BLE001 - evidence that cannot be produced: the route does not pass
        out["errors"]["route_a"] = f"{type(exc).__name__}: {exc}"
    try:
        out["route_b"] = route_b(db, ctx)
        b_ok = bool(out["route_b"]["passed"])
    except Exception as exc:  # noqa: BLE001 - as above
        out["errors"]["route_b"] = f"{type(exc).__name__}: {exc}"
    out["sr_v3"] = sr_v3_status(sr_v3)
    other = int((out.get("route_b") or {}).get("active_other_spec") or 0)
    if other and (sr_v3 is None or out["sr_v3"]["counted"]):
        out["adjudicate"] = (f"{other} active model(s) of another spec; sr-v3 "
                             f"{'record missing' if sr_v3 is None else 'qualifies'} and this script cannot re-derive "
                             "it: the evaluator and quant adjudicate")
    out["verdict"] = verdict(a_ok, b_ok)
    return out


def _ts(s: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def preflight(a: argparse.Namespace) -> tuple[str | None, dict[str, Any]]:
    """(refusal or None, the checked snapshot and fingerprint): everything that can be checked before the read burns
    its one chance, with no outcome read: the state dir, the snapshot (readable, the card's, at the read's cutoff),
    the frozen fingerprint, the code at HEAD against the snapshot's git head, and where goldbot is imported from."""
    if not Path(a.state_dir).is_dir():
        return f"state dir {a.state_dir} does not exist", {}
    try:
        snapshot = json.loads(Path(a.snapshot).read_text())
    except (OSError, ValueError) as exc:
        return f"snapshot unreadable: {type(exc).__name__}", {}
    if not isinstance(snapshot, dict) or snapshot.get("card") != CARD or \
            snapshot.get("cutoff") != READ_CUTOFF.isoformat():
        return "the snapshot is not the card's 01-10 snapshot at the read's cutoff", {}
    fp = fingerprint(Path(a.db))
    frozen = snapshot.get("fingerprint") or {}
    differ = [k for k in FROZEN_KEYS if frozen.get(k) != fp.get(k)]
    if differ:
        return f"fingerprint differs from the snapshot's: {', '.join(differ)}", {}
    why = code_drift(str(frozen.get("git_head") or "")) or module_root_problem()
    if why is not None:
        return f"{why} (run --verdict from `git worktree add <path> <commit that added the snapshot>`)", {}
    try:                     # header bytes 18-19: 1/1 rollback journal, 2/2 WAL (whose -wal file the hash misses)
        with Path(a.db).open("rb") as f:
            head = f.read(100)
    except OSError as exc:
        return f"frozen aux.db unreadable: {type(exc).__name__}", {}
    if head[18:20] != b"\x01\x01":
        return "frozen aux.db is not in rollback-journal mode (a WAL freeze: copy it with copy_ro)", {}
    work = Path(tempfile.mkdtemp(prefix="g3_preflight_"))
    try:                     # the frozen copy opens (a WAL-mode freeze in a read-only dir does not) at this schema
        from goldbot.db.migrations import check_version
        with sqlite3.connect(copy_ro(Path(a.db), work)) as conn:
            check_version(conn, "aux")
    except Exception as exc:  # noqa: BLE001 - a refusal, before anything is burnt
        return f"frozen aux.db unusable: {type(exc).__name__}: {exc}", {}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return None, {"snapshot": snapshot, "fp": fp}


def _verdict(a: argparse.Namespace, ctx_factory: Callable[[Path, str | None], Any], now: pd.Timestamp,
             checked: Mapping[str, Any]) -> dict[str, Any]:
    route_path = Path(a.route_a)
    snap_path = Path(a.snapshot)
    snap_text = snap_path.read_bytes()
    work = Path(tempfile.mkdtemp(prefix="g3_read_"))
    try:
        db = Database(copy_ro(Path(a.db), work), "aux", migrate=False)
        ctx = ctx_factory(Path(a.state_dir), a.data_root)
        ras = load_route_a(route_path)
        assert ras is not None
        sr3 = SrV3Record.model_validate(yaml.safe_load(Path(a.sr_v3).read_text()) or {}) if a.sr_v3 else None
        out = read(db, ctx, route_a_set=ras, snapshot=checked["snapshot"], now=now, fp=checked["fp"],
                   route_a_sha256=_sha(route_path), snapshot_problem=snapshot_git_problem(snap_path), sr_v3=sr3)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out | {"snapshot_sha256": hashlib.sha256(snap_text).hexdigest(), "route_a_sha256": _sha(route_path)}


def main(argv: Sequence[str] | None = None, *, ctx_factory: Callable[[Path, str | None], Any] = _ctx,
         clock: Callable[[], pd.Timestamp] = lambda: pd.Timestamp.now(tz="UTC")) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--counts", action="store_true", help="per-arm counts against the floors, never an outcome")
    mode.add_argument("--verdict", action="store_true", help="the 2027-01-15 read (refused before it)")
    mode.add_argument("--preflight", action="store_true", help="the verdict's checks only, at any time (exit 0 or 2)")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--db", default=None, help="a frozen aux.db copy (required for --verdict; default state-dir's)")
    ap.add_argument("--cutoff", default=None, help="counts mode only (default: the read's 2027-01-08 21:00 UTC)")
    ap.add_argument("--route-a", default=str(ROUTE_A_DEFAULT), help="the closed eligible set (YAML)")
    ap.add_argument("--snapshot", default=None, help="verdict: the 01-10 counts snapshot (JSON of counts mode)")
    ap.add_argument("--sr-v3", default=None, help="verdict: the closed sr-v3 record (YAML of its three dates)")
    ap.add_argument("--project", nargs="*", default=[], help="counts: later cutoffs to project route-B counts to")
    ap.add_argument("--json", default=None)
    a = ap.parse_args(argv)
    if (a.verdict or a.preflight) and (a.snapshot is None or a.db is None or a.cutoff is not None or a.project):
        ap.error("verdict and preflight need --snapshot and --db, and take no --cutoff or --project (the card's)")
    if a.preflight:
        refusal, _ = preflight(a)
        print(json.dumps({"refused": refusal} if refusal is not None else {"preflight": "ok"}))
        return 2 if refusal is not None else 0
    if a.verdict:
        now = clock()
        if now < READ_AT:
            print(json.dumps({"refused": f"the read is {READ_AT.isoformat()}, now {now.isoformat()}"}))
            return 2
        refusal, checked = preflight(a)
        if refusal is not None:
            print(json.dumps({"refused": refusal}))
            return 2
        path = Path(a.state_dir) / VERDICT_FILE
        try:
            fh = path.open("x")
        except FileExistsError:
            try:
                done = json.loads(path.read_text())
            except ValueError:
                done = None
            if isinstance(done, dict) and done.get("verdict") in VERDICTS:
                print(json.dumps({"refused": f"{VERDICT_FILE} exists: the read is once"}))
                return 2
            if isinstance(done, dict) and "in_progress" in done:
                print(json.dumps({"refused": f"a read is in progress since {done['in_progress']} ({VERDICT_FILE})"}))
                return 2
            out = {"card": CARD, "read_at": now.isoformat(), "verdict": "MAINTENANCE",
                   "errors": {"verdict_file": f"an earlier read left an empty or invalid {VERDICT_FILE}"}}
            print(json.dumps(out, indent=1, sort_keys=True))
            return exit_code(out)
        with fh:
            fh.write(json.dumps({"in_progress": now.isoformat()}) + "\n")
            fh.flush()
            try:
                out = _verdict(a, ctx_factory, now, checked)
            except Exception as exc:  # noqa: BLE001 - G3-D: evidence that cannot be produced is MAINTENANCE
                out = {"card": CARD, "read_at": now.isoformat(), "verdict": "MAINTENANCE",
                       "errors": {"setup": f"{type(exc).__name__}: {exc}"}}
            text = json.dumps(out, indent=1, sort_keys=True, default=str)
            fh.seek(0)
            fh.truncate()
            fh.write(text + "\n")
        print(text)
        if a.json:
            Path(a.json).write_text(text + "\n")
        return exit_code(out)
    if a.db:                 # a frozen snapshot: its code must be a known, clean commit (eval F3)
        fp = fingerprint(Path(a.db))
        why = "no git head" if fp.get("git_head") in (None, "", "unknown") else code_dirty()
        if why is not None:
            print(json.dumps({"refused": f"--counts --db: {why}"}))
            return 2
    work = Path(tempfile.mkdtemp(prefix="g3_read_"))
    try:
        src = Path(a.db) if a.db else Path(a.state_dir) / "aux.db"
        db = Database(copy_ro(src, work), "aux", migrate=False)
        ctx = ctx_factory(Path(a.state_dir), a.data_root)
        route_path = Path(a.route_a)
        out = counts(db, ctx, cutoff=_ts(a.cutoff) if a.cutoff else READ_CUTOFF, route_a_set=load_route_a(route_path),
                     project=[_ts(p) for p in a.project], fp=fingerprint(Path(a.db) if a.db else None),
                     route_a_sha256=_sha(route_path))
        text = json.dumps(out, indent=1, sort_keys=True)
        print(text)
        if a.json:
            Path(a.json).write_text(text + "\n")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
