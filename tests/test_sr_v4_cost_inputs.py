"""sr-v4 Phase B live cost-input writers (goldbot/ops/sr_v4_cost_inputs.py): append-only, idempotent, no torn rows,
refusals at write, DTB3 dating over a holiday weekend, serving params bit-equal to the fit record, health edges."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.ops import sr_v4_cost_inputs as C
from goldbot.research import sr_v4 as V4

BROKERS = ("icm", "vantage")
DAY = "2026-12-01"                                   # Tuesday; starts Mon 2026-11-30 22:00 UTC (EST)
IN_WINDOW = pd.Timestamp("2026-11-30 21:10", tz="UTC")
NS = 0.005005322401648812
ACCOUNTS = [SimpleNamespace(account_id="icm-probe", broker="icm", enabled=True),
            SimpleNamespace(account_id="icm-demo", broker="icm", enabled=True),
            SimpleNamespace(account_id="vantage-demo", broker="vantage", enabled=True)]                            # a fit record's night_share_v0 (bits checked, not tolerance)


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _rows(db: Database, table: str) -> list[tuple[Any, ...]]:
    with db.connection() as conn:
        C.ensure_tables(conn)
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3").fetchall()


def _slip(**kw: Any) -> tuple[list[tuple[Any, ...]], dict[str, str]]:
    legs = pd.DataFrame(columns=["client_order_id", "account_id", "broker", "leg", "ts_utc", "side", "level",
                                 "requested", "filled"])
    return C.slip_rows(legs, brokers=BROKERS, day=DAY, computed_utc=kw.pop("computed_utc", IN_WINDOW), min_fills=50,
                       prior_usd=0.15, **kw)


def test_session_days_and_write_window_follow_new_york_dst() -> None:
    assert C.next_session_day(IN_WINDOW) == DAY
    assert C.in_write_window(DAY, IN_WINDOW)
    fri = pd.Timestamp("2026-11-27 21:10", tz="UTC")
    assert C.next_session_day(fri) == "2026-11-30" and not C.in_write_window("2026-11-30", fri)
    assert C.in_write_window("2026-11-30", pd.Timestamp("2026-11-29 21:10", tz="UTC"))
    summer = pd.Timestamp("2026-07-01 20:10", tz="UTC")                  # EDT: the roll is 21:00 UTC
    assert C.session_start(C.next_session_day(summer)) == pd.Timestamp("2026-07-01 21:00", tz="UTC")
    assert C.in_write_window(C.next_session_day(summer), summer)


def test_run_twice_writes_no_duplicate_and_keeps_the_first_value(tmp_path: Path) -> None:
    db = _db(tmp_path)
    rows, refused = _slip()
    assert not refused
    first = C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, rows)
    assert first == len(rows) > 0
    later, _ = _slip(computed_utc=IN_WINDOW + pd.Timedelta(minutes=20))
    assert C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, later) == 0
    stored = _rows(db, C.SLIP_TABLE)
    assert len(stored) == len(rows)
    assert {r[5] for r in stored} == {int(IN_WINDOW.value)}          # first release kept, never overwritten
    per = [r for r in stored if r[2].endswith(":per_leg")]
    assert len(per) == 2 * 3 and all(r[3] == pytest.approx(0.15) for r in per)   # no fills: the prior


def test_append_only_triggers_refuse_update_and_delete(tmp_path: Path) -> None:
    db = _db(tmp_path)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, _slip()[0])
    with db.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(f"UPDATE {C.SLIP_TABLE} SET charge_usd = 0")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(f"DELETE FROM {C.SLIP_TABLE}")


def test_killed_transaction_leaves_no_row(tmp_path: Path) -> None:
    db = _db(tmp_path)
    rows, _ = _slip()

    def die(i: int) -> None:
        if i == 3:
            raise KeyboardInterrupt("killed mid-write")
    with pytest.raises(KeyboardInterrupt):
        C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, rows, on_row=die)
    assert _rows(db, C.SLIP_TABLE) == []


def test_computed_at_or_after_the_session_start_is_refused() -> None:
    with pytest.raises(C.Refused, match="not before the start"):
        _slip(computed_utc=pd.Timestamp("2026-11-30 22:00", tz="UTC"))


@pytest.mark.parametrize("bad", [math.nan, math.inf, -0.01, C.SLIP_CEILING_USD + 0.01])
def test_non_finite_or_out_of_range_slip_refused_per_broker(monkeypatch: pytest.MonkeyPatch, bad: float) -> None:
    from goldbot.research import sr_v4_live as L
    real = L.live_slip

    def poisoned(*a: Any, **kw: Any) -> Any:
        s = real(*a, **kw)
        s.charges["vantage"][DAY]["london:stop"] = bad
        return s
    monkeypatch.setattr(L, "live_slip", poisoned)
    rows, refused = _slip()
    assert set(refused) == {"vantage"}
    assert {r[0] for r in rows} == {"icm"}                       # the whole broker-day is withheld, never partial


def test_per_leg_rule_is_entry_plus_dearest_exit_over_two_floored() -> None:
    ch = {f"{s}:{leg}": 0.0 for s in ("asia", "london", "newyork") for leg in ("entry", "stop", "target", "time")}
    ch |= {"london:entry": 0.1, "london:stop": 0.5, "london:target": 0.2, "london:time": 0.15}
    fills = {"london:entry": 80, "london:stop": 60}
    out = C.per_leg_rows(ch, fills)
    assert out["london:per_leg"][0] == pytest.approx(0.3) and out["london:per_leg"][1] == 60
    assert out["asia:per_leg"][0] == C.SLIP_FLOOR_USD
    del ch["newyork:time"]
    with pytest.raises(C.Refused, match="missing"):
        C.per_leg_rows(ch, fills)


def test_holdout_legs_are_cut_before_any_cell() -> None:
    legs = pd.DataFrame({"client_order_id": ["a"], "account_id": ["icm-demo"], "broker": ["icm"], "leg": ["entry"],
                         "ts_utc": [pd.Timestamp("2026-03-02 10:00", tz="UTC")], "side": [1.0], "level": [2000.0],
                         "requested": [2000.0], "filled": [2003.0]})
    rows, _ = C.slip_rows(legs, brokers=("icm",), day=DAY, computed_utc=IN_WINDOW, min_fills=50, prior_usd=0.15)
    assert all(r[4] == 0 for r in rows)                       # the holdout fill is never counted
    clean, _ = _slip()
    assert {r[6] for r in rows} == {r[6] for r in clean if r[0] == "icm"}


def test_dtb3_refuses_non_finite_and_out_of_range_rows() -> None:
    obs = pd.DataFrame({"value_date": pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05",
                                                      "2026-09-30"]),
                        "value": [3.9, math.nan, -0.5, 25.0, 4.0]})
    rows, refused = C.dtb3_rows(obs, fetched_utc=pd.Timestamp("2026-11-30 21:10", tz="UTC"))
    assert refused == 3 and [r[1] for r in rows] == ["2026-11-02"]        # 09-30 is dated in the holdout: cut


def test_dtb3_over_the_thanksgiving_weekend_dates_and_staleness(tmp_path: Path) -> None:
    db = _db(tmp_path)
    obs = pd.DataFrame({"value_date": pd.to_datetime(["2026-11-24", "2026-11-25", "2026-11-27"]),
                        "value": [3.80, 3.81, 3.79]})                   # Thu 11-26 a holiday: no value
    fetched = pd.Timestamp("2026-11-24 12:00", tz="UTC")                # before every publication
    rows, _ = C.dtb3_rows(obs, fetched_utc=fetched)
    avail = {r[1]: pd.Timestamp(r[2], tz="UTC") for r in rows}
    assert avail["2026-11-25"] == pd.Timestamp("2026-11-27 23:00", tz="UTC")     # next US business day, 23:00 UTC
    assert avail["2026-11-27"] == pd.Timestamp("2026-11-30 23:00", tz="UTC")
    C.write_rows(db, C.DTB3_TABLE, C.DTB3_COLUMNS, rows)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, C.slip_rows(
        pd.DataFrame(), brokers=BROKERS, day="2026-11-30", computed_utc=pd.Timestamp("2026-11-29 21:10", tz="UTC"),
        min_fills=50, prior_usd=0.15)[0])
    with db.connection() as conn:                                     # Monday's session, Sunday 22:30 UTC
        st = C.feed_status(conn, pd.Timestamp("2026-11-29 22:30", tz="UTC"), brokers=BROKERS)
    assert st is not None and st[0] == "ok" and "2026-11-25" in st[1]   # Friday's value is not public until Mon 23:00


def test_dtb3_available_never_before_this_system_held_it() -> None:
    late = pd.Timestamp("2026-12-05 09:00", tz="UTC")
    rows, _ = C.dtb3_rows(pd.DataFrame({"value_date": pd.to_datetime(["2026-11-25"]), "value": [3.8]}),
                          fetched_utc=late)
    assert rows[0][2] == int(late.value) == rows[0][3]


def _health(db: Database, now: str) -> Any:
    with db.connection() as conn:
        return C.feed_status(conn, pd.Timestamp(now, tz="UTC"), brokers=BROKERS)


def _dtb3(db: Database, value_date: str) -> None:
    C.write_rows(db, C.DTB3_TABLE, C.DTB3_COLUMNS, [(3.8, value_date, 0, 0)])


def test_health_red_and_ok_edges(tmp_path: Path) -> None:
    db = _db(tmp_path)
    assert _health(db, "2026-11-30 22:00") is None                     # before the first write: the job check says
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, _slip()[0])          # Tuesday 12-01's rows
    _dtb3(db, "2026-11-24")                                            # start 11-30 22:00 - 7 d = 11-23 22:00
    assert _health(db, "2026-11-30 21:59:59")[0] == "fail"             # still Monday's day: no Monday row
    assert _health(db, "2026-11-30 22:00")[0] == "ok"                  # Tuesday begins, its rows are there
    assert _health(db, "2026-12-01 22:00")[0] == "fail"                # Wednesday's row missing at the roll
    db2 = _db(tmp_path / "b")
    C.write_rows(db2, C.SLIP_TABLE, C.SLIP_COLUMNS, _slip()[0])
    _dtb3(db2, "2026-11-23")                                           # 7 d 22 h before the 11-30 22:00 start
    st = _health(db2, "2026-11-30 22:30")
    assert st is not None and st[0] == "fail" and "DTB3" in st[1]
    db4 = _db(tmp_path / "d")
    C.write_rows(db4, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "icm"])
    _dtb3(db4, "2026-11-27")
    st = _health(db4, "2026-11-30 22:30")
    assert st is not None and st[0] == "fail" and "vantage" in st[1]


def test_health_weekend_needs_no_slip_row(tmp_path: Path) -> None:
    db = _db(tmp_path)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, _slip()[0])
    _dtb3(db, "2026-11-25")
    assert _health(db, "2026-11-28 12:00")[0] == "ok"                  # Saturday


def _register(db: Database, version: str, broker: str, arm: str, v0_sha: str) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                     "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                     "recorded_ns, status_ns) VALUES (?, ?, ?, ?, ?, 'shadow', 'x', 0, 1, 2, 1, 1, 1, '{}', ?, 1, 1)",
                     (version, V4.PHASE_A_RUN, broker, arm, V4.SPEC_VERSION, json.dumps({"v0_sha": v0_sha})))


K17 = 0.0030120481927710845            # a 2017 keep share with a full mantissa (bit-equality is tested)
_ABSENT = object()


PRIORS = V4.cost_priors(V4.DecisionCost())


def _fit_dir(tmp_path: Path, v0_sha: str, night: float = NS, keep17: Any = K17, priors: Any = PRIORS) -> Path:
    d = tmp_path / "fit"
    d.mkdir(exist_ok=True)
    man: dict[str, Any] = {"live_costs_sha256": "b" * 64, "arms": {"RBR15": {"v0_sha": v0_sha}},
                           "rows_sha256": "r" * 64, "cost_model": "hr-r2-vm-v2:abc"}
    if priors is not _ABSENT:
        man |= {"cost_priors": priors,
                "cost_priors_sha256": hashlib.sha256(json.dumps(priors, sort_keys=True).encode()).hexdigest()}
    (d / "manifest.json").write_text(json.dumps(man))
    rec: dict[str, Any] = {"v0_sha": v0_sha, "night_share_v0": night}
    if keep17 is not _ABSENT:
        rec["keep_share_2017_v0"] = keep17
    (d / "RBR15.json").write_text(json.dumps(rec))
    return d


def test_serving_params_equal_the_fit_record_bit_for_bit_and_insert_only(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    mv = V4.model_version_of("icm", "RBR15", sha)
    _register(db, mv, "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha)
    out = C.register_serving_params(db, fit)
    assert [o["new"] for o in out] == [True]
    row = _rows(db, C.SERVING_TABLE)[0]
    assert row[0] == mv and struct.pack("<d", row[1]) == struct.pack("<d", json.loads((fit / "RBR15.json")
                                                                                      .read_text())["night_share_v0"])
    import hashlib
    assert row[2] == "b" * 64 and row[3] == hashlib.sha256((fit / "RBR15.json").read_bytes()).hexdigest()
    assert [o["new"] for o in C.register_serving_params(db, fit)] == [False]       # re-run: nothing new
    _fit_dir(tmp_path, sha, night=math.nextafter(NS, 1.0))                          # one ulp off
    with pytest.raises(C.Refused, match="insert-only"):
        C.register_serving_params(db, fit)
    assert len(_rows(db, C.SERVING_TABLE)) == 1


def test_serving_params_refuse_a_record_of_another_v0(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _register(db, V4.model_version_of("icm", "RBR15", "e" * 64), "icm", "RBR15", "e" * 64)
    with pytest.raises(C.Refused, match="v0_sha"):
        C.register_serving_params(db, _fit_dir(tmp_path, "f" * 64))
    assert _rows(db, C.SERVING_TABLE) == []


def test_job_writes_in_its_window_and_reruns_idempotently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from goldbot.research import exploration_data as EX
    monkeypatch.setattr(EX, "ledger_legs", lambda *a, **k: (pd.DataFrame(columns=["leg", "account_id", "ts_utc"]), {}))
    monkeypatch.setattr(C, "fetch_dtb3", lambda now: pd.DataFrame({"value_date": pd.to_datetime(["2026-11-27"]),
                                                                    "value": [3.79]}))
    settings = SimpleNamespace(research=SimpleNamespace(min_fills_for_slippage=50,
                                                        self_retrain_v4=SimpleNamespace(gated_accounts=("icm-probe",))),
                               costs=SimpleNamespace(slippage_prior_usd=0.15))
    ctx: Any = SimpleNamespace(clock=lambda: IN_WINDOW, state_dir=tmp_path, accounts=ACCOUNTS, store=None,
                               settings=settings)
    first = C.job(ctx, IN_WINDOW)
    assert first["brokers"] == ["icm"]
    assert first["slip"]["inserted"] == first["slip"]["rows"] > 0 and first["dtb3"]["inserted"] == 1
    assert {r[0] for r in _rows(Database.open(tmp_path, "aux"), C.SLIP_TABLE)} == {"icm"}     # vantage: not gated
    again = C.job(ctx, IN_WINDOW)
    assert again["slip"]["inserted"] == 0 and again["dtb3"]["inserted"] == 0
    ctx.clock = lambda: pd.Timestamp("2026-11-30 20:10", tz="UTC")              # the summer slot in winter
    assert "outside" in C.job(ctx, IN_WINDOW)["slip"]


def test_job_is_unscheduled_by_the_focus_ruling_and_keeps_both_slots() -> None:
    from goldbot.config import load_settings
    from goldbot.ops.jobs import JOBS
    assert not {"sr_v4_cost_inputs", "sr_v4_cost_inputs_summer"} & set(JOBS)  # focus ruling 2026-12-15; slot kept to W4
    s = load_settings().scheduler
    assert (s.sr_v4_cost_inputs.at, s.sr_v4_cost_inputs_summer.at) == ("21:05", "20:05")


def test_gated_brokers_come_from_enabled_gated_accounts_only() -> None:
    assert C.gated_brokers(("icm-probe",), ACCOUNTS) == ("icm",)
    off = [SimpleNamespace(account_id="icm-probe", broker="icm", enabled=False), *ACCOUNTS[1:]]
    assert C.gated_brokers(("icm-probe",), off) == ()
    assert C.gated_brokers(("icm-probe", "vantage-demo"), ACCOUNTS) == ("icm", "vantage")


def test_health_vantage_absent_is_ok_icm_missing_is_red(tmp_path: Path) -> None:
    db = _db(tmp_path)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "icm"])
    _dtb3(db, "2026-11-27")
    with db.connection() as conn:
        now = pd.Timestamp("2026-11-30 22:30", tz="UTC")
        ok_icm, ok_none = C.feed_status(conn, now, brokers=("icm",)), C.feed_status(conn, now, brokers=())
    assert ok_icm is not None and ok_icm[0] == "ok"                             # no vantage row, none due
    assert ok_none is not None and ok_none[0] == "ok"                           # nothing gated: nothing due
    db2 = _db(tmp_path / "v")
    C.write_rows(db2, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "vantage"])
    _dtb3(db2, "2026-11-27")
    with db2.connection() as conn:
        st = C.feed_status(conn, pd.Timestamp("2026-11-30 22:30", tz="UTC"), brokers=("icm",))
    assert st is not None and st[0] == "fail" and "no icm slip row" in st[1]


def test_health_check_reads_the_gated_brokers_from_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from goldbot.config import load_settings
    from goldbot.ops import accounts as ACC
    db = _db(tmp_path)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "icm"])
    _dtb3(db, "2026-11-27")
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: {a.account_id: a for a in ACCOUNTS})
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp("2026-11-30 22:30", tz="UTC"),
                               settings=load_settings())
    assert ctx.settings.research.self_retrain_v4.gated_accounts == ("icm-probe",)
    chk = C.check_cost_feed_stale(ctx)
    # vantage-demo is described (slip_accounts): its missing row warns, never RED (data 2026-12-01)
    assert chk is not None and chk.status == "warn" and "vantage" in chk.reason
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: {"icm-probe": SimpleNamespace(
        account_id="icm-probe", broker="icm", enabled=True)})
    ctx.now = pd.Timestamp("2026-12-01 22:30", tz="UTC")                       # Wednesday: no icm row
    chk = C.check_cost_feed_stale(ctx)
    assert chk is not None and chk.status == "fail"


# ---------------------------------------------------------------------------------------------- ceiling baseline
def test_register_serving_also_writes_the_ceiling_baseline_bit_equal_with_the_same_fit_record_sha(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    mv = V4.model_version_of("icm", "RBR15", sha)
    _register(db, mv, "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha)
    [out] = C.register_serving_params(db, fit)
    assert out["baseline_new"] is True and out["keep_share_2017_v0"] == K17
    [(bmv, k, bsha, _ns)] = _rows(db, "sr_v4_ceiling_baseline")
    [serving] = _rows(db, C.SERVING_TABLE)
    assert bmv == mv and struct.pack("<d", k) == struct.pack("<d", K17) and bsha == serving[3]
    assert [o["baseline_new"] for o in C.register_serving_params(db, fit)] == [False]   # re-run: nothing new


def test_the_cli_writes_the_baseline_from_the_fit_record(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha)
    assert C.main(["register-serving", "--fit-dir", str(fit), "--state-dir", str(tmp_path)]) == 0
    assert len(_rows(db, "sr_v4_ceiling_baseline")) == 1


def test_a_baseline_one_ulp_off_the_recorded_one_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    [out] = C.register_serving_params(db, _fit_dir(tmp_path, sha))
    from goldbot.engine import sr_v4_inputs as V
    with pytest.raises(ValueError, match="insert-only"):                     # same record sha, keep share one ulp off
        V.write_baseline(db, model_version=out["model_version"], keep_share_2017_v0=math.nextafter(K17, 1.0),
                         fit_record_sha256=out["fit_record_sha256"])
    [(_mv, k, _sha, _ns)] = _rows(db, "sr_v4_ceiling_baseline")
    assert k == K17


@pytest.mark.parametrize("keep17", [_ABSENT, None, math.nan, -0.01, 1.01, True, "0.1"])
def test_a_fit_record_without_a_valid_2017_keep_share_registers_nothing(tmp_path: Path, keep17: Any) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha, keep17=keep17)
    with pytest.raises(C.Refused, match="keep_share_2017_v0"):
        C.register_serving_params(db, fit)
    with db.connection() as conn:
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for t in (C.SERVING_TABLE, "sr_v4_ceiling_baseline"):
        assert t not in have or _rows(db, t) == []


def test_the_cost_ddl_is_the_gates_one_source() -> None:
    from goldbot.engine import sr_v4_inputs as V
    assert C.DDL is V.COST_DDL and set(C.DDL) <= set(V.SCHEMA)


# ---------------------------------------------------------------------------------------------- round 1 review
def test_slip_rows_carry_the_cost_spec_id_in_their_input_sha() -> None:
    """Trading-safety L2: input_sha = "sr-v4-live-slip-1:<sha256>", the prefix the gate requires."""
    from goldbot.engine import sr_v4_inputs as V
    from goldbot.research import sr_v4_live as L
    rows, _ = _slip()
    assert V.SLIP_SPEC == L.SLIP_SPEC
    for r in rows:
        spec, _, digest = r[6].partition(":")
        assert spec == L.SLIP_SPEC and len(digest) == 64 and int(digest, 16) >= 0


def test_serving_params_pin_the_fits_cost_priors_fingerprint(tmp_path: Path) -> None:
    """Quant N1: sr_v4_serving_params.cost_priors_sha is the fit manifest's, which hashes its stated priors."""
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    C.register_serving_params(db, _fit_dir(tmp_path, sha))
    [row] = _rows(db, C.SERVING_TABLE)
    assert row[4] == V4.cost_priors_sha256(V4.DecisionCost())


def test_a_fit_manifest_whose_priors_do_not_hash_to_its_sha_registers_nothing(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha)
    man = json.loads((fit / "manifest.json").read_text())
    man["cost_priors"]["prior_usd"] = (0.16).hex()
    (fit / "manifest.json").write_text(json.dumps(man))
    with pytest.raises(C.Refused, match="cost_priors"):
        C.register_serving_params(db, fit)


def test_a_cost_priors_fingerprint_changes_with_one_ulp_of_any_prior() -> None:
    base = V4.cost_priors_sha256(V4.DecisionCost())
    assert V4.cost_priors_sha256(V4.DecisionCost(prior_usd=math.nextafter(0.15, 1.0))) != base
    assert V4.cost_priors_sha256(V4.DecisionCost(triple_weekday=3)) != base
    assert V4.cost_priors_sha256(V4.DecisionCost(s_ref={"15m": 0.3})) == base     # not a live input (k = 1)


def _rows_manifest(tmp_path: Path, *, sha: str = "r" * 64, cost_model: str = "hr-r2-vm-v2:abc",
                   prior: float = 0.15) -> Path:
    p = tmp_path / "rows_manifest.json"
    refs = {tf: 1.0 for tf in V4.NATIVE_TF.values()}
    p.write_text(json.dumps({"sha256": sha, "cost_model": cost_model,
                             "cost_priors": {"prior_usd": prior, "commission_rt_per_oz": 0.08,
                                             "markup_pct": [0.74, 0.74], "server_tz": "NY+7"},
                             "s_ref": refs, "s_ref_sha256": "s", "l_ref": refs, "l_ref_sha256": "l"}))
    return p


def test_a_fit_without_cost_priors_registers_only_through_its_own_rows_manifest(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha, priors=_ABSENT)
    with pytest.raises(C.Refused, match="--rows-manifest"):
        C.register_serving_params(db, fit)
    for bad in (_rows_manifest(tmp_path, sha="x" * 64), _rows_manifest(tmp_path, cost_model="other"),
                _rows_manifest(tmp_path, prior=0.2)):
        with pytest.raises(C.Refused):
            C.register_serving_params(db, fit, rows_manifest=bad)
    assert _rows(db, C.SERVING_TABLE) == []
    C.register_serving_params(db, fit, rows_manifest=_rows_manifest(tmp_path))
    [row] = _rows(db, C.SERVING_TABLE)
    assert row[4] == V4.cost_priors_sha256(V4.DecisionCost())


@pytest.mark.parametrize("arm", ["../RBR15", "RBR15/../../x", "RB R15", "RBR15\\x", ""])
def test_register_serving_refuses_an_arm_id_that_is_not_a_plain_name(tmp_path: Path, arm: str) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", arm, sha), "icm", arm, sha)
    with pytest.raises(C.Refused, match="arm id"):
        C.register_serving_params(db, _fit_dir(tmp_path, sha))


def test_register_serving_refuses_a_fit_record_that_resolves_outside_the_fit_dir(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sha = "e" * 64
    _register(db, V4.model_version_of("icm", "RBR15", sha), "icm", "RBR15", sha)
    fit = _fit_dir(tmp_path, sha)
    outside = tmp_path / "elsewhere.json"
    outside.write_bytes((fit / "RBR15.json").read_bytes())
    (fit / "RBR15.json").unlink()
    (fit / "RBR15.json").symlink_to(outside)
    with pytest.raises(C.Refused, match="no fit record"):
        C.register_serving_params(db, fit)


@pytest.mark.parametrize("decision", [pd.Timestamp("2026-12-01 14:00", tz="UTC"),      # winter: the roll 22:00 UTC
                                      pd.Timestamp("2027-07-01 14:00", tz="UTC")])     # US summer: 21:00 UTC (2026-07 is holdout)
def test_the_writers_rows_are_what_the_gate_reads_in_winter_and_us_summer(tmp_path: Path, decision: pd.Timestamp
                                                                          ) -> None:
    """Trading-safety L5: slip_rows + dtb3_rows written by the job's writer are read back by the gate's readers
    (`sr_v4_inputs.live_slip` / `dtb3`) for a decision of that session day, the slot inside its own window."""
    from goldbot.engine import sr_v4_inputs as V
    db = _db(tmp_path)
    day = C.session_day_of(decision)
    slot = C.session_start(day) - pd.Timedelta(minutes=55)
    assert C.next_session_day(slot) == day and C.in_write_window(day, slot)
    rows, refused = C.slip_rows(pd.DataFrame(), brokers=("icm",), day=day, computed_utc=slot, min_fills=50,
                                prior_usd=0.15)
    assert not refused
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, rows)
    vd = (pd.Timestamp(day) - pd.Timedelta(days=4)).date()
    drows, bad = C.dtb3_rows(pd.DataFrame({"value_date": pd.to_datetime([str(vd)]), "value": [4.1]}), fetched_utc=slot)
    assert not bad
    C.write_rows(db, C.DTB3_TABLE, C.DTB3_COLUMNS, drows)
    with db.connection() as conn:
        slip = V.live_slip(conn, "icm", decision)
        rate = V.dtb3(conn, decision)
    assert slip.session_day == day and slip.per_leg_usd == pytest.approx(0.15)
    assert rate.rate_pct == pytest.approx(4.1) and rate.value_date == str(vd)


# ---------------------------------------------------------------------------------------------- vantage cells (data 12-01)
def _vantage_entries(n: int, slip: float) -> pd.DataFrame:
    """n vantage entry fills in London, one a day before DAY's start, each about `slip` adverse to the quote."""
    ts = pd.date_range("2026-11-02 09:00", periods=n, freq="1D", tz="UTC")
    ts = ts[ts < C.session_start(DAY)]
    return pd.DataFrame({"client_order_id": [f"v{i}" for i in range(len(ts))], "account_id": "vantage-demo",
                         "broker": "vantage", "leg": "entry", "ts_utc": ts, "side": 1.0, "level": 2000.0,
                         "requested": 2000.0, "filled": [2000.0 + slip + 0.001 * (i % 3) for i in range(len(ts))]})


def test_slip_brokers_are_the_gated_ones_plus_the_enabled_described_accounts() -> None:
    assert C.slip_brokers(("icm-probe",), ("vantage-demo",), ACCOUNTS) == (("icm",), ("vantage",))
    off = [*ACCOUNTS[:2], SimpleNamespace(account_id="vantage-demo", broker="vantage", enabled=False)]
    assert C.slip_brokers(("icm-probe",), ("vantage-demo",), off) == (("icm",), ())
    assert C.slip_brokers(("icm-probe",), ("icm-demo",), ACCOUNTS) == (("icm",), ())   # gated already: never twice
    assert C.slip_brokers(("icm-probe",), ("no-such-account",), ACCOUNTS) == (("icm",), ())


def test_the_config_describes_vantage_demo_and_gates_only_icm_probe() -> None:
    from goldbot.config import load_settings
    v4 = load_settings().research.self_retrain_v4
    assert v4.gated_accounts == ("icm-probe",) and v4.slip_accounts == ("vantage-demo",)


def test_vantage_entry_cells_come_from_its_own_fills_and_a_thin_cell_takes_the_prior() -> None:
    legs = _vantage_entries(25, 0.05)
    thick, _ = C.slip_rows(legs, brokers=("vantage",), day=DAY, computed_utc=IN_WINDOW, min_fills=10, prior_usd=0.15)
    cell = {r[2]: (r[3], r[4]) for r in thick}
    assert cell["london:entry"][1] == len(legs) >= 10                            # its own fills, counted
    assert 0.05 <= cell["london:entry"][0] < 0.15                                # measured, not the prior
    thin, _ = C.slip_rows(_vantage_entries(5, 0.05), brokers=("vantage",), day=DAY, computed_utc=IN_WINDOW,
                          min_fills=10, prior_usd=0.15)
    cell = {r[2]: (r[3], r[4]) for r in thin}
    assert cell["london:entry"] == (0.15, 5)               # too few fills: the card's prior, with the true count
    assert cell["asia:entry"] == (0.15, 0)                 # no fills at all: the prior and n 0, never invented fills


def test_job_writes_vantages_cells_as_described_rows_never_gated(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from goldbot.research import exploration_data as EX
    monkeypatch.setattr(EX, "ledger_legs", lambda *a, **k: (_vantage_entries(25, 0.05), {}))
    monkeypatch.setattr(C, "fetch_dtb3", lambda now: pd.DataFrame({"value_date": pd.to_datetime(["2026-11-27"]),
                                                                    "value": [3.79]}))
    v4 = SimpleNamespace(gated_accounts=("icm-probe",), slip_accounts=("vantage-demo",))
    settings = SimpleNamespace(research=SimpleNamespace(min_fills_for_slippage=50, self_retrain_v4=v4),
                               costs=SimpleNamespace(slippage_prior_usd=0.15))
    ctx: Any = SimpleNamespace(clock=lambda: IN_WINDOW, state_dir=tmp_path, accounts=ACCOUNTS, store=None,
                               settings=settings)
    out = C.job(ctx, IN_WINDOW)
    assert out["brokers"] == ["icm"] and out["described"] == ["vantage"]
    rows = _rows(Database.open(tmp_path, "aux"), C.SLIP_TABLE)
    assert {r[0] for r in rows} == {"icm", "vantage"} and out["slip"]["inserted"] == len(rows)
    van = {r[2]: r for r in rows if r[0] == "vantage"}
    assert van["london:entry"][4] == 25 and str(van["london:per_leg"][6]).startswith(f"{C.SLIP_SPEC}:")
    assert C.job(ctx, IN_WINDOW)["slip"]["inserted"] == 0                     # idempotent for vantage too


def test_health_a_missing_described_broker_warns_and_a_missing_gated_one_fails(tmp_path: Path) -> None:
    db = _db(tmp_path)
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "icm"])
    _dtb3(db, "2026-11-27")
    now = pd.Timestamp("2026-11-30 22:30", tz="UTC")
    with db.connection() as conn:
        st = C.feed_status(conn, now, brokers=("icm",), described=("vantage",))
    assert st is not None and st[0] == "warn" and "vantage" in st[1]
    C.write_rows(db, C.SLIP_TABLE, C.SLIP_COLUMNS, [r for r in _slip()[0] if r[0] == "vantage"])
    with db.connection() as conn:
        both = C.feed_status(conn, now, brokers=("icm",), described=("vantage",))
        late = C.feed_status(conn, pd.Timestamp("2026-12-01 22:30", tz="UTC"), brokers=("icm",),
                             described=("vantage",))
    assert both is not None and both[0] == "ok"
    assert late is not None and late[0] == "fail" and "icm" in late[1]           # icm missing: still RED
