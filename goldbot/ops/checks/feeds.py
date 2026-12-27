"""Feeds and data health checks: cost tables, data quality, drift, model watch, feature versions, news, feed reconciliation."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import pandas as pd
import yaml

from goldbot.config import DiscoverySettings
from goldbot.data.crossfeed import check_reconciliation
from goldbot.data.ticks import check_tick_record
from goldbot.ops.checks._base import (
    COSTS_FAIL_DAYS,
    COSTS_PUBLISHED_WARN_DAYS,
    COSTS_WARN_DAYS,
    DQ_WINDOW_HOURS,
    NEWS_STALE_POLLS,
    Check,
    Status,
    WindowCache,
    _age,
    _cached_window,
    _part_files,
    _read_json,
    _skipped,
)
from goldbot.ops.checks.registry import (
    BLOCK_COSTS,
    BLOCK_COSTS_PUBLISHED,
    BLOCK_RECONCILIATION,
    BLOCK_TAIL,
    register_check,
)
from goldbot.ops.observe import check_observe

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext


def _publishes_costs(ctx: HealthContext) -> bool:
    """check_costs_published runs only with `costs.publish_release` on."""
    return ctx.settings is not None and ctx.settings.costs.publish_release


@register_check("account", block=BLOCK_COSTS, pos=10)
def check_costs(ctx: HealthContext, account_id: str) -> Check:
    name = f"costs:{account_id}"
    f = ctx.state_dir / f"costs_{account_id}.json"
    if not f.exists():
        return Check(name=name, status="warn", reason="no cost table yet (nightly_costs has not run): engine uses priors")
    try:
        raw = _read_json(f)
        built = pd.Timestamp(raw["built_utc"])
        built = built.tz_localize("UTC") if built.tzinfo is None else built
    except (ValueError, OSError, KeyError) as exc:
        return Check(name=name, status="fail", reason=f"cost table unreadable: {exc}")
    days = (ctx.now - built).total_seconds() / 86400
    msg = f"built {days:.1f} d ago"
    if days > COSTS_FAIL_DAYS:
        return Check(name=name, status="fail", reason=msg + f" (> {COSTS_FAIL_DAYS:.0f} d)")
    if days > COSTS_WARN_DAYS:
        return Check(name=name, status="warn", reason=msg)
    if raw.get("swap_long_usd_per_lot") is None or raw.get("swap_short_usd_per_lot") is None:
        # research and retraining then charge the settings' swap prior (see state/broker_terms_<account>.json)
        return Check(name=name, status="warn", reason=msg + "; no measured swap from the terminal: swap prior in use")
    return Check(name=name, status="ok", reason=msg)


# finance audit GAP-05: closed trades whose P&L is not net (costs not recorded) are left out of every net figure; above
# one in five over a month the net totals rest on too thin a part of the trading to be read as the month's result.
# A data-quality warning only, never a fail: nothing trades differently because of it
PNL_BASIS_WINDOW_DAYS = 30
PNL_BASIS_GROSS_WARN_PCT = 20.0


@register_check("account", block=BLOCK_COSTS, pos=20)
def check_pnl_basis(ctx: HealthContext, account_id: str) -> Check:
    """Share of this account's closed trades over the last PNL_BASIS_WINDOW_DAYS (by exit) that are not net
    (gates_phase.pnl_basis: "gross", or a legacy row without both commission and swap). The reports leave those out
    of every net figure ("nothing gross is labelled net"), so WARN when more than PNL_BASIS_GROSS_WARN_PCT of them are;
    never FAIL, even on an unreadable record: it is a reporting-quality signal, not a trading fault.

    The closed-trade record never holds exploration, control or cost-probe closes (they would feed the phase gate), so
    a demo account that only explores used to read "no closed trades". Those closes are counted from the trade ledger
    (ops/learning_ledger.py; net = commission and swap both recorded), once each, and the line says how many came from
    which kind. An unreadable aux.db is a WARN with the reason, never a FAIL."""
    from goldbot.ops.gates_phase import load_closed_trades, pnl_basis
    from goldbot.ops.learning_ledger import read_learning_closes, recorded_keys, without_recorded
    from goldbot.telegram.entry_text import account_name
    name = f"pnl_basis:{account_id}"
    try:
        trades, err = load_closed_trades(ctx.state_dir)
    except (OSError, ValueError) as exc:
        return Check(name=name, status="warn", reason=f"closed-trade record unreadable: {type(exc).__name__}")
    since = ctx.now - pd.Timedelta(days=PNL_BASIS_WINDOW_DAYS)
    rows = [t for t in trades if t.account_id == account_id and since <= t.exit_utc <= ctx.now]
    total, not_net = len(rows), sum(pnl_basis(t) != "net" for t in rows)
    note = f"; {err}" if err else ""
    unreadable = bool(err)
    by_kind: dict[str, int] = {}
    censored = 0
    # the ledger is built once per health run (ctx.memo), not once per account; the record's own trades are dropped per call
    if "learning" not in ctx.memo:
        try:
            ctx.memo["learning"] = read_learning_closes(ctx.state_dir, ctx.now)
        except Exception as exc:                  # noqa: BLE001 - reporting only: a torn ledger never fails the check
            ctx.memo["learning"] = type(exc).__name__
    learn = ctx.memo["learning"]
    if isinstance(learn, str):
        unreadable = True
        note += f"; trade ledger unreadable: {learn}"
        learn = None
    else:
        learn = without_recorded(learn, recorded_keys(trades))
    if learn is not None:
        if learn.unreadable:
            unreadable = True
            note += f"; trade ledger source unreadable: {', '.join(learn.unreadable)} (those trades are missing)"
        for c in learn.rows:
            if c.account == account_name(account_id) and since <= c.exit_utc <= ctx.now:
                if c.censored:                    # counted apart, never in the net share
                    censored += 1
                    continue
                by_kind[c.kind] = by_kind.get(c.kind, 0) + 1
                total += 1
                not_net += not c.net
    status: Literal["ok", "warn"] = "warn" if unreadable else "ok"
    if not total:
        cens = f" ({censored:,} censored exploration trades not counted)" if censored else ""
        return Check(name=name, status=status,
                     reason=f"no closed trades in the last {PNL_BASIS_WINDOW_DAYS} d{cens}{note}"[:400])
    pct = 100.0 * not_net / total
    split = ", ".join(f"{label} {by_kind[k]:,}" for k, label in (("exploration", "exploration"), ("control", "control"),
                                                                 ("cost_probe", "probes")) if k in by_kind)
    sources = (f" ({split})" if split else "") + (f"; {censored:,} censored, not counted" if censored else "")
    msg = (f"{not_net:,} of {total:,} closed trades in the last {PNL_BASIS_WINDOW_DAYS} d ({pct:.0f}%) are gross only "
           f"(costs not recorded){sources}")
    if pct > PNL_BASIS_GROSS_WARN_PCT:
        return Check(name=name, status="warn", reason=(f"{msg}, > {PNL_BASIS_GROSS_WARN_PCT:.0f}%: the net totals leave "
                                                       f"them out (check the broker's deal history){note}")[:400])
    return Check(name=name, status=status, reason=(msg + note)[:400])


@register_check("global", block=BLOCK_COSTS_PUBLISHED, pos=10, when=_publishes_costs)
def check_costs_published(ctx: HealthContext) -> Check:
    """With `costs.publish_release` on, research.yml charges the table on release costs-v1: warn when it was never
    published or is older than COSTS_PUBLISHED_WARN_DAYS (research is then on stale costs or the priors)."""
    name = "costs:published"
    f = ctx.state_dir / "costs_published.json"     # goldbot.ops.jobs.COSTS_PUBLISHED_FILE
    try:
        raw = _read_json(f) if f.exists() else {}
    except (ValueError, OSError) as exc:
        return Check(name=name, status="warn", reason=f"publish record unreadable: {exc}")
    last = f"; last attempt: {raw['last_result']}" if raw.get("last_result") else ""
    if not raw.get("published_utc"):
        return Check(name=name, status="warn",
                     reason="cost table never published to release costs-v1: research charges the priors" + last)
    published = pd.Timestamp(raw["published_utc"])
    published = published.tz_localize("UTC") if published.tzinfo is None else published
    days = (ctx.now - published).total_seconds() / 86400
    msg = f"published {days:.1f} d ago"
    if days > COSTS_PUBLISHED_WARN_DAYS:
        return Check(name=name, status="warn", reason=msg + f" (> {COSTS_PUBLISHED_WARN_DAYS:.0f} d): research uses a "
                                                            "stale table" + last)
    return Check(name=name, status="ok", reason=msg)


# quant ruling 2026-11-06 Q9: research screens, qualification and the cost stop charge the cost of record; a broker's
# cells last measured longer ago than this are stale (the probes were halved on ICM the same day). Both bases are
# watched (diagnostics 2026-12-02: only v1 was, while v3 is research.discovery.cost_of_record's default and what new
# pre-registrations pin, ADR 0084). Finding COST-OF-RECORD-STALE (2026-12-07): every published version loads by its pin
# (research.cost_versions), so the table that ages is the NEWEST of each basis, the one a new pre-registration pins;
# COST_OF_RECORD_PATHS stay the defaults arm_costs.yaml and research.discovery name for the lines pinned to them
_CONFIG = Path(__file__).resolve().parents[3] / "config"
COST_OF_RECORD_DIR: Path = _CONFIG
COST_OF_RECORD_PATHS: dict[str, Path] = {"v1": _CONFIG / "cost_of_record.yaml",
                                         "v3": _CONFIG / "cost_of_record_v3.yaml"}
COST_OF_RECORD_STALE_DAYS = 30.0
# quant LOW-2 on d8d1e14a: a published version is never rewritten (ADR 0084 point 6; cost_of_record refuses --out on
# an existing file)
COST_OF_RECORD_REMEDY = ("publish a new version (.N+1, a new file; an existing version is never rewritten) via PR "
                         "(ADR 0064, ADR 0084 point 6); lines pinned to an older version keep charging it until "
                         "re-pinned")


@register_check("global", block=BLOCK_COSTS_PUBLISHED, pos=20)
def check_cost_of_record(ctx: HealthContext) -> Check:
    """WARN when a judged cost of record ended its measurement window more than COST_OF_RECORD_STALE_DAYS ago (its
    gold brokers' cells: ICM and Vantage), when a basis has none, or when a table is unreadable; never FAIL (no entry
    depends on it). Judged (quant NO-GO F1 2026-12-07, option (a)): the union of the newest published table of each
    basis (v1, v3: `cost_versions.newest` over COST_OF_RECORD_DIR) and every table a configured consumer resolves
    (`cost_versions.consumers`: arm_costs.yaml, research.discovery.cost_of_record, research.position, weekly_review).
    A consumer still charging a superseded table WARNs "consumer <name> charges <version>, superseded by <newest>;
    <k> non-sparse cells charge less than the newest"; re-pinning a default is a research decision, never this
    check's. The remedy is a new version in a new file, published via PR (COST_OF_RECORD_REMEDY), never a command
    that rewrites config/ on the host."""
    from goldbot.research import cost_versions as CV
    name = "costs:of_record"
    try:
        pub = CV.published(COST_OF_RECORD_DIR)
    except ValueError as exc:
        return Check(name=name, status="warn", reason=f"{exc}: research and qualification may charge stale costs; "
                                                      + COST_OF_RECORD_REMEDY)
    warns: list[str] = []
    fresh: list[str] = []
    newest: dict[str, CV.Published] = {}
    for basis in CV.BASES:
        got = [p for p in pub.values() if p.basis == basis]
        if not got:
            warns.append(f"cost of record {basis}: none published")
            continue
        newest[basis] = max(got, key=lambda x: (x.measured_until, CV.version_key(x.version)))
    discovery = ctx.settings.research.discovery.cost_of_record if ctx.settings is not None else \
        DiscoverySettings().cost_of_record
    by_file = {p.path.name: p for p in pub.values()}
    on_table: dict[str, list[str]] = {}
    try:
        wanted = CV.consumers(COST_OF_RECORD_DIR, discovery=discovery)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        wanted = {}
        warns.append(f"cost consumers unreadable: {type(exc).__name__}")
    for consumer, path in wanted.items():
        p = by_file.get(path.name)
        if p is None:
            warns.append(f"consumer {consumer} reads {path.name}: not a published cost of record")
            continue
        on_table.setdefault(p.version, []).append(consumer)
    judged = {p.version: p for p in newest.values()} | {v: pub[v] for v in on_table}
    for p in sorted(judged.values(), key=lambda x: (x.basis, CV.version_key(x.version))):
        days = (ctx.now - p.measured_until).total_seconds() / 86400
        if days < 0:        # quant 2-A 2026-12-08: a future-dated table is a wrong window_utc, never a fresh one
            warns.append(f"cost of record {p.basis} {p.version} measured_until {p.measured_until:%Y-%m-%d %H:%M} "
                         f"after now: table window_utc wrong")
        elif days > COST_OF_RECORD_STALE_DAYS:
            warns.append(f"cost of record {p.basis} {p.version} cells of {', '.join(p.brokers) or 'no broker'} last "
                         f"measured {days:.0f} d ago (> {COST_OF_RECORD_STALE_DAYS:.0f} d)")
        elif p.version in {n.version for n in newest.values()}:
            fresh.append(f"{p.basis} {p.version} {days:.0f} d")
        top = newest.get(p.basis)
        if top is not None and top.version != p.version and p.version in on_table:
            k = CV.cheaper_cells(p.path, top.path)
            warns.append(f"consumer {', '.join(sorted(on_table[p.version]))} charges {p.version}, superseded by "
                         f"{top.version}; {k} non-sparse cells charge less than the newest")
    pinned = sorted((v for v in pub if v not in judged), key=CV.version_key)
    older = f"; older versions loadable for their pins: {', '.join(pinned)}" if pinned else ""
    if warns:
        return Check(name=name, status="warn", reason=(
            "; ".join(warns) + ": research and qualification charge stale costs; " + COST_OF_RECORD_REMEDY))
    return Check(name=name, status="ok",
                 reason=f"newest cost of record per basis measured within {COST_OF_RECORD_STALE_DAYS:.0f} d and "
                        f"every consumer charges it ({', '.join(fresh)}){older}")


def _refresh_job(ctx: HealthContext) -> dict[str, Any]:
    """The scheduler's record of job cost_refresh_check ({} when none), read as check_scheduler reads it."""
    from goldbot.db.bookkeeping import scheduler_status
    from goldbot.ops.cost_refresh import JOB
    doc = scheduler_status(ctx.state_dir)
    if doc is None:
        f = ctx.state_dir / "scheduler.json"
        try:
            doc = _read_json(f) if f.exists() else None
        except (ValueError, OSError):
            doc = None
    return dict(((doc or {}).get("jobs") or {}).get(JOB) or {})


def _young(half: Any) -> bool:
    """A half skipped because its table is younger than the run window, naming the first later window."""
    from goldbot.ops.cost_refresh import LATER_WINDOW
    return isinstance(half, dict) and half.get("skipped") == LATER_WINDOW and \
        isinstance(half.get("first_later_window"), dict)


def _refresh_half(key: str, half: Any, slot_day: pd.Timestamp | None) -> tuple[list[str], str | None, str]:
    """(due cells, can't-check reason, ok summary) of one half (v3, v1 or a consumer's "<basis>@<version>") of the
    job's result. A table younger than the window (skipped LATER_WINDOW, with the first window that judges it) is no
    failure to check (2026-12-08): point 6 judges a LATER window, and costs:of_record ages the table itself. "Not yet
    judged" has an upper bound (quant 2-A 2026-12-08): the first later window must start no later than `slot_day`
    (the run window's to_day + 1 day); a later start means the table was measured past the slot, so its window_utc is
    wrong and the half is can't-check."""
    if not isinstance(half, dict):
        return [], f"{key} result malformed", ""
    version = half.get("version") or "?"
    if _young(half):
        nxt = half["first_later_window"]
        try:
            start = pd.Timestamp(nxt.get("from_day"))
        except (TypeError, ValueError):
            start = None
        if start is None or pd.isna(start) or slot_day is None or start > slot_day:
            return [], f"{key} {version}: measured_until after the run slot; table window_utc wrong", ""
        return [], None, (f"{key} {version}: younger than the window, first judged over "
                          f"{nxt.get('from_day', '?')}..{nxt.get('to_day', '?')}")
    if half.get("not_applicable"):
        return [], None, f"{key} {version}: {half['not_applicable']}"
    if half.get("skipped"):
        return [], f"{key} {version}: {half['skipped']}", ""
    due = half.get("due")
    if not isinstance(due, list):
        return [], f"{key} result malformed", ""
    raw_n = half.get("n_fills")
    n: dict[str, Any] = raw_n if isinstance(raw_n, dict) else {}
    counts = ", ".join(f"{b} {v}" for b, v in sorted(n.items()))
    raw_w = half.get("window")
    span = f" {raw_w.get('from_day', '?')}..{raw_w.get('to_day', '?')}" if isinstance(raw_w, dict) else ""
    thin = half.get("thin") if isinstance(half.get("thin"), list) else []
    if key.split("@")[0] == "v1":       # what a screen charges the cell (quant C2): charged_round_trip_usd / overshoot_of_record_usd
        seen = {**(half.get("round_trip_usd") or {}), **(half.get("overshoot_usd") or {})}
        charge = half.get("charge_usd") or {}
        cells = [f"{c} (realised {seen.get(c, '?')} > charge {charge.get(c, '?')})" for c in due]
    else:
        nd = half.get("n_due") or {}
        cells = [f"{c} (n {nd[c]})" if c in nd else str(c) for c in due]
    fine = f"{key} {version}{span} (fills {counts or 0}" + (f"; {len(thin)} thin cells" if thin else "") + ")"
    return ([f"{key} {version}{span}: {', '.join(cells)}"] if cells else []), None, fine


def _latched_cells(result: Any, *, every: bool = False) -> str:
    """The fired triggers the job's result holds open (`cost_refresh.latch`), without the ones its own halves name as due
    unless `every` (a result too old to name them itself), "<basis> <version>: <cells> (fired over
    <window>)" per window (finding COST-TRIGGER-SELF-CLEARS); "" with none. The count leads and the names are cut at
    HELD_NAMES_CHARS, so the health line's length limit hides neither that cells are held nor the cells due now."""
    held = result.get("latched") if isinstance(result, dict) else None
    out: list[str] = []
    n = 0
    for basis, versions in (held if isinstance(held, dict) else {}).items():
        half = result.get(basis)
        half = half if isinstance(half, dict) else {}
        now = list(half.get("due") or [])
        for version, x in versions.items():
            by_window: dict[str, list[str]] = {}
            for cell, c in x["cells"].items():
                if every or cell not in now or half.get("version") != version:
                    w = c.get("window") or {}
                    n += 1
                    by_window.setdefault(f"{w.get('from_day', '?')}..{w.get('to_day', '?')}", []).append(cell)
            out += [f"{basis} {version}: {', '.join(cells)} (fired over {w})" for w, cells in by_window.items()]
    names = "; ".join(out)
    names = names if len(names) <= HELD_NAMES_CHARS else names[:HELD_NAMES_CHARS].rstrip(" ,;") + " ..."
    return f"refresh due, held until a newer version is loaded ({n} cell{'s' if n > 1 else ''}): {names}" if n else ""


HELD_NAMES_CHARS = 220


# quant C7 on dd029008: an older result is no read of the current window (the job runs Tue-Sat, so a long weekend
# leaves at most 3 days and a bit)
COST_REFRESH_STALE_DAYS = 4.0


@register_check("global", block=BLOCK_COSTS_PUBLISHED, pos=30)
def check_cost_refresh_due(ctx: HealthContext) -> Check:
    """ADR 0084 point 6 (quant MED-2 2026-12-02): "any cell whose realised mean over a later 10-session-day window
    exceeds its charge forces `.N+1`". From job cost_refresh_check's last result (goldbot/ops/cost_refresh.py): WARN
    naming the cells due ("icm/all/all"), or "can't check" when there is no run, the run failed, its slot is more than
    COST_REFRESH_STALE_DAYS old or a half was skipped (no research bars over the window, no aux.db, an unreadable
    table); ok when nothing is due. A table younger than the window (its measurement window overlaps it) is not judged
    yet and reads ok with its first later window (2026-12-08), "not yet judged: ..." when no half was judged; a first
    later window starting after the run's slot is can't check (window_utc wrong, quant 2-A/2-B 2026-12-08). A cell that
    fired stays named, with the window that fired it, until a newer version is loaded (`latched`). Never
    FAIL: no entry depends on it."""
    name = "costs:refresh_due"
    job = _refresh_job(ctx)
    result = job.get("last_result")
    held = _latched_cells(result)
    open_ = _latched_cells(result, every=True)
    also = f" | {open_}" if open_ else ""
    if job.get("last_ok") is False:
        return Check(name=name, status="warn", reason=("can't check: the last cost_refresh_check run failed (see "
                                                       "job:cost_refresh_check)" + also)[:600])
    if not isinstance(result, dict):
        return Check(name=name, status="warn", reason="can't check: cost_refresh_check has not run yet")
    slot = pd.Timestamp(job["last_slot"]) if job.get("last_slot") else None
    if slot is not None and (ctx.now - slot).total_seconds() > COST_REFRESH_STALE_DAYS * 86400:
        return Check(name=name, status="warn", reason=(f"can't check: last run {slot:%Y-%m-%d} (over "
                                                       f"{COST_REFRESH_STALE_DAYS:.0f} d ago; see "
                                                       f"job:cost_refresh_check)" + also)[:600])
    raw_win = result.get("window")
    win: dict[str, Any] = raw_win if isinstance(raw_win, dict) else {}
    span = f"{win.get('from_day', '?')}..{win.get('to_day', '?')}"
    try:
        slot_day: pd.Timestamp | None = pd.Timestamp(win["to_day"]) + pd.Timedelta(days=1)
    except (KeyError, TypeError, ValueError):
        slot_day = None
    due: list[str] = []
    cant: list[str] = []
    fine: list[str] = []
    # "v3", "v1" (the newest of each basis) then every consumer table "<basis>@<version>" (quant NO-GO F1 2026-12-07)
    keys = ["v3", "v1"] + sorted(k for k in result if "@" in str(k) and str(k).split("@")[0] in ("v3", "v1"))
    for key in keys:
        d, c, f = _refresh_half(key, result.get(key), slot_day)
        due += d
        cant += [c] if c else []
        fine += [f] if f else []
    parts = []
    if held:            # first: the line is cut at 600 characters
        parts.append(held + ("" if due else "; " + COST_OF_RECORD_REMEDY))
    if due:
        parts.append(f"cost of record refresh due over {span} (realised above the charge): {'; '.join(due)}; "
                     + COST_OF_RECORD_REMEDY)
    if cant:
        parts.append("can't check " + "; ".join(cant))
    if parts:
        return Check(name=name, status="warn", reason=" | ".join(parts)[:600])
    if all(_young(h := result.get(k)) or (isinstance(h, dict) and h.get("not_applicable")) for k in keys):   # quant 2-B 2026-12-08: nothing judged is no "no cell due"
        return Check(name=name, status="ok", reason=f"not yet judged: {', '.join(fine)}")
    return Check(name=name, status="ok", reason=f"no cell due over {span}: {', '.join(fine)}")


# data root -> (dq_events' part files when read, the window start read from, its rows): the same part-file cache as
# the decisions journal's (`_cached_window`); a fresh DuckDB read of dq_events cost ~0.4 s a pass (2026-11-10, round 3)
_DQ: WindowCache = {}


@register_check("global", block=BLOCK_TAIL, pos=10)
def check_data_quality(ctx: HealthContext) -> Check:
    """Design (Data quality): errors quarantine the batch and alert. Error-severity events (duplicate stamps, bid >
    ask, out-of-order bars) recorded by the loaders or the engines in the last DQ_WINDOW_HOURS warn here; their rows
    are in `bars_quarantine`, not in the bar tables, and an engine blocks entries while its feed is in error."""
    if ctx.settings is None:
        return Check(name="data_quality", status="warn", reason="settings unreadable: data root unknown")
    root = Path(ctx.settings.data_root)
    if not (root / "dq_events").exists():
        return Check(name="data_quality", status="ok", reason="no data-quality events recorded")
    from goldbot.data.store import Store
    since = ctx.now - pd.Timedelta(hours=DQ_WINDOW_HOURS)
    try:
        # every part of the table, any source or symbol: a new one may change the columns a fresh read returns
        ev = _cached_window(_DQ, (str(root.resolve()),), _part_files(root / "dq_events"), since, since, ctx.now,
                            lambda frm: Store(root).read("dq_events", start=frm))
    except (ValueError, OSError) as exc:
        return Check(name="data_quality", status="warn", reason=f"dq_events unreadable: {exc}")
    errs = ev[ev["severity"] == "error"] if not ev.empty and "severity" in ev.columns else ev.iloc[0:0]
    # an engine start's record (`engine_boot`, severity info, ADR 0091) is no finding: never counted as a warning
    warned = int((ev["severity"] != "info").sum()) if not ev.empty and "severity" in ev.columns else len(ev)
    if errs.empty:
        return Check(name="data_quality", status="ok", reason=f"no error events in {DQ_WINDOW_HOURS} h ({warned} warnings)")
    kinds = ", ".join(f"{k} x{n}" for k, n in errs["check"].value_counts().items())
    return Check(name="data_quality", status="warn",
                 reason=f"{len(errs)} error events in {DQ_WINDOW_HOURS} h ({kinds}): rows quarantined, see bars_quarantine")


@register_check("global", block=BLOCK_TAIL, pos=20)
def check_drift(ctx: HealthContext) -> Check:
    """state/drift.json (daily drift_watch): system halt fails, agent halts and size-downs warn, a stale file warns."""
    f = ctx.state_dir / "drift.json"
    if not f.exists():
        return Check(name="drift", status="ok", reason="no drift report yet (no champion, or drift_watch not run)")
    try:
        d = _read_json(f)
    except (ValueError, OSError) as exc:
        return Check(name="drift", status="fail", reason=f"drift.json unreadable (entries halted): {exc}")
    if d.get("system_halt"):
        why = "; ".join(d["system_halt"].get("reasons") or [])
        return Check(name="drift", status="fail",
                     reason=f"SYSTEM HALT pending review ({why}): python -m goldbot.ops.run drift-review")
    parts, status = [], "ok"
    if d.get("halted"):
        status = "warn"
        parts.append(f"halted agents: {', '.join(sorted(d['halted']))}")
    if d.get("size_factor"):
        status = "warn"
        parts.append(f"sized down: {', '.join(sorted(d['size_factor']))}")
    age_h = (ctx.now - pd.Timestamp(d.get("ts"))).total_seconds() / 3600 if d.get("ts") else float("inf")
    if age_h > 72:
        status = "warn"
        parts.append(f"report {age_h:.0f} h old")
    return Check(name="drift", status=cast(Status, status), reason="; ".join(parts) or "no drift")


@register_check("global", block=BLOCK_TAIL, pos=35)
def check_model_serving(ctx: HealthContext) -> Check:
    """Champions and challengers the serving rule refuses (ADR 0109; PR #494 safety LOW-4: a refusal was only
    logged). The registry is read with the engine's own rule (`ModelRegistry.serving_refusal`), so there is no second
    copy of the state to go stale. A refused champion fails: the engine leaves it out at its next model reload and the
    agent trades no model (its open trades keep their broker stops and exit policy). A refused challenger warns: it
    never shadow-trades. Nothing is created: no registry, nothing to check."""
    if ctx.settings is None:
        return _skipped("model_serving", "settings unreadable")
    root = Path(ctx.settings.research.models_dir)
    if not (root / "registry.json").exists():
        return Check(name="model_serving", status="ok", reason="no model registry yet")
    from goldbot.research.model_registry import ModelRegistry
    try:
        reg = ModelRegistry(root)
    except (ValueError, OSError) as exc:
        return Check(name="model_serving", status="fail", reason=f"model registry unreadable: {exc}"[:300])
    live = [e for e in reg.entries if e.status in ("champion", "challenger")]
    refused = {e.version: (e, why) for e in live if (why := reg.serving_refusal(e)) is not None}
    champs = [f"{e.agent_id} ({why})" for e, why in refused.values() if e.status == "champion"]
    if champs:
        return Check(name="model_serving", status="fail",
                     reason=(f"champion refused for serving, agent trades no model: {'; '.join(champs)}")[:600])
    if refused:
        return Check(name="model_serving", status="warn",
                     reason=(f"challenger(s) refused for serving (no shadow trading): {', '.join(sorted(refused))}")
                     [:600])
    return Check(name="model_serving", status="ok", reason=f"{len(live)} champion(s)/challenger(s) servable")


@register_check("global", block=BLOCK_TAIL, pos=40)
def check_feature_versions(ctx: HealthContext) -> Check:
    """Active models per feature version: champions, challengers and previous champions (the model_watch rollback
    target, which may become champion again). Each version is current (the default set, or the default set plus the
    macro drivers), legacy (rebuilt by goldbot/features/legacy.py) or cannot be rebuilt (never scored: warns).
    goldbot/features/legacy.py can be deleted once no legacy count remains. The registry file is read, never created."""
    if ctx.settings is None:
        return _skipped("feature_versions", "settings unreadable")
    f = Path(ctx.settings.research.models_dir) / "registry.json"
    if not f.exists():
        return Check(name="feature_versions", status="ok", reason="no model registry yet")
    try:
        rows = [r for r in (_read_json(f) or []) if r.get("status") in ("champion", "challenger", "previous")]
    except (ValueError, OSError, AttributeError) as exc:
        return Check(name="feature_versions", status="warn", reason=f"model registry unreadable: {exc}"[:300])
    from goldbot.features.registry import feature_version, versions_for
    from goldbot.research.pipeline import DEFAULT_FEATURE_NAMES, MACRO_FEATURE_NAMES
    sets = [list(DEFAULT_FEATURE_NAMES), [*DEFAULT_FEATURE_NAMES, *MACRO_FEATURE_NAMES]]
    current = {feature_version(names) for names in sets}
    counts: dict[str, int] = {}
    for r in rows:
        counts[str(r.get("feature_version") or "")] = counts.get(str(r.get("feature_version") or ""), 0) + 1
    parts, status = [], "ok"
    for fv, n in sorted(counts.items()):
        if fv in current:
            kind = "current"
        elif fv == "":
            kind = "unversioned"
        elif any(versions_for(names, fv) is not None for names in sets):
            kind = "legacy"
        else:
            kind, status = "cannot be rebuilt: not scored", "warn"
        parts.append(f"{fv or '-'} ({kind}) {n}")
    return Check(name="feature_versions", status=cast(Status, status),
                 reason="active models by feature version: " + ("; ".join(parts) or "none"))


NEWS_SCORING_WINDOW = pd.Timedelta(hours=24)   # R144: arrivals with no score in this long = a blind shock blackout


def _news_scoring_blind(ctx: HealthContext) -> str | None:
    """R144: prefiltered headlines arrived in the last NEWS_SCORING_WINDOW but none was scored (by any scorer) in it,
    with at least that long on record: the shock blackout is blind. None when fine or not judged (no record yet)."""
    f = ctx.state_dir / "news_scoring.json"
    if not f.exists():
        return None
    try:
        rec: dict[str, Any] = _read_json(f)
    except (ValueError, OSError) as exc:
        return f"news_scoring.json unreadable: {exc}"

    def at(key: str) -> pd.Timestamp | None:
        return pd.Timestamp(rec[key]) if rec.get(key) else None
    if err := (rec.get("last_poll") or {}).get("rules_error"):     # review MEDIUM: the first error, not after 24 h
        return f"rules-v1 scorer error on the last poll ({err}): rule shocks cannot black out entries"
    since, arrived, scored = at("since_utc"), at("last_prefiltered_utc"), at("last_scored_utc")
    if since is None or ctx.now - since < NEWS_SCORING_WINDOW:
        return None
    if arrived is None or ctx.now - arrived > NEWS_SCORING_WINDOW:
        return None
    if scored is not None and ctx.now - scored <= NEWS_SCORING_WINDOW:
        return None
    last = f"last scored {_age((ctx.now - scored).total_seconds())} ago" if scored is not None else "none ever scored"
    return (f"0 headlines scored in 24 h while headlines arrive ({last}): the news-shock blackout is blind; "
            f"last poll {rec.get('last_poll')}")


@register_check("global", block=BLOCK_TAIL, pos=91)
def check_news_blackout_cap(ctx: HealthContext) -> Check:
    """Safety review 2026-11-13: WARN (told at once, health.NOTIFY_ON_WARN) when today's rules-v1 shock blackout
    minutes (the collector's uncapped log in news_scoring.json) reach `news.rule_shock_cap_min_per_day`: later rule
    shocks today no longer block entries, so the owner should know the feed is reporting shock after shock."""
    cap = ctx.settings.news.rule_shock_cap_min_per_day if ctx.settings is not None else 120
    f = ctx.state_dir / "news_scoring.json"
    try:
        days = (_read_json(f).get("rule_blackout_min") or {}) if f.exists() else {}
    except (ValueError, OSError):
        days = {}                                         # unreadable: check_news reports it
    today = float(days.get(f"{ctx.now:%Y-%m-%d}", 0.0))
    if cap > 0 and today >= cap:
        return Check(name="news_blackout_cap", status="warn",
                     reason=f"rule-shock blackout reached its daily cap ({today:.0f} >= {cap} min today): later rule "
                            f"shocks today do not block entries; LLM shocks and the calendar still do")
    return Check(name="news_blackout_cap", status="ok", reason=f"rule-shock blackout {today:.0f} of {cap} min today")


@register_check("global", block=BLOCK_TAIL, pos=90)
def check_news(ctx: HealthContext) -> Check:
    if ctx.settings is not None and not ctx.settings.news.feeds:
        return Check(name="news", status="ok", reason="no feeds configured")
    f = ctx.state_dir / "news_feeds.json"
    if not f.exists():
        return Check(name="news", status="warn", reason="no news_feeds.json yet: news service not started")
    try:
        feeds: dict[str, dict[str, Any]] = _read_json(f)
    except (ValueError, OSError) as exc:
        return Check(name="news", status="fail", reason=f"news_feeds.json unreadable: {exc}")
    if not feeds:
        return Check(name="news", status="warn", reason="news_feeds.json lists no feeds")
    poll = ctx.settings.news.poll_seconds if ctx.settings is not None else 300
    last = max(pd.Timestamp(h["ts"]) for h in feeds.values() if h.get("ts")) if any(h.get("ts") for h in feeds.values()) else None
    age = (ctx.now - last).total_seconds() if last is not None else float("inf")
    bad = sorted(n for n, h in feeds.items() if not h.get("ok"))
    if age > NEWS_STALE_POLLS * poll:
        return Check(name="news", status="fail", reason=f"last poll {_age(age)} ago (> {NEWS_STALE_POLLS} polls): news service down")
    if len(bad) == len(feeds):
        return Check(name="news", status="fail", reason=f"all {len(feeds)} feeds failing: no shock blackout possible")
    if (blind := _news_scoring_blind(ctx)) is not None:
        return Check(name="news", status="fail", reason=blind)
    if bad:
        errs = "; ".join(f"{n}: {str(feeds[n].get('error', '?'))[:80]}" for n in bad)
        return Check(name="news", status="warn", reason=f"{len(bad)}/{len(feeds)} feeds failing ({errs})")
    return Check(name="news", status="ok", reason=f"{len(feeds)} feeds ok, last poll {_age(age)} ago")


# D12: the feed reconciliation check lives with the reconciliation (goldbot/data/crossfeed.py)
register_check("account", block=BLOCK_RECONCILIATION, pos=10)(check_reconciliation)
# BACKLOG 79: the broker tick record lives with the record (goldbot/data/ticks.py); WARN only, research data
register_check("account", block=BLOCK_RECONCILIATION, pos=20)(check_tick_record)
# ADR 0063: the observe-only live account's collector ("observe only, never trades"); WARN only
register_check("global", block=BLOCK_TAIL, pos=99, when=lambda ctx: bool(ctx.observe_lanes))(check_observe)


# ---- exploration learning (brain 2026-10-27: 0 of 349 candidates labelled for days while the job reported ok)
LEARNER_STALE_H = 26.0     # nightly_costs runs 23:10 on weekdays: a Sunday-evening close is labelled ~25 h later


def _has_aux(ctx: HealthContext) -> bool:
    return (ctx.state_dir / "aux.db").exists()


def _at(ns: int | None) -> str:
    return "never" if ns is None else f"{pd.Timestamp(int(ns), tz='UTC'):%Y-%m-%d %H:%M}"


def _growth_recorded(ctx: HealthContext) -> bool:
    from goldbot.ops.growth_report import recorded
    return _has_aux(ctx) and recorded(ctx.state_dir)


@register_check("global", block=BLOCK_TAIL, pos=96, when=_growth_recorded)
def check_growth_test(ctx: HealthContext) -> Check:
    """Growth sprint 2026-11-01 (docs/research/growth-sprint-2026-11-01.md section 3): this risk week's growth test on
    icm-demo, week-start equity, equity, multiple, GS1 against GS1C and the virtual ledgers (`ops.growth_report`).
    Reporting only: OK with the reading, WARN when a source is unreadable; no line until a GS1/GS1C order or
    candidate is recorded (`growth_report.recorded`)."""
    from goldbot.ops.growth_report import growth_test, lines
    g = growth_test(ctx.state_dir, now=ctx.now)
    if g is None:
        return Check(name="growth_test", status="ok", reason="no growth test recorded")
    return Check(name="growth_test", status="warn" if g.errors else "ok", reason="; ".join(lines(g)))


@register_check("global", block=BLOCK_TAIL, pos=97, when=lambda ctx: ctx.qualification is not None)
def check_qualification(ctx: HealthContext) -> Check:
    """Owner rule 2026-10-30 (ADR 0061): "every strategy should have been back tested and qualified before it is tested
    and learn from live trades that are taken on demo accounts". Per exploring account, the arms that may enter (the
    exempt controls and cost arms until a family qualifies) and the strategy arms refused as unqualified (a spec
    retirement aside). WARN when an exploring account has no arm that may enter (its demo learns nothing)."""
    assert ctx.qualification is not None
    view = ctx.qualification()
    parts, idle = [], []
    for account_id in sorted(view):
        running, refused = view[account_id]
        listed = f" ({', '.join(refused)})" if refused else ""
        parts.append(f"{account_id}: running {', '.join(running) or 'none'}; refused {len(refused)}{listed}")
        if not running:
            idle.append(account_id)
    if not parts:
        return Check(name="qualification", status="ok", reason="no exploring account")
    return Check(name="qualification", status="warn" if idle else "ok", reason="; ".join(parts))


@register_check("global", block=BLOCK_TAIL, pos=95, when=_has_aux)
def check_exploration_learning(ctx: HealthContext) -> Check:
    """Is the system learning: per broker, every exploration trade that closed more than LEARNER_STALE_H ago must be
    followed by at least one label (exploration_obs.labelled_ns) and one bandit weights run
    (exploration_broker_weights.run_ns) of that broker; FAIL otherwise (the nightly learner, goldbot/ops/jobs.py
    exploration_learn, is not labelling or not writing weights). aux.db is opened read-only, never migrated."""
    import sqlite3
    name = "exploration_learning"
    due_ns = int((ctx.now - pd.Timedelta(hours=LEARNER_STALE_H)).value)
    day_ns = int((ctx.now - pd.Timedelta(hours=24)).value)
    if not _has_aux(ctx):
        return Check(name=name, status="ok", reason="no aux.db yet")
    try:
        con = sqlite3.connect(f"file:{ctx.state_dir / 'aux.db'}?mode=ro", uri=True, timeout=5)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"exploration_obs", "exploration_broker_weights"} <= tables:
                return Check(name=name, status="ok", reason="no exploration tables yet")
            closed = dict(con.execute(
                "SELECT broker, MAX(exit_ns) FROM exploration_obs WHERE taken = 1 AND exit_ns IS NOT NULL "
                "AND exit_ns <= ? AND quarantine IS NULL AND broker IS NOT NULL GROUP BY broker", (due_ns,)).fetchall())
            labelled = dict(con.execute("SELECT broker, MAX(labelled_ns) FROM exploration_obs "
                                        "WHERE broker IS NOT NULL GROUP BY broker").fetchall())
            n_day = dict(con.execute("SELECT broker, COUNT(*) FROM exploration_obs WHERE labelled_ns >= ? "
                                     "AND broker IS NOT NULL GROUP BY broker", (day_ns,)).fetchall())
            runs = dict(con.execute("SELECT broker, MAX(run_ns) FROM exploration_broker_weights "
                                    "GROUP BY broker").fetchall())
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=name, status="warn", reason=f"aux.db unreadable: {type(exc).__name__}")
    if not closed:
        return Check(name=name, status="ok", reason=f"no exploration trade closed more than {LEARNER_STALE_H:.0f} h ago")
    bad, good = [], []
    for broker, last_exit in sorted(closed.items()):
        lab, run = labelled.get(broker), runs.get(broker)
        miss = [what for what, ns in (("nothing labelled", lab), ("no weights run", run))
                if ns is None or int(ns) < int(last_exit)]
        if miss:
            bad.append(f"{broker}: {' and '.join(miss)} since a trade closed {_at(last_exit)} (last label {_at(lab)}, "
                       f"last weights {_at(run)})")
        else:
            good.append(f"{broker}: {n_day.get(broker, 0)} labelled in 24 h, weights {_at(run)}")
    if bad:
        return Check(name=name, status="fail", reason="exploration learner stalled: " + "; ".join(bad)
                     + " (nightly_costs -> exploration_learn)")
    return Check(name=name, status="ok", reason="; ".join(good))


UNVERIFIED_NIGHTS = 2           # F7 (reviews of 611d5adb): a discovered arm unverified this many nights running is told


@register_check("global", block=BLOCK_TAIL, pos=94, when=_has_aux)
def check_discovered_arm_reads(ctx: HealthContext) -> Check:
    """A discovered learning arm whose nightly lifecycle read was `unverified` (research/arm_integrity.py: the night
    did not see its whole journal, a capable engine or every account's minutes) on its last UNVERIFIED_NIGHTS reads
    WARNs, told to the owner (NOTIFY_ON_WARN): such an arm is never read as evidence, only its kill rules act. Only
    arms read on the latest lifecycle night count, and not one whose latest read retired it (K2: an arm no longer
    read never warns for ever). aux.db is opened read-only, never migrated."""
    import json
    import sqlite3
    name = "discovered_arm_reads"
    if not _has_aux(ctx):
        return Check(name=name, status="ok", reason="no aux.db yet")
    try:
        con = sqlite3.connect(f"file:{ctx.state_dir / 'aux.db'}?mode=ro", uri=True, timeout=5)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "arm_lifecycle_reads" not in tables:
                return Check(name=name, status="ok", reason="no lifecycle reads yet")
            rows = con.execute("SELECT broker, arm_id, day, body FROM arm_lifecycle_reads "
                               "ORDER BY broker, arm_id, day DESC").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=name, status="warn", reason=f"aux.db unreadable: {type(exc).__name__}")
    last: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    for broker, arm_id, day, body in rows:
        got = last.setdefault((str(broker), str(arm_id)), [])
        if len(got) < UNVERIFIED_NIGHTS:
            try:
                got.append((str(day), json.loads(body)))
            except ValueError:
                got.append((str(day), {"discovered": True, "unverified": True, "reason": "unreadable read row"}))
    latest = max((str(r[2]) for r in rows), default="")
    bad = [f"{b}:{a} since {nights[-1][0]} ({nights[0][1].get('reason', '')})" for (b, a), nights in sorted(last.items())
           if len(nights) == UNVERIFIED_NIGHTS and nights[0][0] == latest and nights[0][1].get("decision") != "RETIRE"
           and all(n.get("discovered") and n.get("unverified") for _, n in nights)]
    if bad:
        return Check(name=name, status="warn", reason=f"discovered arm unverified {UNVERIFIED_NIGHTS} nights running, "
                     "never evidence (check the hosts' decisions, dq_events and minutes reach the brain store): "
                     + "; ".join(bad))
    return Check(name=name, status="ok", reason="every discovered arm read verified on its last nights")


# ---- research bars freshness (2026-12-02: the store's Dukascopy 1m ended 2026-11-06 for 26 days, the research
# bars_path 2026-10-18, and no line said so). The weekly pull (scripts/dukascopy_pull.py, unit
# goldbot-dukascopy-pull.timer, Saturday 04:20 UTC) delivers into the inbox and the bars_path folder, the Saturday
# 06:00 retrain loads the inbox: a healthy week peaks at about 7 d 8 h, so 8.5 d means one week was missed. Each
# full-day closure weekday in the window (25 Dec, 1 Jan, Good Friday) adds a day (code review LOW 4 of afda82e0:
# Christmas 2026 and New Year 2027 are Fridays, and the 24 Dec early close is 8 d 12 h old before the 2 Jan load).
BARS_DUKASCOPY_WARN_DAYS = 8.5
BARS_DUKASCOPY_REMEDY = ("RUNBOOK 'Weekly Dukascopy pull': systemctl status goldbot-dukascopy-pull.timer, journalctl -u "
                         "goldbot-dukascopy-pull")
BARS_DUKASCOPY_RULING = ("no kept consumer needs bars after 2026-12-01 before 2027-01-15 (docs/research/"
                         "ruling-2026-12-18-bars-and-twin-parity.md A1)")
PROBE_FILE = Path("_work") / "dukascopy_pull" / "last_probe.json"    # written by scripts/dukascopy_pull.py
_RESEARCH_BARS: dict[tuple[str, float], pd.Timestamp | None] = {}    # (file, mtime) -> its newest ts_utc


def _newest_research_bar(path: Path) -> tuple[pd.Timestamp | None, str]:
    """(newest ts_utc, the file read) of a research bars path: a parquet file, or a folder of per-year files (the
    highest year's file is read). One column, cached by the file's mtime."""
    import re
    f = path
    if path.is_dir():
        years = [(int(m.group(1)), q) for q in path.glob("*.parquet") if (m := re.search(r"_(\d{4})\.parquet$", q.name))]
        if not years:
            return None, str(path)
        f = max(years)[1]
    if not f.is_file():
        return None, str(f)
    key = (str(f), f.stat().st_mtime)
    if key not in _RESEARCH_BARS:
        ts = pd.read_parquet(f, columns=["ts_utc"])["ts_utc"]
        _RESEARCH_BARS[key] = pd.Timestamp(pd.to_datetime(ts, utc=True).max()) if len(ts) else None
    return _RESEARCH_BARS[key], str(f)


def _last_probe(root: Path) -> str:
    """What the weekly pull's last one-file probe of the free datafeed got (PROBE_FILE under the store root)."""
    try:
        rec = _read_json(root / PROBE_FILE)
        asked, refused = str(rec["asked_utc"])[:16], str(rec["refused"])
    except (OSError, ValueError, KeyError, TypeError):
        return "no weekly probe result recorded"
    return f"weekly probe {asked} UTC: " + (f"refused ({refused.split(' for http')[0][:120]})" if refused else "served")


def _good_friday(year: int) -> tuple[int, int]:
    """(month, day) of Good Friday (Western; the anonymous Gregorian Easter algorithm, as scripts/check_coverage.py)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = (h + m - 7 * n + 114) // 31, (h + m - 7 * n + 114) % 31 + 1
    friday = pd.Timestamp(year, month, day) - pd.Timedelta(days=2)
    return friday.month, friday.day


def _closure_days(start: pd.Timestamp, end: pd.Timestamp) -> int:
    """Weekdays in (start, end] that are full-day gold closures: 25 Dec, 1 Jan and Good Friday."""
    days = pd.date_range(start.normalize() + pd.Timedelta(days=1), end.normalize(), freq="D")
    return sum(1 for d in days if d.weekday() < 5
               and (d.month, d.day) in ((12, 25), (1, 1), _good_friday(d.year)))


def _bars_too_old(last: pd.Timestamp, now: pd.Timestamp) -> tuple[float, float]:
    """(age in days, the limit for this window)."""
    return (now - last).total_seconds() / 86400, BARS_DUKASCOPY_WARN_DAYS + _closure_days(last, now)


@register_check("global", block=BLOCK_TAIL, pos=12)
def check_bars_dukascopy(ctx: HealthContext) -> Check | None:
    """bars:dukascopy. WARN when the newest Dukascopy 1m bar in the store (bars_1m, source dukascopy), or in the
    research bars path (settings research.discovery.bars_path, when set), is more than BARS_DUKASCOPY_WARN_DAYS old;
    never FAIL (nothing trades on these bars), with the weekly pull's last probe of the free datafeed and the ruling
    that no kept consumer waits for them (DUKASCOPY-S3-SOURCE). None where the
    store keeps no Dukascopy bars and the inbox is empty (a dev tree, CI)."""
    from goldbot.data.release import BAR_FILE_GLOB, LOCAL_BARS_INBOX, newest_bar_utc
    if ctx.settings is None:
        return None
    root = Path(ctx.settings.data_root)
    name = "bars:dukascopy"
    try:
        last = newest_bar_utc(root)
    except (OSError, ValueError) as exc:
        return Check(name=name, status="warn", reason=f"store bars unreadable: {type(exc).__name__}: {exc}"[:400])
    if last is None:
        inbox = root / LOCAL_BARS_INBOX
        if inbox.is_dir() and any(inbox.glob(BAR_FILE_GLOB)):
            return Check(name=name, status="warn", reason=(
                "no Dukascopy 1m bars in the store though the inbox holds yearly files: the Saturday load has not run "
                "or failed (job saturday_retrain, bars_synced)"))
        return None
    warns: list[str] = []
    days, limit = _bars_too_old(last, ctx.now)
    parts = [f"store {days:.1f} d (last bar {last:%Y-%m-%d %H:%M} UTC)"]
    if days > limit:
        warns.append(parts[0])
    bp = ctx.settings.research.discovery.bars_path
    if bp:
        try:
            rlast, rfile = _newest_research_bar(Path(bp).expanduser())
        except (OSError, ValueError) as exc:
            rlast, rfile = None, f"{bp} ({type(exc).__name__})"
        if rlast is None:
            warns.append(f"research.discovery.bars_path {rfile} has no readable bars")
        else:
            rdays, rlimit = _bars_too_old(rlast, ctx.now)
            parts.append(f"research bars {rdays:.1f} d")
            if rdays > rlimit:
                warns.append(f"research.discovery.bars_path {rfile} {rdays:.1f} d (last bar {rlast:%Y-%m-%d %H:%M} UTC)")
    if warns:
        return Check(name=name, status="warn", reason=(
            f"Dukascopy 1m bars older than {BARS_DUKASCOPY_WARN_DAYS:g} d (plus closure days): {'; '.join(warns)}; "
            f"{_last_probe(root)}; {BARS_DUKASCOPY_RULING}; {BARS_DUKASCOPY_REMEDY}")[:900])
    return Check(name=name, status="ok", reason="; ".join(parts))
