"""geo-v1 demo rows (goldbot/research/geo_demo.py, slice S4): the nightly all-template labels, the loop's demo frame
(admission through CURRENT_SNAPSHOTS), the prequential read and the kill rule. Synthetic aux.db rows only."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import exploration_data as ex
from goldbot.research import geo_demo as D
from goldbot.research import geo_labels as GL
from goldbot.research import geo_store as gs
from goldbot.research import rl_exits as X
from goldbot.research import self_retrain as sr
from goldbot.research.rl_sim import SimCosts
from tests.test_eval2_replay_v2 import _m1

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")

DAY0 = pd.Timestamp("2026-11-23 08:00", tz="UTC")          # a Monday after NOMINAL_FROM
CUTOFF = pd.Timestamp("2026-11-27 23:35", tz="UTC")


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _cand(db: Database, cid: str, decision: pd.Timestamp, *, arm: str = "Z9D", taken: bool = False,
          rule: str | None = "engine_read-2", atr: float | None = 0.002, entry: float = 2000.0,
          hold_s: int = 3600, account: str = "icm-probe") -> None:
    """A candidate with its r2 label (exit an hour on) and an ok snapshot under `rule` carrying atr14_pct."""
    ex.record_candidate(db, candidate_id=cid, account_id=account, broker="icm", arm_id=arm, family="scalp",
                        style="scalp", tf="15m", side=1, decision_utc=decision, stop_dist=4.0, target_dist=6.0,
                        max_hold_s=hold_s, taken=taken, mu=0.5, branch="random", u=0.9)
    feats = {"atr14_pct": atr, "rsi14": 50.0}
    sha = f"v-{cid}"
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                     "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                     "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, 0.1, 0.1, 'time', ?, ?, 0, 0, 'v', 1, 1)",
                     (cid, int((decision + pd.Timedelta(hours=1)).value), entry, entry))
        conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                     "recorded_ns) VALUES (?, 'f', 2, ?, 0)", (sha, json.dumps(feats)))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, recorded_ns, read_rule) VALUES "
                     "(?, 'ok', ?, ?, ?, ?, 'written', 0, 1, ?)",
                     (cid, sha, int(decision.value), int(decision.value), int(decision.value), rule))


def _bars(start: pd.Timestamp, n: int = 240) -> pd.DataFrame:
    """A slow climb: every template that can be built ends in profit, G0 at its time exit or target."""
    mids = [(2000.0 + 0.05 * i, 2000.0 + 0.05 * i + 0.3, 2000.0 + 0.05 * i - 0.3) for i in range(n)]
    return _m1(start, mids)


def _labels(db: Database) -> pd.DataFrame:
    with db.connection() as conn:
        return pd.read_sql_query("SELECT * FROM geo_template_labels", conn).set_index("candidate_id")


def test_the_demo_episode_is_rl_exits_episode_on_the_same_minutes() -> None:
    """`demo_episode` is `rl_exits.episodes_from_bars` without the learn-window refusal: on a 2015 row both give the
    same path, swap and cost scale."""
    t0 = pd.Timestamp("2015-03-02 08:00", tz="UTC")
    bars = D._with_visible(_bars(t0, 120))
    costs = SimCosts.w2()
    entries = pd.DataFrame({"side": [1], "decision_utc": [t0], "entry": [2000.1], "risk_usd": [4.0],
                            "horizon_end_utc": [t0 + pd.Timedelta(minutes=90)], "usable": [True]})
    [want] = X.episodes_from_bars(entries, bars, costs=costs)
    got = D.demo_episode(bars, side=1, entry=2000.1, d0=4.0, start=t0, deadline=t0 + pd.Timedelta(minutes=90),
                         costs=costs)
    assert got is not None
    for f in ("open_r", "high_r", "low_r", "close_r", "swap_r"):
        assert np.allclose(getattr(got, f), getattr(want, f)), f
    assert got.k == pytest.approx(want.k)


def test_every_r2_labelled_candidate_taken_or_not_gets_its_template_labels_once(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _cand(db, "taken", DAY0, taken=True)
    _cand(db, "skipped", DAY0 + pd.Timedelta(minutes=15), atr=None)
    _cand(db, "old", pd.Timestamp("2026-11-10 08:00", tz="UTC"))          # before NOMINAL_FROM: never labelled
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    got = D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))
    assert got["labelled"] == 2 and got["no_path"] == 0
    lab = _labels(db)
    assert set(lab.index) == {"taken", "skipped"}
    assert lab.loc["skipped", "net_g0"] == pytest.approx(lab.loc["taken", "net_g0"], abs=0.2)
    assert lab.loc[["skipped"], [f"net_g{i}" for i in range(1, 8)]].isna().all(axis=None)     # no ATR: G0 only
    assert lab.loc[["taken"], [f"net_g{i}" for i in range(1, 8)]].notna().all(axis=None)
    assert D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))["labelled"] == 0     # write-once
    with pytest.raises(Exception, match="append-only"), db.write() as conn:
        conn.execute("UPDATE geo_template_labels SET net_g0 = 9 WHERE candidate_id = 'taken'")


def test_the_demo_episode_on_hoisted_minute_arrays_is_the_same_episode() -> None:
    """SRE review 2026-12-11 MEDIUM 4: the caller converts ts_utc / visible_at once per account; the episode is the
    one built from the frame itself."""
    from goldbot.data.timeutil import epoch_ns
    t0 = pd.Timestamp("2026-11-23 08:00", tz="UTC")
    bars = D._with_visible(_bars(t0, 120))
    costs = SimCosts.w2()
    kw: dict[str, Any] = {"side": -1, "entry": 2001.0, "d0": 4.0, "start": t0 + pd.Timedelta(minutes=7),
                          "deadline": t0 + pd.Timedelta(minutes=70), "costs": costs}
    own = D.demo_episode(bars, **kw)
    hoisted = D.demo_episode(bars, **kw, ts_ns=epoch_ns(pd.DatetimeIndex(bars["ts_utc"])),
                             vis_ns=epoch_ns(pd.DatetimeIndex(bars["visible_at"])))
    assert own is not None and hoisted is not None
    for f in ("open_r", "high_r", "low_r", "close_r", "swap_r"):
        assert np.array_equal(getattr(own, f), getattr(hoisted, f)), f


def test_the_labeller_converts_each_accounts_minutes_once_not_once_per_candidate(tmp_path, monkeypatch) -> None:
    db = _db(tmp_path)
    for i in range(6):
        _cand(db, f"c{i}", DAY0 + pd.Timedelta(minutes=5 * i))
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    calls: list[int] = []
    real = D.epoch_ns

    def counted(idx: pd.DatetimeIndex) -> np.ndarray:
        calls.append(len(idx))
        return real(idx)
    monkeypatch.setattr(D, "epoch_ns", counted)
    assert D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))["labelled"] == 6
    assert sum(1 for n in calls if n == len(bars)) == 2              # ts_utc and visible_at, once for the account


def test_a_candidate_older_than_the_lookback_is_not_re_read_and_is_counted_aged_out(tmp_path: Path) -> None:
    """SRE review 2026-12-11 LOW 5: a candidate whose path never completed (no_path) was replayed every night for
    ever; one decided before `since` (the job's 35-day bar lookback) is left out of the read, counted `aged_out`."""
    db = _db(tmp_path)
    _cand(db, "fresh", DAY0 + pd.Timedelta(days=2))
    _cand(db, "stale", DAY0)
    asked: list[str] = []
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)

    def bars_for(a: str, b: str) -> pd.DataFrame:
        asked.append(a)
        return bars
    got = D.label_day(db, bars_for, cutoff=CUTOFF, brokers=("icm",), since=DAY0 + pd.Timedelta(days=1))
    assert got["aged_out"] == 1 and got["labelled"] + got["no_path"] + got["pending"] == 1
    assert "stale" not in set(_labels(db).index)
    assert D.label_day(db, bars_for, cutoff=CUTOFF, brokers=("icm",), since=DAY0 + pd.Timedelta(days=3)
                       )["no_path"] == 0                              # nothing left inside the lookback: no replay


def test_a_candidate_is_labelled_only_once_its_whole_hold_is_past_and_then_at_the_full_hold_value(tmp_path: Path):
    """Code review S6 C1 (HIGH): a 24 h hold decided at 20:00 was replayed at 23:35 up to the slot, its open templates
    time-exited at the last bar and written once for ever (G3 1.041 R against a true 1.846 R). Now: written only when
    every template's deadline is <= the cutoff and the bars reach it; until then `pending`, read again next night."""
    db = _db(tmp_path)
    dec = pd.Timestamp("2026-11-23 20:00", tz="UTC")
    _cand(db, "c", dec, hold_s=86_400)
    tonight = dec + pd.Timedelta(hours=3, minutes=35)
    got = D.label_day(db, lambda a, b: _bars(dec - pd.Timedelta(minutes=5), 215), cutoff=tonight, brokers=("icm",))
    assert got["labelled"] == 0 and got["pending"] == 1 and _labels(db).empty
    short = D.label_day(db, lambda a, b: _bars(dec - pd.Timedelta(minutes=5), 600),
                        cutoff=dec + pd.Timedelta(days=1, hours=3), brokers=("icm",))
    assert short["labelled"] == 0 and short["pending"] == 1            # past the deadline, bars stop short of it
    full = _bars(dec - pd.Timedelta(minutes=5), 1700)
    assert D.label_day(db, lambda a, b: full, cutoff=dec + pd.Timedelta(days=1, hours=3, minutes=35),
                       brokers=("icm",))["labelled"] == 1
    b = D._with_visible(full)
    ep = D.demo_episode(b, side=1, entry=None, d0=4.0, start=dec, deadline=dec + pd.Timedelta(days=1),
                        costs=SimCosts.w2())
    assert ep is not None
    want = D.template_nets(ep, a_d0=0.002 * _entry_mid_open(full, dec) / 4.0, own_target_d0=6.0 / 4.0, costs=SimCosts.w2())
    lab = _labels(db).loc["c"]
    assert [lab[f"net_g{i}"] for i in range(8)] == pytest.approx(want)


def test_one_accounts_unreadable_minutes_do_not_stop_the_other_accounts_labels(tmp_path: Path):
    """Code review S6 C3: an account whose bar read raises is reported (`errors`) and skipped; the rest are labelled."""
    db = _db(tmp_path)
    _cand(db, "ok", DAY0)
    _cand(db, "broken", DAY0 + pd.Timedelta(minutes=5), account="icm-demo")
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)

    def bars_for(account: str, broker: str) -> pd.DataFrame:
        if account == "icm-demo":
            raise OSError("store unreadable")
        return bars
    got = D.label_day(db, bars_for, cutoff=CUTOFF, brokers=("icm",))
    assert got["labelled"] == 1 and set(_labels(db).index) == {"ok"}
    assert got["errors"] == {"icm-demo": "OSError: store unreadable"}


def test_a_failing_labeller_still_runs_the_kill_rule_and_reports_the_error(tmp_path, monkeypatch) -> None:
    """Code review S6 C3: an exception in label_day skipped the kill rule, the rollback and the shadow look."""
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import SLOT, _ctx
    ran: list[str] = []

    def label_day(*a: object, **k: object) -> dict[str, object]:
        raise RuntimeError("boom")

    def kill_rule(db: object, dec: object, **k: object) -> dict[str, object]:
        ran.append("kill")
        return {"n": 0, "e": 0.0, "mean_delta_g0": None, "tripped": []}
    monkeypatch.setattr(geo_jobs.D, "label_day", label_day)
    monkeypatch.setattr(geo_jobs.D, "kill_rule", kill_rule)
    out = geo_jobs.geo_label(_ctx(tmp_path), SLOT)
    assert ran == ["kill"] and out["not_started"] == ["label_day:RuntimeError: boom"]


def test_an_accounts_bar_error_is_reported_by_the_label_job(tmp_path, monkeypatch) -> None:
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import SLOT, _ctx
    monkeypatch.setattr(geo_jobs.D, "label_day", lambda *a, **k: {"labelled": 3, "errors": {"icm-demo": "OSError: x"}})
    out = geo_jobs.geo_label(_ctx(tmp_path), SLOT)
    assert out["not_started"] == ["label_bars:icm-demo"] and out["rows_in"] == 3


def test_the_label_job_reads_only_candidates_inside_its_bar_lookback(tmp_path, monkeypatch) -> None:
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import SLOT, _ctx
    seen: dict[str, object] = {}

    def label_day(db: Database, bars_for: object, **kw: object) -> dict[str, object]:
        seen.update(kw)
        return {"labelled": 0, "no_path": 0, "no_bars": 0, "aged_out": 0, "accounts": {}}
    monkeypatch.setattr(geo_jobs.D, "label_day", label_day)
    geo_jobs.geo_label(_ctx(tmp_path), SLOT)
    assert seen["since"] == max(geo_jobs.gl.NOMINAL_FROM, SLOT - geo_jobs.LABEL_LOOKBACK)


def test_a_shadow_pointer_decision_is_valued_at_the_models_own_template_though_it_sends_nothing(tmp_path: Path):
    """Shadow bootstrap (quant ruling 2026-12-11): a shadow decision never sends, yet the look reads the model's own
    choice on replay labels; a pre-PASS champion decision that would not have sent stays valued 0."""
    from goldbot.engine.geo_serve import GeoDecision
    db = _db(tmp_path)
    base: dict[str, Any] = dict(account_id="icm-probe", arm_id="Z9DGEO", base_arm="Z9D", model_sha="s" * 64,
                                branch="model", template=1, stop_usd=3.0, target_usd=4.5, size_scale=1.0, keep=True,
                                explored=False, p_send=0.0, p_action=1.0, shadow=True, sends=False,
                                decision_ns=int(DAY0.value), written_ns=2)
    for cid, pointer in (("sh", "shadow"), ("ch", "champion")):
        _cand(db, cid, DAY0 + pd.Timedelta(minutes=5 if cid == "ch" else 0), arm="Z9DGEO")
        _label(db, cid, net=0.1)
        d = GeoDecision(candidate_id=cid, pointer=pointer, **base)  # type: ignore[arg-type]
        with db.write() as conn:
            conn.execute("INSERT INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, template, "
                         "size_scale, propensity, written_ns, body) VALUES (?, ?, ?, ?, 'shadow', 1, 1.0, 1.0, 2, ?)",
                         (cid, d.account_id, d.arm_id, d.model_sha, d.model_dump_json()))
    frame = D.labelled_frame(db, now=CUTOFF, brokers=("icm",), bases={"Z9DGEO": "Z9D"})
    dec = D.decisions(db, frame).set_index("candidate_id")
    assert dec.loc["sh", "v_model"] == pytest.approx(0.2) and dec.loc["ch", "v_model"] == 0.0


def _label(db: Database, cid: str, net: float = 0.1) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO geo_template_labels (candidate_id, account_id, label_version, net_g0, net_g1, "
                     "written_ns) VALUES (?, 'icm-probe', ?, ?, ?, 1)", (cid, D.LABEL_VERSION, net, net + 0.1))


def test_the_loader_admits_only_rows_decided_from_nominal_from_under_a_current_read_rule(tmp_path: Path) -> None:
    """Card admission rule: decided on/after 2026-11-15 AND the CURRENT_SNAPSHOTS row's read_rule engine_read-1/-2.
    A NULL-rule row re-snapshotted under engine_read-2 is admitted (the re-snapshot row wins by the fixed rule)."""
    db = _db(tmp_path)
    _cand(db, "ok", DAY0)
    _cand(db, "early", pd.Timestamp("2026-11-12 08:00", tz="UTC"))
    _cand(db, "norule", DAY0 + pd.Timedelta(hours=1), rule=None)
    _cand(db, "resnap", DAY0 + pd.Timedelta(hours=2), rule=None)
    with db.write() as conn:
        dec = int((DAY0 + pd.Timedelta(hours=2)).value)
        conn.execute("INSERT INTO exploration_feature_resnapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, read_rule, replaced_read_rule, "
                     "computed_at_ns) VALUES ('resnap', 'ok', 'v-resnap', ?, ?, ?, 'written', 0, 'engine_read-2', NULL, "
                     "?)", (dec, dec, dec, dec + 1))
    for c in ("ok", "early", "norule", "resnap"):
        _label(db, c)
    frame, counts = D.load_demo(db, now=CUTOFF, brokers=("icm",), bases={})
    assert counts == {"labels": 4, "admissible": 2, "geo_rows": 0}
    assert sorted(frame["candidate_id"]) == ["ok", "resnap"]
    assert {"family", "arm_id", "arm", "decided_ns", "closed_ns", "read_rule", "taken", "fill_r", "mfe_r", "mae_r",
            "r_g0", "r_twin", "entry_price", "atr14_pct", *GL.NET_COLS, *sr.FEATURES} <= set(frame.columns)
    assert not frame["taken"].any()                                         # untaken candidates are in the frame


def test_geo_row_candidates_are_left_out_of_training_and_read_under_their_base_arm(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _cand(db, "base", DAY0)
    _cand(db, "geo", DAY0, arm="Z9DGEO")
    for c in ("base", "geo"):
        _label(db, c)
    frame, counts = D.load_demo(db, now=CUTOFF, brokers=("icm",), bases={"Z9DGEO": "Z9D"})
    assert frame["candidate_id"].tolist() == ["base"] and counts["geo_rows"] == 1
    full = D.labelled_frame(db, now=CUTOFF, brokers=("icm",), bases={"Z9DGEO": "Z9D"}).set_index("candidate_id")
    assert full.loc["geo", "arm"] == "Z9D" and bool(full.loc["geo", "geo_row"])


def _dec(n: int, d: float, *, start: pd.Timestamp = DAY0, branch: str = "model", sha: str = "m" * 64
         ) -> pd.DataFrame:
    # 90 minutes apart on weekdays only: at most 16 a session day, so the harm stream's cap keeps every row
    every = (start + pd.Timedelta(minutes=90 * i) for i in range(4 * n))
    t = pd.DatetimeIndex([x for x in every if x.dayofweek < 5][:n])
    return pd.DataFrame({"candidate_id": [f"c{i}" for i in range(n)], "branch": branch, "model_sha": sha,
                         "decision_ns": [int(x.value) for x in t], "decided_ns": [int(x.value) for x in t],
                         "read_rule": "engine_read-2", "v_model": d,
                         "r_g0": 0.0, "r_twin": -0.02, "d_g0": d})


def test_the_prequential_read_covers_the_model_branch_of_the_last_20_distinct_session_days() -> None:
    days = [DAY0 + pd.Timedelta(days=k) for k in range(28) if (DAY0 + pd.Timedelta(days=k)).dayofweek < 5]
    assert len(days) == 20
    dec = pd.concat([*(_dec(3, 0.03, start=d) for d in days), _dec(10, 0.5, branch="control"),
                     _dec(10, -1.0, start=DAY0 - pd.Timedelta(days=30))], ignore_index=True)
    p = D.prequential(dec, now=days[-1] + pd.Timedelta(days=1))
    assert p is not None and p.n == 60 and p.days == 20 and p.model == pytest.approx(0.03)
    assert p.vs_no_model == pytest.approx(0.03) and p.vs_twin == pytest.approx(0.05)
    assert D.prequential(_dec(5, 0.1, branch="random"), now=DAY0) is None


def test_the_kill_rule_latches_a_suspension_on_harm_and_never_on_a_gain(tmp_path: Path) -> None:
    db = _db(tmp_path)
    assert D.kill_rule(db, _dec(600, 0.05), model_sha="m" * 64, now=CUTOFF)["tripped"] == []
    assert gs.suspension_state(db) == "clear"
    got = D.kill_rule(db, _dec(600, -0.2), model_sha="m" * 64, now=CUTOFF)
    assert set(got["tripped"]) == {"e_process", "delta_bound"} and got["e"] > D.LOOP.kill_e
    assert gs.suspension_state(db) == "suspended"


def test_the_day_bound_rule_waits_for_500(tmp_path: Path) -> None:
    db = _db(tmp_path)
    small = _dec(499, -0.06).assign(d_g0=np.tile([1.0, -1.12], 250)[:499])
    assert "delta_bound" not in D.kill_rule(db, small, model_sha="m" * 64, now=CUTOFF)["tripped"]


def test_the_harm_read_compares_the_served_model_with_its_parent_on_its_own_candidates() -> None:
    dec = pd.concat([_dec(250, 0.0), _dec(10, -5.0, sha="other")], ignore_index=True)
    r = D.harm_read(dec, served_sha="m" * 64, parent_value=lambda rows: np.full(len(rows), 0.5))
    assert r.n == 250 and r.e_vs_parent > 20 and r.delta_mean == pytest.approx(0.0)
    assert D.harm_read(dec.iloc[:0], served_sha="m" * 64, parent_value=None).delta_mean is None


# ---------------------------------------------------------------------------------------------- the entry rule (C1b)
def _entry_mid_open(bars: pd.DataFrame, minute: pd.Timestamp) -> float:
    b = D._with_visible(bars)
    return float(X._mid(b[pd.to_datetime(b["ts_utc"], utc=True) == minute], "open")[0])


def test_the_demo_label_enters_at_the_decision_minutes_mid_open_not_the_r2_entry(tmp_path: Path):
    """Quant S6 ruling (demo label entry rule, geo-demo-w2-2): the r2 entry (mid + half spread here) is not the label's
    entry; the label replays from the mid open of the entry minute, as the history labels do. The old v1 value differed
    from it by the half spread in R on G0 (a time exit)."""
    db = _db(tmp_path)
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    mid = _entry_mid_open(bars, DAY0)
    half = 0.15
    _cand(db, "c", DAY0, entry=mid + half)
    assert D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))["labelled"] == 1
    b = D._with_visible(bars)
    kw: dict[str, Any] = {"side": 1, "d0": 4.0, "start": DAY0, "deadline": DAY0 + pd.Timedelta(hours=1),
                          "costs": SimCosts.w2()}
    ep_mid, ep_r2 = D.demo_episode(b, entry=None, **kw), D.demo_episode(b, entry=mid + half, **kw)
    assert ep_mid is not None and ep_r2 is not None
    want = D.template_nets(ep_mid, a_d0=0.002 * mid / 4.0, own_target_d0=6.0 / 4.0, costs=SimCosts.w2())
    old = D.template_nets(ep_r2, a_d0=0.002 * (mid + half) / 4.0, own_target_d0=6.0 / 4.0, costs=SimCosts.w2())
    lab = _labels(db).loc["c"]
    assert [lab[f"net_g{i}"] for i in range(8)] == pytest.approx(want)
    assert lab["label_version"] == "geo-demo-w2-2"
    assert want[0] is not None and old[0] is not None
    assert want[0] - old[0] == pytest.approx(half / 4.0, abs=1e-4)          # cost scale moves with the entry


def test_a_quarter_hour_close_with_a_send_delay_enters_at_the_decision_minutes_mid_open(tmp_path, monkeypatch):
    """A 15m close at 08:15:00 sent 3-7 s later: start = floor_min(decision + delay) = 08:15, entry its mid open."""
    db = _db(tmp_path)
    monkeypatch.setattr(D.arm_spec, "send_delay_s", lambda *a, **k: 5.0)
    dec = DAY0 + pd.Timedelta(minutes=15)
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    _cand(db, "c", dec, entry=9999.0)
    assert D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))["labelled"] == 1
    b = D._with_visible(bars)
    ep = D.demo_episode(b, side=1, entry=_entry_mid_open(bars, dec), d0=4.0, start=dec,
                        deadline=dec + pd.Timedelta(seconds=5) + pd.Timedelta(hours=1), costs=SimCosts.w2())
    assert ep is not None
    mid = _entry_mid_open(bars, dec)
    want = D.template_nets(ep, a_d0=0.002 * mid / 4.0, own_target_d0=6.0 / 4.0, costs=SimCosts.w2())
    assert _labels(db).loc["c", "net_g0"] == pytest.approx(want[0])


def test_no_bar_in_the_entry_minute_is_no_path_never_a_later_bar(tmp_path: Path):
    db = _db(tmp_path)
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    bars = bars[pd.to_datetime(bars["ts_utc"], utc=True) != DAY0]
    _cand(db, "c", DAY0)
    got = D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",))
    assert got["labelled"] == 0 and got["no_path"] == 1
    assert D.demo_episode(D._with_visible(bars), side=1, entry=None, d0=4.0, start=DAY0,
                          deadline=DAY0 + pd.Timedelta(hours=1), costs=SimCosts.w2()) is None


def _old_version_row(db: Database, cid: str) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO geo_template_labels (candidate_id, account_id, label_version, net_g0, net_g1, "
                     "written_ns) VALUES (?, 'icm-probe', 'geo-demo-w2-1', 0.5, 0.6, 1)", (cid,))


def test_the_label_read_ignores_a_row_of_another_version(tmp_path: Path):
    db = _db(tmp_path)
    _old_version_row(db, "old")
    assert D._labels(db).empty and "old" not in D._labelled_ids(db) and D.stale_labels(db) == 1


def test_a_candidate_with_an_old_version_label_gets_a_current_label_and_is_no_longer_stale(tmp_path: Path):
    """SRE re-verify S7 N1 (BLOCKER): with the key on candidate_id alone, bumping LABEL_VERSION left every candidate
    with an old row unlabellable for good (INSERT OR IGNORE hit the key). The key is (candidate_id, label_version)."""
    db = _db(tmp_path)
    _cand(db, "c", DAY0)
    _old_version_row(db, "c")
    assert D.stale_labels(db) == 1
    got = D.label_day(db, lambda a, b: _bars(DAY0 - pd.Timedelta(minutes=5), 200), cutoff=CUTOFF, brokers=("icm",))
    assert got["labelled"] == 1
    assert "c" in D._labelled_ids(db) and list(D._labels(db)["candidate_id"]) == ["c"]
    assert D.stale_labels(db) == 0


def test_a_written_label_of_either_version_stays_write_once(tmp_path: Path):
    """The write-once triggers stay: no UPDATE, no DELETE, and one row per (candidate, version)."""
    import sqlite3
    db = _db(tmp_path)
    _old_version_row(db, "c")
    with pytest.raises(sqlite3.IntegrityError):
        _old_version_row(db, "c")
    for sql in ("UPDATE geo_template_labels SET net_g0 = 9", "DELETE FROM geo_template_labels"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.write() as conn:
            conn.execute(sql)


def test_stale_counts_window_candidates_without_a_current_label_not_old_rows(tmp_path: Path):
    """S7 N1: the WARN counts candidates decided inside the label window that have no current-version row; an old row
    beside a current one, or of a candidate decided before the window (aged out, never relabelled), is not stale."""
    db = _db(tmp_path)
    for cid, at in (("in", DAY0), ("done", DAY0), ("aged", DAY0 - pd.Timedelta(days=60))):
        _cand(db, cid, at)
        _old_version_row(db, cid)
    with db.write() as conn:
        conn.execute("INSERT INTO geo_template_labels (candidate_id, account_id, label_version, net_g0, written_ns) "
                     "VALUES ('done', 'icm-probe', ?, 0.1, 2)", (D.LABEL_VERSION,))
    assert D.stale_labels(db, since=DAY0 - pd.Timedelta(days=1)) == 1
    assert D.stale_labels(db) == 2


def test_the_labeller_reports_aged_out_and_no_path_per_arm_over_the_decisions(tmp_path: Path):
    """Quant S7 ruling (LOW): label attrition per arm. Decisions: every resolved gold candidate from NOMINAL_FROM, labelled
    or not; lost: aged out (decided before the window) plus no path (no bar in the entry minute)."""
    db = _db(tmp_path)
    bars = _bars(DAY0 - pd.Timedelta(minutes=5), 200)
    _cand(db, "ok", DAY0)
    _cand(db, "nopath", DAY0 + pd.Timedelta(minutes=2), arm="Z5P")
    _cand(db, "aged", DAY0 - pd.Timedelta(days=3), arm="Z5P")
    bars = bars[pd.to_datetime(bars["ts_utc"], utc=True) != DAY0 + pd.Timedelta(minutes=2)]
    got = D.label_day(db, lambda a, b: bars, cutoff=CUTOFF, brokers=("icm",), since=DAY0 - pd.Timedelta(days=1))
    att = got["attrition"]
    assert att["arms"] == {"Z5P": {"decisions": 2, "aged_out": 1, "no_path": 1},
                           "Z9D": {"decisions": 1, "aged_out": 0, "no_path": 0}}
    assert att["decisions"] == 3 and att["lost"] == 2 and att["share"] == pytest.approx(2 / 3)


@pytest.mark.parametrize(("share", "warns"), [(0.06, True), (0.05, False)])
def test_label_attrition_above_5_percent_makes_the_label_job_warn(tmp_path, monkeypatch, share, warns):
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import SLOT, _ctx
    ctx = _ctx(tmp_path)
    monkeypatch.setattr(D, "label_day", lambda *a, **k: {"labelled": 0, "attrition": {
        "decisions": 100, "lost": round(share * 100), "share": share, "arms": {}}})
    out = geo_jobs.geo_label(ctx, SLOT)
    assert ("geo:label_attrition" in out["not_started"]) is warns
    assert geo_jobs.LABEL_ATTRITION_MAX == 0.05


def test_a_stale_label_version_row_makes_the_label_job_warn_with_the_count(tmp_path, monkeypatch):
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import SLOT, _ctx
    ctx = _ctx(tmp_path)
    db = Database.open(tmp_path, "aux")
    _cand(db, "old", DAY0)                    # inside the job's window, no minutes: it stays unlabelled tonight
    _old_version_row(db, "old")
    out = geo_jobs.geo_label(ctx, SLOT)
    assert "geo:stale_label_version:1" in out["not_started"]


# ---------------------------------------------------------------------------------------------- shadow stall (S2)
def _decide(db: Database, sha: str, at: pd.Timestamp, cid: str) -> None:
    body = {"candidate_id": cid, "decision_ns": int(at.value), "model_sha": sha}
    with db.write() as conn:
        conn.execute("INSERT INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, template, "
                     "size_scale, propensity, written_ns, body) VALUES (?, 'icm-probe', 'Z9DGEO', ?, 'shadow', 1, "
                     "1.0, 1.0, 1, ?)", (cid, sha, json.dumps(body)))


STALL_NOW = pd.Timestamp("2027-01-08 23:35", tz="UTC")        # a Friday night: the session just closed is Friday's


@pytest.mark.parametrize(("shadow_at", "decided", "stalled"), [
    (pd.Timestamp("2027-01-04 10:00", tz="UTC"), [pd.Timestamp("2027-01-05 10:00", tz="UTC")], True),
    (pd.Timestamp("2027-01-04 10:00", tz="UTC"), [pd.Timestamp("2027-01-08 10:00", tz="UTC")], False),
    (pd.Timestamp("2027-01-07 10:00", tz="UTC"), [], False),                 # 2 session days old: fresh
    (pd.Timestamp("2027-01-05 10:00", tz="UTC"), [], True),                  # 3 session days, never a decision
], ids=["old_decisions_only", "decided_today", "fresh", "never"])
def test_a_shadow_three_session_days_old_without_a_decision_in_the_last_session_day_is_stalled(
        tmp_path, shadow_at, decided, stalled):
    """SRE re-verify S6 C2: a shadow that stops receiving decisions (serving unwired, rows refused) would wait for a
    look that never comes; geo_label names it."""
    db = _db(tmp_path)
    for i, t in enumerate(decided):
        _decide(db, "s" * 64, t, f"c{i}")
    _decide(db, "o" * 64, STALL_NOW - pd.Timedelta(hours=10), "other")        # another sha's decision: not counted
    assert D.shadow_stalled(db, "s" * 64, since_ns=int(shadow_at.value), now=STALL_NOW) is stalled


def test_the_label_job_reports_a_stalled_shadow_ungated(tmp_path, monkeypatch):
    from goldbot.ops import geo_jobs, learning_contract
    from goldbot.research import geo_loop as gl
    from tests.test_geo_jobs import _ctx, _shadow_ptr
    _shadow_ptr(monkeypatch, tmp_path)                       # the shadow row written at ns 7 (1970): old, no decisions

    class _T:
        market_columns = ("x0",)
    monkeypatch.setattr(geo_jobs.gs, "load", lambda db, sha: object())
    monkeypatch.setattr(geo_jobs.GT.V1Trainer, "from_model", lambda *a, **k: _T())
    monkeypatch.setattr(gl, "shadow_check", lambda db, r, **k: gl.GeoRun(job="geo_shadow_check", status="ok"))
    out = geo_jobs.geo_label(_ctx(tmp_path), STALL_NOW)
    assert "shadow:no_decisions" in out["not_started"]
    mark = learning_contract.judge("geo_label", out, None, STALL_NOW)
    assert mark is not None and mark.status == "warn"
