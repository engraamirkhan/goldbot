"""geo-v1 history rows: the `--rows` parquet the one history read books (`scripts/research/geo_v1_train.py`;
docs/research/prereg-2026-12-11-geo-v1.md section 1: "Instrument, arms: XAUUSD, the 8 sr-v4 arms ... Timeframes: each
arm's own, as in the pinned sr-v4 history rows ... Labels: `geo_labels.template_labels`: net R of G0..G7 in R of the
arm's own stop d0, mfe_r, mae_r, W2 bps costs of the pinned history rows (vol-matched, ADR 0114) ... Learn window
2010-01..2017-12").

    python scripts/research/geo_history_rows.py                                  # dry run: counts and floors only
    python scripts/research/geo_history_rows.py --out ~/tmp/geo/history.parquet  # label, write, print the sha256

What it reuses, and what it adds:
- **Candidates and features** are the pinned sr-v4 history rows (`history_replay_rows.py native`, rev 6
  `rows_native.parquet` sha256 PINNED_SHA): every candidate of the eight card arms replayed on Dukascopy 1m at its own
  timeframe, each with the engine's feature row built point in time (`history_rows.engine_rows`: minutes joined on
  `available_utc`, `available_utc_max` <= the decision, tested upstream). They are read only through the sr-v4 path
  (`sr_v4.check_rows_provenance`, `history_rows.load_history_rows`: the pinned sha256, the parity mask at both brokers,
  the vol-match acceptance) and the r11 C/F/P tier drop (`sr_v4.drop_tiered`), so geo-v1 trains on exactly the rows
  sr-v4 admitted. Nothing here generates a candidate or a feature.
- **Labels** are `geo_labels.template_labels` (G0..G7, mfe_r, mae_r, g0_exit) on the learn 1m bars cut at the seal
  (`history_rows.label_bars`), with `SimCosts.w2()`. The entry is W2's (quant ruling R1, 2026-12-11): the mid
  open of the 1m bar holding decision_utc + `arms.send_delay_s` (always the decision minute), the row dropped
  when that minute has no bar (never entered later). The r2 `entry_price` of the pinned rows is an ask/bid fill:
  replayed on mid bars with RT_BP on top it would charge the half spread twice (0.14-0.24 R a candidate on the
  2015 rows), so only its per-arm offset is reported (`r2_entry_offset_r`). The r2 outcome columns
  (R2_OUTCOME_COLS) are dropped; `label_exit_utc` stays for the
  seal checks only.
- **Windows**: the holdout first (`holdout_guard.refuse`), then `geo_v1.refuse_sealed` (test_old, confirm 2018-01 up
  to the demo start, a learn horizon reaching 2018) and `history_rows.assert_sealed`, in the dry run as well; a row
  whose newest feature input is later than its decision is refused (`LookAhead`).
- **Floors**: the card's NOT_READY floors on the OOF years (section 5: n >= 200 events, >= 20 days, coverage >= 0.80,
  every OOF year 2014-17 with >= 60 events; events keyed as `geo_v1` keys them). `--out` refuses to write rows that
  miss them: a once-only read on such rows could only say NOT_READY.

Label-blind about the verdict: it counts rows, events, days and feature coverage and never reads a label value, so no
Δ, mean or bound exists here (the read is `geo_v1.history_read`, once, on the brain). Market-derived rows stay off the
repository (ADR 0048): `--out` inside it is refused. Nothing here books K or a read, or reaches an order.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.base import FrozenRecord  # noqa: E402
from goldbot.data import holdout_guard  # noqa: E402
from goldbot.data.timeutil import epoch_ns, utc_index  # noqa: E402
from goldbot.research import geo_labels as GL  # noqa: E402
from goldbot.research import geo_v1 as G  # noqa: E402
from goldbot.research import history_rows as HR  # noqa: E402
from goldbot.research import sr_v4 as V4  # noqa: E402
from goldbot.research.rl_sim import SimCosts  # noqa: E402

PINNED_SHA = "f025cff176c5193d1443bf33c2b90aee3a8058d491843845ae97ae824f1cf5c5"   # sr-v4 rev 6 rows_native.parquet
DEFAULT_ROWS = Path.home() / "tmp" / "hr-rows-1130"
TIERS_FILE = Path("tiers") / "tiers_served_r11-v2.1.csv"       # under the raw dir (sr-v4 card: pinned in source_precedence)
INSTRUMENT = "XAUUSD"
ENTRY_RULE = "w2-mid-open-v2: mid open of the 1m bar holding decision_utc + arms.send_delay_s"
R2_OUTCOME_COLS: tuple[str, ...] = ("label_sim_r", "label_mid_r", "label_barrier", "exit_price", "entry_charge_usd",
                                    "exit_charge_usd", "swap_usd", "spread_paid_usd", "stop_overshoot_usd")
LOADER_COLS: tuple[str, ...] = ("broker", "is_control")       # the sr-v4 loader's per-broker tags: not geo-v1's


class Refused(RuntimeError):
    """A precondition of the build does not hold; nothing was written."""


class LookAhead(Refused):
    """A row whose newest feature input became available after its decision."""


class FloorsNotMet(Refused):
    """The rows miss the card's NOT_READY floors: a read on them could only say NOT_READY."""


class Inputs(FrozenRecord):
    """The pinned sr-v4 store and the r11 tiers of the instrument ("YYYY-MM" -> tier)."""
    rows_dir: Path
    expected_sha: str
    parity: Path
    volmatch: Path
    tiers: dict[str, str]
    tiers_sha256: str | None = None


# ---------------------------------------------------------------------------------------------- guards
def guard(rows: pd.DataFrame) -> None:
    """The holdout first, then test_old, the confirm window and a horizon reaching 2018 (module docstring), then the
    point-in-time check of the features."""
    holdout_guard.refuse(rows, what="geo-v1 history rows", col="decision_utc")
    G.refuse_sealed(rows)
    HR.assert_sealed(rows)
    if "available_utc_max" not in rows.columns:
        raise LookAhead("geo-v1 history rows without available_utc_max: the features' availability cannot be checked")
    seen = utc_index(rows["available_utc_max"])
    late = np.asarray(seen > utc_index(rows["decision_utc"]))
    if late.any():
        raise LookAhead(f"geo-v1 history rows: {int(late.sum())} row(s) read a feature input available after the "
                        "decision: refused")


def repo_roots() -> tuple[Path, ...]:
    """This checkout and, from a git worktree, the main checkout (the parent of `git rev-parse --git-common-dir`; code
    review LOW H2). Without git, this checkout only."""
    import subprocess
    roots = [ROOT.resolve()]
    try:
        common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return tuple(roots)
    if common:
        main = Path(common).resolve().parent
        if main not in roots:
            roots.append(main)
    return tuple(roots)


def check_out(out: Path) -> None:
    """Refused inside the repository or its main checkout: market-derived rows are never committed (ADR 0048)."""
    p = Path(out).expanduser().resolve()
    if any(p.is_relative_to(r) for r in repo_roots()):
        raise Refused(f"--out {out} is inside the repository: write it under ~/tmp or the brain's state/geo/")


# ---------------------------------------------------------------------------------------------- rows
def load(inp: Inputs) -> pd.DataFrame:
    """The pinned sr-v4 rows of the eight card arms, parity-masked, vol-match accepted, tier-dropped, sealed, in the
    geo-v1 shape (`arm`, `usable`), sorted by decision and candidate id. attrs: masked columns per tf and their union,
    the vol-match refusals and the tier counts (in total and per year)."""
    meta = json.loads((inp.rows_dir / "rows_native.json").read_text())
    report = json.loads(inp.parity.read_text())
    V4.check_rows_provenance(meta, HR._sha256(inp.rows_dir / "rows_native.parquet"), report,
                             expected_sha=inp.expected_sha)
    rows = HR.load_history_rows(inp.rows_dir, broker=HR.PARITY_BROKERS[0], parity=inp.parity,
                                expected_sha={"rows_native": inp.expected_sha}, volmatch=inp.volmatch)
    attrs = {"masked": rows.attrs.get("masked", {}), "volmatch_refused": rows.attrs.get("volmatch_refused", [])}
    # quant ruling R2 (2026-12-11): "a column failing at any tf is NaN on every history row and so is never chosen"
    # (the loader masks per tf; the masks of every card timeframe in the rows are unioned here)
    union = sorted({c for cols in attrs["masked"].values() for c in cols})
    rows.loc[:, union] = np.nan
    guard(rows)
    before = _per_year(rows)
    rows, tier_counts = V4.drop_tiered(rows, inp.tiers)
    after = _per_year(rows)
    per_year = {y: {"rows": n, "kept": after.get(y, 0), "dropped": n - after.get(y, 0)} for y, n in before.items()}
    rows = (rows.rename(columns={"arm_id": "arm"}).drop(columns=[c for c in LOADER_COLS if c in rows.columns])
            .assign(usable=True).sort_values(["decision_utc", "candidate_id"], kind="stable").reset_index(drop=True))
    rows.attrs = {"masked": attrs["masked"], "masked_union": union, "volmatch_refused": attrs["volmatch_refused"],
                  "tiers": tier_counts, "tiers_per_year": per_year}
    return rows


def _per_year(rows: pd.DataFrame) -> dict[str, int]:
    years, n = np.unique(np.asarray(pd.DatetimeIndex(utc_index(rows["decision_utc"])).year), return_counts=True)
    return {str(y): int(k) for y, k in zip(years, n, strict=True)}


def market_tuple(rows: pd.DataFrame) -> tuple[tuple[str, ...], str]:
    """The market columns geo_v1 chooses on these rows (`geo_v1.market_columns`, label-blind) and the sha256 of their
    JSON list: what the K row config and the read's booking carry."""
    market = G.market_columns(rows)
    return market, hashlib.sha256(json.dumps(list(market)).encode()).hexdigest()


def w2_entry(rows: pd.DataFrame, bars: pd.DataFrame) -> np.ndarray:
    """Per row, the mid open of the 1m bar holding decision_utc + `arms.send_delay_s` (quant ruling R1, corrected
    2026-12-11: "always the decision minute: delays are 0 or 3-7 s"). NaN when that minute has no bar: the row is
    dropped and counted, never entered at a later bar."""
    from goldbot.research.arms import send_delay_s
    b = bars.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    ts = epoch_ns(utc_index(b["ts_utc"]))
    mid_open = (b["open"].to_numpy(dtype=float) if "open" in b.columns
                else (b["bid_open"].to_numpy(dtype=float) + b["ask_open"].to_numpy(dtype=float)) / 2)
    dec = utc_index(rows["decision_utc"])
    delay = [send_delay_s(str(a), str(t), d) for a, t, d in zip(rows["arm"], rows["tf"], dec, strict=True)]
    minute = pd.DatetimeIndex([d + pd.Timedelta(seconds=float(s)) for d, s in zip(dec, delay, strict=True)],
                              tz="UTC").floor("min")
    want = epoch_ns(minute)
    i = np.searchsorted(ts, want, side="left")
    ok = i < len(b)
    ok[ok] &= ts[i[ok]] == want[ok]
    out = np.full(len(rows), np.nan)
    out[ok] = mid_open[i[ok]]
    return out


def label(rows: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
    """`rows` labelled under G0..G7 at the W2 entry (module docstring), the unreplayed rows dropped (counted in attrs),
    the r2 outcome columns dropped. attrs also carry the mean (r2 entry - W2 entry) x side in R of d0 per arm: the half
    spread the r2 entry would have charged a second time (an entry price, never an outcome)."""
    guard(rows)
    b = HR.label_bars(bars)
    entry = w2_entry(rows, b)
    r2 = rows["entry_price"].to_numpy(dtype=float)
    offset = (r2 - entry) * rows["side"].to_numpy(dtype=float) / rows["stop_dist"].to_numpy(dtype=float)
    offset_r = {str(a): float(np.nanmean(offset[m])) for a in sorted(rows["arm"].astype(str).unique())
                if np.isfinite(offset[m := (rows["arm"].astype(str) == a).to_numpy()]).any()}
    ent = rows.drop(columns=[c for c in R2_OUTCOME_COLS if c in rows.columns]).assign(entry_price=entry)
    no_entry = ~np.isfinite(entry)
    ent = ent[~no_entry].reset_index(drop=True)
    labels = GL.template_labels(ent, b, costs=SimCosts.w2())
    out = pd.concat([ent, labels.drop(columns=["replayed"])], axis=1)[labels["replayed"].to_numpy(dtype=bool)]
    out = out.sort_values(["decision_utc", "candidate_id"], kind="stable").reset_index(drop=True)
    out.attrs = {**rows.attrs, "no_entry_bar": int(no_entry.sum()),
                 "not_replayed": int((~labels["replayed"].to_numpy(dtype=bool)).sum()),
                 "r2_entry_offset_r": offset_r}
    return out


# ---------------------------------------------------------------------------------------------- counts and floors
def counts(rows: pd.DataFrame) -> dict[str, dict[str, int]]:
    """Rows per year and arm (label-blind)."""
    year = np.asarray(pd.DatetimeIndex(utc_index(rows["decision_utc"])).year)
    arm = rows["arm"].astype(str).to_numpy()
    out: dict[str, dict[str, int]] = {}
    for y in sorted(set(year.tolist())):
        names, n = np.unique(arm[year == y], return_counts=True)
        out[str(y)] = {str(a): int(k) for a, k in zip(names, n, strict=True)}
    return out


def floors(rows: pd.DataFrame, spec: G.GeoSpec = G.SPEC) -> dict[str, Any]:
    """The card's NOT_READY floors (section 5) on the OOF years' rows (labelled ones when labels are present): events
    as `geo_v1` keys them, session days, coverage of the market columns chosen on all the rows, events per OOF year
    (a missing year counts 0). Reads no label value."""
    year = np.asarray(pd.DatetimeIndex(utc_index(rows["decision_utc"])).year)
    oof = np.isin(year, list(spec.oof_years))
    if GL.NET_COLS[0] in rows.columns:
        oof &= np.isfinite(rows[GL.NET_COLS[0]].to_numpy(dtype=float))
    o = rows[oof].reset_index(drop=True)
    key = G._event_key(o) if len(o) else np.array([], dtype=str)
    per_year = {str(y): int(len(set(key[year[oof] == y]))) for y in spec.oof_years}
    market = G.market_columns(rows, spec.n_market)
    coverage = float(G.coverage_share(o, market).mean()) if len(o) and market else 0.0
    n, days = int(len(set(key))), int(len(set(G._day(o)))) if len(o) else 0
    why = []
    if n < spec.n_min:
        why.append(f"events {n} < {spec.n_min}")
    if days < spec.days_min:
        why.append(f"days {days} < {spec.days_min}")
    if coverage < spec.coverage_min:
        why.append(f"coverage {coverage:.3f} < {spec.coverage_min}")
    why += [f"OOF year {y}: events {k} < {spec.n_year_min}" for y, k in per_year.items() if k < spec.n_year_min]
    return {"ok": not why, "why": why, "events": n, "days": days, "coverage": round(coverage, 4),
            "n_market": len(market), "events_per_year": per_year}


# ---------------------------------------------------------------------------------------------- write
def write(rows: pd.DataFrame, out: Path, *, manifest: Mapping[str, Any]) -> str:
    """`rows` to `out` (outside the repository, atomic, zstd, deterministic bytes) with `<out>.json` beside it: the
    sha256, the floors and `manifest`. Refused when sealed, look-ahead or under the floors. Returns the sha256."""
    out = Path(out).expanduser()
    check_out(out)
    guard(rows)
    f = floors(rows)
    if not f["ok"]:
        raise FloorsNotMet(f"geo-v1 history rows miss the card's NOT_READY floors: {'; '.join(f['why'])}: not written")
    rows = rows.sort_values(["decision_utc", "candidate_id"], kind="stable").reset_index(drop=True)
    rows.attrs = {}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + f".tmp{os.getpid()}")
    # code review LOW H1: no pandas schema metadata (it names the pandas version); the footer's created_by names the
    # pyarrow version, which no writer option sets, so the manifest records it: same pyarrow, same bytes
    table = pa.Table.from_pandas(rows, preserve_index=False).replace_schema_metadata(None)
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, out)
    sha = HR._sha256(out)
    doc = {**manifest, "file": out.name, "sha256": sha, "rows": len(rows), "floors": f, "rows_per_year_arm": counts(rows),
           "market": list(market_tuple(rows)[0]), "market_sha256": market_tuple(rows)[1],
           "entry_rule": ENTRY_RULE, "pyarrow": pa.__version__, "costs": "SimCosts.w2()", "templates": [t.name for t in GL.TEMPLATES]}
    out.with_name(out.name + ".json").write_text(json.dumps(doc, indent=1, sort_keys=True, default=str))
    return sha


# ---------------------------------------------------------------------------------------------- CLI
def _tiers(path: Path, instrument: str) -> tuple[dict[str, str], str]:
    from goldbot.research.feature_store import Tiers
    t = Tiers.from_csv(path)
    return dict(t.table.get(instrument, {})), t.sha256


def _bars_dir(arg: str | None) -> Path:
    return Path(arg or os.environ.get("GOLDBOT_RAW_BARS") or ROOT / "raw").expanduser()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows-dir", type=Path, default=DEFAULT_ROWS, help="the pinned sr-v4 rows build (rows_native)")
    ap.add_argument("--expected-sha", default=PINNED_SHA, help="rows_native.parquet sha256 (sr-v4 rev 6 by default)")
    ap.add_argument("--parity", type=Path, default=None, help="parity report (default <rows-dir>/parity.json)")
    ap.add_argument("--volmatch", type=Path, default=None, help="vol-match record (default <rows-dir>/volmatch.json)")
    ap.add_argument("--bars", default=None, help="Dukascopy 1m raw dir (default GOLDBOT_RAW_BARS or the repo's raw/)")
    ap.add_argument("--tiers", type=Path, default=None, help=f"r11 tiers csv (default <bars>/{TIERS_FILE})")
    ap.add_argument("--instrument", default=INSTRUMENT)
    ap.add_argument("--out", type=Path, default=None, help="label and write the parquet here (outside the repo); "
                    "default: dry run, counts only, nothing read beyond the rows or written")
    a = ap.parse_args(argv)
    rows_dir = a.rows_dir.expanduser()
    bars_dir = _bars_dir(a.bars)
    try:
        if a.out is not None:
            check_out(a.out)
        tiers, tiers_sha = _tiers(a.tiers or bars_dir / TIERS_FILE, a.instrument)
        inp = Inputs(rows_dir=rows_dir, expected_sha=a.expected_sha, parity=a.parity or rows_dir / "parity.json",
                     volmatch=a.volmatch or rows_dir / "volmatch.json", tiers=tiers, tiers_sha256=tiers_sha)
        rows = load(inp)
        doc: dict[str, Any] = {"rows_dir": str(rows_dir), "rows_sha256": inp.expected_sha, "tiers_sha256": tiers_sha,
                               "spec_sha": G.spec_sha(G.SPEC), "masked": rows.attrs["masked"],
                               "volmatch_refused": rows.attrs["volmatch_refused"], "tier_drop": rows.attrs["tiers"],
                               "candidates": len(rows), "rows_per_year_arm": counts(rows), "floors": floors(rows),
                               "masked_union": rows.attrs["masked_union"], "tier_drop_per_year": rows.attrs["tiers_per_year"],
                               "market": list(market_tuple(rows)[0]), "market_sha256": market_tuple(rows)[1]}
        if a.out is None:
            print(json.dumps(doc, indent=1, sort_keys=True, default=str))
            print("dry run: counts and floors of the candidate rows, nothing labelled or written (--out builds)")
            return 0
        from goldbot.research import windows as WN
        labelled = label(rows, WN.read_window_bars(bars_dir, WN.Window.LEARN, warmup_days=0))
        doc |= {k: labelled.attrs[k] for k in ("no_entry_bar", "not_replayed", "r2_entry_offset_r")}
        sha = write(labelled, a.out, manifest={k: v for k, v in doc.items() if k not in ("floors", "rows_per_year_arm")})
    except (Refused, V4.RowsRefused, HR.WindowBreach, holdout_guard.HoldoutSealed, ValueError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    written = json.loads(Path(str(a.out.expanduser()) + ".json").read_text())
    print(json.dumps({k: written[k] for k in ("rows", "floors", "rows_per_year_arm", "no_entry_bar", "not_replayed",
                                              "r2_entry_offset_r")}, indent=1, sort_keys=True))
    print(f"geo-v1 history rows: {a.out.expanduser().resolve()} sha256 {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
