"""geo-v1 scheduler jobs (card section 10, the pre-registered feedback loop: "The scheduler runs it; there is no manual
step"; architecture slice S4). goldbot/ops/jobs.py keeps thin wrappers; the bodies are here.

  geo_label     23:35 UTC daily (after the 23:10 nightly_costs labeller and feature snapshot): every r2-labelled demo
                candidate's all-template labels (`geo_demo.label_day`), then the kill rule over the served decisions
                (writes geo_suspended), then the champion's auto-revert (`geo_loop.rollback_check`) or the SHADOW's
                one look (`geo_loop.shadow_check` on the shadow sha's own decisions after its shadow row; quant
                ruling 2026-12-11).
  geo_finetune  23:50 UTC daily: `geo_loop.finetune` of the served model on the admissible demo frame, the pinned
                history rows 1:1, the lineage prequential read (the champion's ancestry, last 20 session days); a
                SHADOW is never fine-tuned (`not_started: shadow_pointer`).
  geo_refit     Sunday 15:30 UTC: `geo_loop.refit` from scratch; it runs only once the history read passed (the refit
                cannot serve without it, so a fit before then is CPU spent on an artifact that is always held).

Every result carries the learning-job contract's standard keys (rows_in, weights_changed, published, not_started;
goldbot/ops/learning_contract.py). Nothing runs before K is booked with spec_sha AND loop_sha (`geo_train.booked`):
`not_started: k_not_booked`, a gate the contract reads as ok until the card's booking deadline, then WARN and FAIL
(`learning_contract.GEO_FINETUNE_GATES` / `GEO_REFIT_GATES`; no_champion, shadow_pointer and the history waits until
G3). The loop's own loop_sha
check FAILs any run whose code is not the booked loop. Demo only; nothing here sends an order.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from goldbot.data import holdout_guard
from goldbot.data.timeutil import epoch_ns
from goldbot.db import Database
from goldbot.research import geo_demo as D
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_train as GT
from goldbot.research import geo_v1 as G
from goldbot.research import windows as WN
from goldbot.research.geo_constants import LOOP

if TYPE_CHECKING:
    from goldbot.ops.jobs import JobContext

log = logging.getLogger("goldbot.geo_jobs")

LABEL_LOOKBACK = pd.Timedelta(days=35)      # the bars read for unlabelled candidates (older ones: aged_out, not read)
PROBE_N = 2_000                             # the fixed probe set: a seeded sample of the 2017 history rows
PROBE_YEAR = 2017
HISTORY_DIR = "geo"                           # <state>/geo/history-<sha256>.parquet: the booked rows, backed up
HISTORY_NOT_PASSED = "history_not_passed"   # geo_refit's not_started prefix before the history read passed
# the two waits the learning contract gates until G3, by exact name (SRE re-verify S6 C1); every other reason (an
# unreadable ledger or completion row, another spec_sha, a FAIL verdict, a registry verdict not continue) is a fault or
# a result, passed through as `history_not_passed:<why>` and judged as normal
HISTORY_NO_ROW = f"{HISTORY_NOT_PASSED}:no_completion_row"
HISTORY_NOT_IN_LEDGER = f"{HISTORY_NOT_PASSED}:not_booked_in_ledger"


def history_reason(why: str) -> str:
    """geo_refit's not_started for the history gate's `why` (`geo_train.history_gate`)."""
    if why.startswith("history read: no completion row"):
        return HISTORY_NO_ROW
    if why == "history read: not booked in the read-once ledger":
        return HISTORY_NOT_IN_LEDGER
    return f"{HISTORY_NOT_PASSED}:{why}"


def _standard(not_started: list[str], **extra: Any) -> dict[str, Any]:
    return {"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": not_started, **extra}


def _now(ctx: JobContext) -> pd.Timestamp:
    return ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")


def _ledger(ctx: JobContext) -> Path:
    return Path(ctx.trials.path).parent / WN.READS_LEDGER


def _brokers(ctx: JobContext) -> tuple[str, ...]:
    return tuple(sorted({str(a.broker) for a in ctx.accounts if a.enabled and a.mode == "demo"}))


def _code_sha() -> str:
    from goldbot.research.run_manifest import ManifestError, code_state
    try:
        sha, dirty = code_state()
    except (ManifestError, OSError):
        return "unknown"
    return f"{sha}{'+dirty' if dirty else ''}"


def _aux(ctx: JobContext) -> Database | None:
    from goldbot.db.connection import db_path
    return Database.open(ctx.state_dir, "aux") if db_path(ctx.state_dir, "aux").exists() else None


def _booked(ctx: JobContext) -> tuple[list[dict[str, Any]], GT.Booked | None]:
    rows = GT.read_registry(ctx.trials.path)
    return rows, GT.booked(rows, _ledger(ctx))


def family_by_arm(path: Path | None = None) -> dict[str, str]:
    """arm id -> the family its exploration rows carry (`Arm.family`), from config/exploration_arms.yaml."""
    from goldbot.research import arms as A
    p = A.REPO_ROOT / "config" / "exploration_arms.yaml" if path is None else path
    return {a.id: a.family for a in A.load_arms(p, check_hash=False)}


def durable_rows_path(state_dir: Path, sha256: str) -> Path:
    """Where the history-read runner keeps the booked rows (scripts/research/geo_v1_train.py --apply): named by their
    sha256 under <state>/geo/, which the nightly backup carries with the rest of state/ (SRE review 2026-12-11 MEDIUM 3:
    a booking naming a scratch file would stop the loop for good once the file went)."""
    return Path(state_dir) / HISTORY_DIR / f"history-{sha256}.parquet"


def _booked_rows(k: GT.Booked, state_dir: Path | None) -> Path | None:
    """The booked rows file whose sha256 is the booked one: the booking's `rows`, else the sha-named copy under
    `state_dir` (`durable_rows_path`); None when neither holds those bytes."""
    path, want = k.booking.get("rows"), k.booking.get("rows_sha256")
    if not want:
        return None
    cands = [Path(str(path))] if path else []
    if state_dir is not None:
        cands.append(durable_rows_path(state_dir, str(want)))
    for p in cands:
        if not p.is_file():
            continue
        if hashlib.sha256(p.read_bytes()).hexdigest() == want:
            return p
        log.warning("geo-v1: the history rows at %s are not the booked %s: not read", p, str(want)[:12])
    return None


def history_frame(k: GT.Booked, state_dir: Path | None = None) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """The history rows the history read was booked on (the booking ref's `rows`, else its sha-named copy under
    `state_dir`; the sha256 re-checked either way) in the loop's shape (decided_ns; family the arm's own, the name its
    demo rows carry, so the 1:1 history mix stratifies on the same key), and the fixed probe set; None when not
    recorded, missing or altered."""
    path = _booked_rows(k, state_dir)
    if path is None:
        return None
    rows = pd.read_parquet(str(path))
    rows["decision_utc"] = pd.to_datetime(rows["decision_utc"], utc=True)
    holdout_guard.refuse(rows, what="geo-v1 history rows", col="decision_utc")     # learn 2010-17 only, never sealed
    if "family" not in rows.columns:
        fam = family_by_arm()
        rows["family"] = rows["arm"].astype(str).map(lambda a: fam.get(a, a))
    rows["decided_ns"] = epoch_ns(pd.DatetimeIndex(rows["decision_utc"]))
    year = rows[pd.DatetimeIndex(rows["decision_utc"]).year == PROBE_YEAR]
    pool = year if len(year) else rows
    pick = np.sort(np.random.default_rng(G.SPEC.seed).choice(len(pool), size=min(PROBE_N, len(pool)), replace=False))
    return rows, pool.iloc[pick].reset_index(drop=True)


def geo_label(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Labels, the kill rule and the auto-revert (module docstring). rows_in: candidates labelled tonight."""
    from goldbot.data.account_bars import account_bars_1m
    db = _aux(ctx)
    if db is None:
        return _standard(["no_aux_db"])
    now = _now(ctx)
    start = max(gl.NOMINAL_FROM, slot - LABEL_LOOKBACK)
    symbol = {str(a.account_id): str(a.symbol) for a in ctx.accounts}

    def bars_for(account: str, broker: str) -> pd.DataFrame:
        return account_bars_1m(ctx.store, account_id=account, broker=broker, symbol=symbol.get(account, "XAUUSD"),
                               start=start, end=slot, as_of=slot)
    brokers = _brokers(ctx)
    failed: list[str] = []
    try:                                      # code review S6 C3: a labeller error never skips the safety steps
        labels = D.label_day(db, bars_for, cutoff=slot, brokers=brokers, since=start)  # older: minutes are gone
    except Exception as exc:                  # noqa: BLE001 - reported; the kill rule, revert and look still run
        log.warning("geo_label: label_day failed (%s); the kill rule and the checks still run", exc)
        labels, failed = {"labelled": 0}, [f"label_day:{type(exc).__name__}: {exc}"]
    failed += [f"label_bars:{a}" for a in sorted(labels.get("errors") or {})]
    if stale := D.stale_labels(db):           # rows of an old label version: excluded from every read, WARN
        failed.append(f"geo:stale_label_version:{stale}")
    bases = D.geo_bases()
    dec = D.decisions(db, D.labelled_frame(db, now=now, brokers=brokers, bases=bases))
    ptr = gs.serving(db)
    kill = D.kill_rule(db, dec, model_sha=None if ptr is None else ptr.model_sha, now=now)
    rate = D.geo_rate(db)                     # the rate tripwire (card section 10a): hold once, released by the rerun
    if rate is not None and rate[1] > LOOP.rate_max and not gs.hold_written(db, gs.RATE_TRIPWIRE):
        gs.hold(db, rule=gs.RATE_TRIPWIRE, now=now, detail=f"mean {rate[1]:.2f} GEO candidates a session day over "
                f"the first {rate[0]} > {LOOP.rate_max}: rerun geo_kill_sim.py at this rate")
    if gs.held(db):
        failed.append("geo:rate_hold")
    out = _standard(failed, rows_in=int(labels["labelled"]), labels=labels, decisions=len(dec), kill=kill,
                    geo_rate=None if rate is None else {"days": rate[0], "mean": rate[1]})
    rows, k = _booked(ctx)
    if ptr is None or k is None:
        return out
    if ptr.state == "shadow":                 # no revert for a shadow: its one look instead
        try:
            t = GT.V1Trainer.from_model(gs.load(db, ptr.model_sha), k_refs=k.k_refs, registry_rows=rows)
        except gs.GeoArtifactError as exc:
            out["not_started"] = [*failed, f"shadow_check:{exc}"]
            return out
        if D.shadow_stalled(db, ptr.model_sha, since_ns=ptr.written_ns, now=now):    # S6 C2: not a gate
            out["not_started"] = [*out["not_started"], "shadow:no_decisions"]
        read = D.prequential(dec, shas={ptr.model_sha}, since_ns=ptr.written_ns, days=None, now=now,
                             market=t.market_columns)
        look = gl.shadow_check(db, read, now=now, booked_loop_sha=k.loop_sha)
        out["shadow_check"] = look.model_dump(mode="json")
        if look.status == "FAIL":
            out["not_started"] = [*out["not_started"], *(list(look.not_started) or list(look.warnings))]
        return out
    try:
        champ = gs.load(db, ptr.model_sha)
        parent_value = None
        if champ.parent_sha is not None and gs.exists(db, champ.parent_sha):
            heads = gs.load(db, champ.parent_sha).heads()
            t = GT.V1Trainer.from_model(champ, k_refs=k.k_refs, registry_rows=rows)
            parent_value = lambda r: t.value(heads, r)  # noqa: E731
        harm = D.harm_read(dec, served_sha=champ.model_sha, parent_value=parent_value, since_ns=ptr.written_ns)
        run = gl.rollback_check(db, harm, now=now,
                                booked_loop_sha=k.loop_sha)
    except gs.GeoArtifactError as exc:
        out["not_started"] = [*failed, f"rollback:{exc}"]
        return out
    out["rollback"] = run.model_dump(mode="json")
    if run.status == "FAIL":
        out["not_started"] = [*failed, *(list(run.not_started) or list(run.warnings))]
    return out


def geo_finetune(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """`geo_loop.finetune` of the served model (module docstring)."""
    db = _aux(ctx)
    if db is None:
        return _standard(["no_aux_db"])
    rows, k = _booked(ctx)
    if k is None:
        return _standard(["k_not_booked"])
    ptr = gs.serving(db)
    if ptr is None:
        return _standard(["no_champion"], warnings=["geo:no_update"])
    if ptr.state == "shadow":                 # a gate of the learning contract until the card's G3
        return _standard(["shadow_pointer"], warnings=["geo:no_update"])
    hist = history_frame(k, _ledger(ctx).parent)
    if hist is None:
        return _standard(["history_rows:missing"])
    try:
        champ = gs.load(db, ptr.model_sha)
    except gs.GeoArtifactError as exc:
        return _standard([f"champion:{exc}"])
    now = _now(ctx)
    bases = D.geo_bases()
    trainer = GT.V1Trainer.from_model(champ, k_refs=k.k_refs, registry_rows=rows)
    demo, counts = D.load_demo(db, now=now, brokers=_brokers(ctx), bases=bases)
    dec = D.decisions(db, D.labelled_frame(db, now=now, brokers=_brokers(ctx), bases=bases))
    read = D.prequential(dec, shas=gs.lineage(db, champ.model_sha), now=now, market=trainer.market_columns)
    run = gl.finetune(db, demo=demo, history=hist[0], probe=hist[1], trainer=trainer, now=now, seed=G.SPEC.seed,
                      code_sha=_code_sha(), prequential=read, booked_loop_sha=k.loop_sha)
    return run.model_dump(mode="json") | {"demo_counts": counts}


def geo_refit(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """`geo_loop.refit` (module docstring)."""
    db = _aux(ctx)
    if db is None:
        return _standard(["no_aux_db"])
    rows, k = _booked(ctx)
    if k is None:
        return _standard(["k_not_booked"])
    ok, why = GT.history_gate(rows, _ledger(ctx), k)
    if not ok:
        return _standard([history_reason(why)])        # the two waits are gates until the card's G3
    hist = history_frame(k, _ledger(ctx).parent)
    if hist is None:
        return _standard(["history_rows:missing"])
    now = _now(ctx)
    bases = D.geo_bases()
    trainer = GT.V1Trainer(market=G.market_columns(hist[0]), k_refs=k.k_refs, registry_rows=rows)
    demo, counts = D.load_demo(db, now=now, brokers=_brokers(ctx), bases=bases)
    dec = D.decisions(db, D.labelled_frame(db, now=now, brokers=_brokers(ctx), bases=bases))
    ptr = gs.serving(db)                      # a refit challenger's parent is the served champion: its lineage read
    read = (D.prequential(dec, shas=gs.lineage(db, ptr.model_sha), now=now, market=trainer.market_columns)
            if ptr is not None and ptr.state == "champion" else None)
    run = gl.refit(db, demo=demo, history=hist[0], probe=hist[1], trainer=trainer, now=now, seed=G.SPEC.seed,
                   code_sha=_code_sha(), registry_rows=rows, history_trial=k.trial,
                   prequential=read, booked_loop_sha=k.loop_sha, read_ledger=_ledger(ctx),
                   booked_read_key=str(k.read_key), booked_spec_sha=k.spec_sha)
    return run.model_dump(mode="json") | {"demo_counts": counts}


__all__ = ["family_by_arm", "geo_finetune", "geo_label", "geo_refit", "history_frame"]
