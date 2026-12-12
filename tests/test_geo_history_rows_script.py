"""scripts/research/geo_history_rows.py: the builder of the geo-v1 history rows the one history read books
(docs/research/prereg-2026-12-11-geo-v1.md sections 1, 3, 5). The pinned sr-v4 history rows (the sr-v4 loader: pinned
sha256, parity mask at both brokers, vol-match acceptance, r11 tier drop) labelled under G0..G7 with W2 bps costs.
Synthetic store and bars only: no history file is read here."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.holdout_guard import HoldoutSealed
from goldbot.research import geo_labels as GL
from goldbot.research import geo_loop as gl
from goldbot.research import geo_train as GT
from goldbot.research import geo_v1 as G
from goldbot.research import history_replay as H
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr
from goldbot.research import windows as WN

_spec = importlib.util.spec_from_file_location("geo_history_rows", Path(__file__).resolve().parents[1] / "scripts"
                                               / "research" / "geo_history_rows.py")
assert _spec is not None and _spec.loader is not None
builder = importlib.util.module_from_spec(_spec)
sys.modules["geo_history_rows"] = builder              # pydantic resolves the Inputs annotations in its module
_spec.loader.exec_module(builder)

_runner_spec = importlib.util.spec_from_file_location("geo_v1_train", Path(__file__).resolve().parents[1] / "scripts"
                                                      / "research" / "geo_v1_train.py")
assert _runner_spec is not None and _runner_spec.loader is not None
runner = importlib.util.module_from_spec(_runner_spec)
_runner_spec.loader.exec_module(runner)

FV = "fv-geo-test"
ENTRY = 1500.0
HOLD_S = 3600
ARMS = ("Z9D", "S1A")
PER_YEAR = {2012: 12, 2013: 12, 2014: 64, 2015: 64, 2016: 64, 2017: 64}


def _decisions() -> pd.DatetimeIndex:
    """Distinct weekday decisions, one a day at 10:05 UTC (distinct event keys), PER_YEAR of them per year."""
    out: list[pd.Timestamp] = []
    for year, n in PER_YEAR.items():
        days = pd.bdate_range(f"{year}-02-02", periods=n, tz="UTC")
        out.extend(d + pd.Timedelta(hours=10, minutes=5) for d in days)
    return pd.DatetimeIndex(out)


def _bars(dec: pd.DatetimeIndex, seed: int = 0) -> pd.DataFrame:
    """1m bid/ask bars from 30 minutes before to 2 hours after every decision (a random walk around ENTRY)."""
    rng = np.random.default_rng(seed)
    frames = []
    for d in dec:
        ts = pd.date_range(d - pd.Timedelta(minutes=30), d + pd.Timedelta(hours=2), freq="1min")
        c = ENTRY + np.cumsum(rng.normal(0, 0.4, len(ts)))
        o = np.r_[ENTRY, c[:-1]]
        hi, lo = np.maximum(o, c) + 0.1, np.minimum(o, c) - 0.1
        f = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
        for k, v in (("open", o), ("high", hi), ("low", lo), ("close", c)):
            f[f"bid_{k}"], f[f"ask_{k}"] = v - 0.05, v + 0.05
        frames.append(f)
    return pd.concat(frames, ignore_index=True).drop_duplicates("ts_utc").sort_values("ts_utc").reset_index(drop=True)


def _rows(dec: pd.DatetimeIndex, seed: int = 1) -> pd.DataFrame:
    """sr-v4 history rows in history_replay_rows' shape (ROW_COLS, the r2 label columns, the engine features)."""
    rng = np.random.default_rng(seed)
    n = len(dec)
    arm = [ARMS[i % len(ARMS)] for i in range(n)]
    side = rng.choice([-1.0, 1.0], n)
    rows = pd.DataFrame({"candidate_id": [f"{a}:5m:{d.value}:{int(s)}" for a, d, s in zip(arm, dec, side, strict=True)],
                         "arm": arm, "tf": "5m", "native": True, "side": side, "decision_utc": dec,
                         "session_day": H.session_day(dec).astype(str), "stop_dist": 2.0, "target_dist": 3.0,
                         "max_hold_s": float(HOLD_S), "vol_k": 0.25,
                         "horizon_end_utc": dec + sr.MAX_SEND_DELAY + pd.Timedelta(seconds=HOLD_S),
                         "label_exit_utc": dec + pd.Timedelta(minutes=20), "label_sim_r": rng.normal(size=n),
                         "label_mid_r": rng.normal(size=n), "label_barrier": "time",
                         "entry_price": ENTRY + 0.3 * side, "exit_price": ENTRY, "entry_charge_usd": 0.03,
                         "exit_charge_usd": 0.0, "swap_usd": 0.0, "spread_paid_usd": 0.0, "stop_overshoot_usd": 0.0,
                         "dtb3_pct": 0.1, "spread_dec_usd": 0.1 + 0.02 * (np.arange(n) % 5),
                         "price_dec": ENTRY, "cost_model_version": HR.COST_MODEL_VERSION,
                         "available_utc_max": dec, "memory_from_utc": dec - pd.Timedelta(days=90),
                         "memory_minutes": 90_000})
    for c in sr.FEATURES:
        rows[c] = rng.normal(size=n)
    rows["atr14_pct"] = 1.5 / ENTRY                                   # ATR 1.5 in price: G1-G4 feasible under d0 2.0
    return rows


def _store(tmp: Path, rows: pd.DataFrame | None = None, *, raw: bool = False,
           fail: dict[str, set[str]] | None = None) -> tuple[Path, str]:
    """The pinned store (rows_native.parquet + manifest, parity and volmatch records) and its sha256. `raw` writes the
    parquet and manifest by hand (a store that bypassed `write_rows`' seal, to test the builder's own guard). `fail`:
    the columns failing parity at both brokers per tf (every other column of every tf of the rows passes)."""
    r = _rows(_decisions()) if rows is None else rows
    d = tmp / "rows"
    if raw:
        d.mkdir(parents=True, exist_ok=True)
        r.to_parquet(d / "rows_native.parquet", index=False)
        sha = hashlib.sha256((d / "rows_native.parquet").read_bytes()).hexdigest()
        (d / "rows_native.json").write_text(json.dumps({"sha256": sha, "feature_version": FV, "replay_version": "r2",
                                                        "cost_model": HR.COST_MODEL_VERSION + ":test"}))
    else:
        HR.write_rows(r, d, name="rows_native", meta={"feature_version": FV, "cost_model": HR.COST_MODEL_VERSION + ":t"})
        sha = json.loads((d / "rows_native.json").read_text())["sha256"]
    rep = {"spec": HR.PARITY_SPEC, "feature_version": FV,
           "brokers": {b: {tf: {c: {"pass": c not in (fail or {}).get(tf, set()), "why": "test"} for c in sr.FEATURES}
                           for tf in sorted(r["tf"].astype(str).unique())} for b in HR.PARITY_BROKERS}}
    (d / "parity.json").write_text(json.dumps(rep))
    (d / "volmatch.json").write_text(json.dumps({"arms": {a: {"pass": True} for a in HR.CARD_C}}))
    return d, sha


def _inputs(d: Path, sha: str, **over: Any) -> Any:
    kw: dict[str, Any] = {"rows_dir": d, "expected_sha": sha, "parity": d / "parity.json",
                          "volmatch": d / "volmatch.json", "tiers": {}}
    return builder.Inputs(**{**kw, **over})


def _built(tmp: Path) -> pd.DataFrame:
    d, sha = _store(tmp)
    rows = builder.load(_inputs(d, sha))
    return builder.label(rows, _bars(_decisions()))


def test_the_rows_round_trip_into_the_runners_dry_run_and_the_loops_history_frame(tmp_path: Path) -> None:
    """The written parquet is what `geo_v1_train.py` plans on (dry run: K row with both shas, learn only) and what the
    nightly loop re-reads (`geo_jobs.history_frame` on the booking's path and sha), and geo_v1 builds its design,
    feasibility and the gate's event and day keys from it."""
    from goldbot.ops import geo_jobs
    rows = _built(tmp_path)
    out = tmp_path / "out" / "geo-history.parquet"
    sha = builder.write(rows, out, manifest={"tiers_sha256": "t" * 64})
    assert sha == hashlib.sha256(out.read_bytes()).hexdigest()
    back = pd.read_parquet(out)
    for col in (*GL.NET_COLS, "mfe_r", "mae_r", "g0_exit", "arm", "tf", "side", "decision_utc", "horizon_end_utc",
                "label_exit_utc", "session_day", "candidate_id", "entry_price", "stop_dist", "target_dist",
                GL.ATR_COL, "usable", *G.market_columns(back)):
        assert col in back.columns, col
    assert np.isfinite(back["net_G0"].to_numpy(dtype=float)).all()
    X = G.design(back, G.market_columns(back))
    assert len(X) == len(back) * G.N_TPL and len(X.columns) <= 40
    assert G.feasible(back)[:, 1:5].all()                                  # 1.0 x ATR 1.5 <= d0 2.0
    assert len(G._event_key(back)) == len(back) and len(G._day(back)) == len(back)

    man = json.loads(Path(str(out) + ".json").read_text())
    assert man["market"] == list(G.market_columns(back)) and man["market_sha256"] == runner.market_sha(back)
    reg = tmp_path / "registry.jsonl"
    reg.write_text(json.dumps({"trial": 950, "ts": "2026-12-12T00:00:00Z", "config_hash": "kk", "status": "booked",
                               "config": {"spec": "geo-v1", "spec_sha": G.spec_sha(G.SPEC),
                                          "loop_sha": gl.loop_sha(),
                                          **{f: man[f] for f in runner.PROVENANCE[1:]}, "rows_sha256": sha}}) + "\n")
    assert runner.main(["--rows", str(out), "--registry", str(reg)]) == 0
    p = runner.plan(out, reg, tmp_path / WN.READS_LEDGER)
    assert p["rows_sha256"] == sha and p["n_rows"] == len(back)
    k = GT.Booked(trial={}, k_refs="950", spec_sha="s", loop_sha="l", read_key=p["read_key"],
                  booking={"rows": str(out), "rows_sha256": sha})
    got = geo_jobs.history_frame(k)
    assert got is not None
    frame, probe = got
    assert len(frame) == len(back) and {"family", "decided_ns"} <= set(frame.columns) and len(probe)


def test_the_output_is_deterministic(tmp_path: Path) -> None:
    """Built twice from the same inputs, the parquet bytes are the same (the sha the read is booked on)."""
    a = builder.write(_built(tmp_path / "a"), tmp_path / "a.parquet", manifest={})
    b = builder.write(_built(tmp_path / "b"), tmp_path / "b.parquet", manifest={})
    assert a == b


@pytest.mark.parametrize("when, error", [("2025-11-04 10:05", HoldoutSealed), ("2019-03-05 10:05", Exception),
                                         ("2008-03-05 10:05", Exception)])
def test_a_row_in_the_holdout_confirm_or_test_old_window_is_refused(tmp_path: Path, when: str, error: type) -> None:
    """The holdout guard first, then the confirm window and test_old (`geo_v1.refuse_sealed`, `assert_sealed`):
    the store is refused whole, nothing is built."""
    rows = _rows(_decisions())
    t = pd.Timestamp(when, tz="UTC")
    rows.loc[0, ["decision_utc", "available_utc_max"]] = t
    rows.loc[0, "horizon_end_utc"] = t + sr.MAX_SEND_DELAY + pd.Timedelta(seconds=HOLD_S)
    rows.loc[0, "label_exit_utc"] = t + pd.Timedelta(minutes=20)
    d, sha = _store(tmp_path, rows, raw=True)
    with pytest.raises(error):
        builder.load(_inputs(d, sha))
    with pytest.raises(error):
        builder.guard(rows)


def test_the_holdout_is_refused_in_the_dry_run_too(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(_decisions())
    t = pd.Timestamp("2026-01-06 10:05", tz="UTC")
    rows.loc[3, ["decision_utc", "available_utc_max"]] = t
    rows.loc[3, "horizon_end_utc"] = t + sr.MAX_SEND_DELAY + pd.Timedelta(seconds=HOLD_S)
    d, sha = _store(tmp_path, rows, raw=True)
    tiers = tmp_path / "tiers.csv"
    tiers.write_text("key,month,tier\n")
    assert builder.main(["--rows-dir", str(d), "--expected-sha", sha, "--tiers", str(tiers)]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_a_feature_available_after_its_decision_is_refused(tmp_path: Path) -> None:
    """No lookahead: every row's newest feature input (`available_utc_max`, the engine row's asof_join on
    available_utc) is at or before its decision; one minute later refuses the store."""
    rows = _rows(_decisions())
    late = pd.DatetimeIndex(rows["decision_utc"]) + pd.Timedelta(minutes=1)
    rows["available_utc_max"] = rows["available_utc_max"].where(rows.index != 5, late[5])
    d, sha = _store(tmp_path, rows)
    with pytest.raises(builder.LookAhead):
        builder.load(_inputs(d, sha))
    built = _built(tmp_path / "ok")
    assert (pd.to_datetime(built["available_utc_max"], utc=True)
            <= pd.to_datetime(built["decision_utc"], utc=True)).all()


def test_the_entry_is_the_w2_mid_open_and_the_r2_outcome_columns_are_dropped(tmp_path: Path) -> None:
    """W2 bps costs (card section 1): entry at the mid open of the 1m bar holding the decision (+ send delay), as
    the W2 replay reads it, so the half spread is not charged twice (once in an ask/bid r2 fill,
    again in RT_BP). The r2 outcome columns are not carried: only the G0..G7 labels are outcomes."""
    dec = _decisions()
    bars = _bars(dec)
    built = _built(tmp_path)
    i = np.searchsorted(bars["ts_utc"].to_numpy(), pd.DatetimeIndex(built["decision_utc"]).to_numpy(), side="left")
    mid_open = ((bars["bid_open"] + bars["ask_open"]) / 2).to_numpy()[i]
    assert np.allclose(built["entry_price"].to_numpy(dtype=float), mid_open)
    assert not set(builder.R2_OUTCOME_COLS) & set(built.columns)


def test_the_entry_is_the_mid_open_of_the_minute_holding_decision_plus_send_delay_and_never_falls_forward() -> None:
    """Quant ruling R1 (corrected, 2026-12-11): "the mid open of the 1m bar holding decision_utc + `arms.send_delay_s`
    (always the decision minute: delays are 0 or 3-7 s)". A 5m arm on a quarter-hour close has a delay of 3-7 s and
    still enters in the decision minute; a row whose minute has no bar is dropped, never filled at a later bar."""
    from goldbot.research.arms import send_delay_s
    dec = pd.DatetimeIndex(["2015-03-03 10:15", "2015-03-04 10:05", "2015-03-05 10:15"], tz="UTC")
    assert send_delay_s("Z9D", "5m", dec[0]) >= 3.0 and send_delay_s("Z9D", "5m", dec[1]) == 0.0
    bars = _bars(dec)
    bars = bars[bars["ts_utc"] != dec[2]].reset_index(drop=True)            # the third decision's minute is missing
    rows = pd.DataFrame({"arm": "Z9D", "tf": "5m", "decision_utc": dec,
                         "horizon_end_utc": dec + sr.MAX_SEND_DELAY + pd.Timedelta(seconds=HOLD_S)})
    got = builder.w2_entry(rows, bars)
    mid = ((bars["bid_open"] + bars["ask_open"]) / 2).to_numpy()
    at = {pd.Timestamp(t): float(m) for t, m in zip(bars["ts_utc"], mid, strict=True)}
    assert got[0] == at[dec[0]] and got[1] == at[dec[1]]
    assert np.isnan(got[2])                                                   # no fall-forward to the next minute


def test_a_column_failing_parity_at_any_card_timeframe_is_nan_on_every_history_row(tmp_path: Path) -> None:
    """Quant ruling R2 (2026-12-11): the parity masks are unioned across timeframes. A column passing at 1m and failing
    at 5m is NaN on the 1m rows too, so it is never chosen; no chosen market column is all NaN on any tf."""
    rows = _rows(_decisions())
    rows.loc[rows["arm"] == "S1A", ["arm", "tf"]] = ["Z2P", "1m"]
    d, sha = _store(tmp_path, rows, fail={"5m": {"bars_since_jump", "rsi14"}, "1m": {"adx14"}})
    got = builder.load(_inputs(d, sha))
    assert set(got["tf"]) == {"1m", "5m"}
    for c in ("bars_since_jump", "rsi14", "adx14"):
        assert got[c].isna().all(), c
    market = G.market_columns(got)
    assert not {"bars_since_jump", "rsi14", "adx14"} & set(market)
    assert got.attrs["masked_union"] == sorted({"bars_since_jump", "rsi14", "adx14", *HR.STRUCTURAL_NAN})
    for tf, part in got.groupby("tf"):
        assert part[list(market)].notna().any().all(), tf


REAL_ROWS = builder.DEFAULT_ROWS


@pytest.mark.skipif(not (REAL_ROWS / "rows_native.parquet").exists(), reason="the pinned sr-v4 rows are local only")
def test_at_the_pinned_rows_the_union_mask_leaves_27_columns_without_bars_since_jump() -> None:
    """At rows sha f025cff1 (the card's history rows): 27 market columns; bars_since_jump passes at 1m only."""
    got = builder.load(builder.Inputs(rows_dir=REAL_ROWS, expected_sha=builder.PINNED_SHA,
                                      parity=REAL_ROWS / "parity.json", volmatch=REAL_ROWS / "volmatch.json", tiers={}))
    market = G.market_columns(got)
    assert len(market) == 27 and "bars_since_jump" not in market
    for tf, part in got.groupby("tf"):
        assert part[list(market)].notna().any().all(), tf


def test_the_builder_is_label_blind_about_the_verdict() -> None:
    """It builds rows only: no Δ, gate, fit, decision or read is called or even named in its code (docstrings
    aside)."""
    import ast
    tree = ast.parse((Path(__file__).resolve().parents[1] / "scripts" / "research" / "geo_history_rows.py").read_text())
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    used |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    banned = {"history_read", "leak_suite", "gate", "_walk_forward", "fit", "decide", "choose", "info_delta",
              "per_event", "perm_expectation", "random_template", "record_read_once", "_day_block_lo"}
    assert not used & banned


def test_the_floors_are_the_cards_not_ready_floors(tmp_path: Path) -> None:
    """NOT_READY floors on the OOF years (card section 5): n >= 200 events, >= 20 days, coverage >= 0.80, every OOF
    year 2014-17 with >= 60 events. A year short refuses the write."""
    built = _built(tmp_path)
    f = builder.floors(built)
    assert f["ok"] and f["events_per_year"] == {"2014": 64, "2015": 64, "2016": 64, "2017": 64}
    short = built[~((pd.DatetimeIndex(built["decision_utc"]).year == 2016)
                    & (np.arange(len(built)) % 2 == 0))].reset_index(drop=True)
    f = builder.floors(short)
    assert not f["ok"] and any("2016" in w for w in f["why"])
    with pytest.raises(builder.FloorsNotMet):
        builder.write(short, tmp_path / "short.parquet", manifest={})
    assert not (tmp_path / "short.parquet").exists()


def test_out_inside_the_repository_is_refused(tmp_path: Path) -> None:
    """Market-derived rows never land in the (public) repo (ADR 0048)."""
    with pytest.raises(builder.Refused):
        builder.check_out(builder.ROOT / "state" / "geo" / "x.parquet")
    builder.check_out(tmp_path / "x.parquet")


def test_out_under_the_main_checkout_of_a_worktree_is_refused(tmp_path: Path) -> None:
    """Code review LOW H2: from a git worktree, the main checkout (the parent of `git rev-parse --git-common-dir`) is
    the repository too."""
    import subprocess
    common = subprocess.run(["git", "-C", str(builder.ROOT), "rev-parse", "--path-format=absolute",
                             "--git-common-dir"], capture_output=True, text=True, check=True).stdout.strip()
    main_root = Path(common).parent
    assert main_root in builder.repo_roots()
    with pytest.raises(builder.Refused):
        builder.check_out(main_root / "raw" / "geo-history.parquet")


def test_the_file_carries_no_pandas_metadata_and_the_manifest_names_the_pyarrow_version(tmp_path: Path) -> None:
    """Code review LOW H1: the pandas schema metadata (it names the pandas version) is stripped before the write; the
    footer's created_by names the pyarrow version, which the manifest records (same pyarrow, same bytes)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    out = tmp_path / "rows.parquet"
    builder.write(_built(tmp_path / "w"), out, manifest={})
    assert b"pandas" not in (pq.read_schema(out).metadata or {})
    assert json.loads((tmp_path / "rows.parquet.json").read_text())["pyarrow"] == pa.__version__
    back = pd.read_parquet(out)
    assert str(back["decision_utc"].dt.tz) == "UTC"


def test_the_dry_run_prints_counts_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d, sha = _store(tmp_path)
    tiers = tmp_path / "tiers.csv"
    tiers.write_text("key,month,tier\n")
    before = sorted(p.name for p in tmp_path.rglob("*"))
    assert builder.main(["--rows-dir", str(d), "--expected-sha", sha, "--tiers", str(tiers)]) == 0
    out = capsys.readouterr().out
    doc = json.loads(out[:out.rindex("}") + 1])
    assert doc["rows_per_year_arm"]["2014"] == {"S1A": 32, "Z9D": 32}
    assert doc["floors"]["events_per_year"]["2014"] == 64
    assert doc["floors"]["ok"] and "dry run" in out
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_the_runbook_copies_the_history_rows_through_a_private_mktemp_directory_never_tmp():
    """SRE re-verify S7 N2: the rows copy lands in a `mktemp -d` directory (0700) under the admin user's home and is
    installed from there, in one line; never the brain's shared /tmp. The build is the one accepted Mac step."""
    text = (Path(__file__).resolve().parents[1] / "docs" / "RUNBOOK.md").read_text()
    section = text[text.index("- geo-v1 history rows, the build"):text.index("4. The evaluator books K.")]
    assert "goldbot-brain:/tmp" not in section and " /tmp/history" not in section
    [line] = [ln for ln in section.splitlines() if "scp " in ln]
    assert "mktemp -d \"$HOME/" in line and "chmod 0700" in line and "staged-history" in line and "rm -rf" in line
    assert "one accepted Mac step" in " ".join(section.split()) and "local-only" in section
