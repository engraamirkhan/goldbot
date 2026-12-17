"""The nightly `arm_lifecycle` job's inputs for discovered learning arms
(docs/research/prereg-amendment-2026-11-18-discovered-arms.md 5.1 and section 4).

Section 4 (quant ruling 2026-11-18 Q6): "The stored `stop_dist`, `target_dist` and `max_hold_s` must equal
`arm_rules_spec.bracket(spec, bars closed <= decision_ns, t)`, recomputed from the bars, within 1e-9. Otherwise the
candidate is void." 5.1 (5): "A refused bracket (section 4) on 3 or more candidates, or on any taken candidate"
retires. Section 2.2: "Any change to the control's parameters after registration voids the arm ... and it retires."

So the job must hand the lifecycle read the engine's journal (`arm_registry_bracket_void`,
`arm_registry_control_changed`) and a recompute from the very minutes the engine held at the decision (its own stored
minutes, point in time, in the engine's window: Wilder ATR depends on where its window starts). Every store, state
dir and registry is a temp copy; the minutes are the engine harness's synthetic ticks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.data.store import Store
from goldbot.db import Database
from goldbot.engine import arm_registry as AR
from goldbot.engine import broker_bars, exploration
from goldbot.ops.accounts import load_accounts
from goldbot.research import arm_integrity as I
from goldbot.research import arm_lifecycle as L
from goldbot.research import arm_rules_spec as S
from tests.test_arm_lifecycle import _disc_obs, _obs
from tests.test_discovered_arm_registration import _engine_with, _ex, arm_rows, env, register
from tests.test_exploration_engine import CLOSE, _at
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)

# ruling 2026-12-16 section 4: the discovered-arm machinery runs with the hot-load evidence refusal lifted
pytestmark = pytest.mark.usefixtures("hot_learning_evidence_lifted")

__all__ = ["env"]                       # the registration fixture, shared with test_discovered_arm_registration

HOST = {"icm-probe": ("icm", "XAUUSD")}
NIGHT = CLOSE + pd.Timedelta(days=1)


@pytest.fixture(autouse=True)
def _engine_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine harness holds about 2,600 minutes; the arm's window is capped below that (engine and night alike:
    both read `exploration.lookback`), so a whole window exists and `window_incomplete` is not what is tested."""
    monkeypatch.setattr(exploration, "LOOKBACK_MAX_1M", 2000)


def _stored(tmp_path: Path, minutes: pd.DataFrame) -> Store:
    """The engine's minutes as its history writer stores them (`bars_1m_live`, source = broker, written live), and
    the broker's M1 of the same minutes as the nightly reconcile pulls it (`bars_1m_broker`, source = account)."""
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", minutes.assign(available_utc=pd.to_datetime(minutes["visible_at"], utc=True)
                                                + pd.Timedelta(seconds=1)), source="icm", symbol="XAUUSD")
    _broker_m1(store, minutes)
    return store


def _broker_m1(store: Store, minutes: pd.DataFrame) -> None:
    store.append("bars_1m_broker", minutes.assign(available_utc=CLOSE + pd.Timedelta(hours=4)),
                 source="icm-probe", symbol="XAUUSD")


def _engine_bracket(env: dict[str, Any], tmp_path: Path) -> tuple[Any, Any, S.Bracket]:
    """(engine, its learning arm, the bracket the engine checks the arm's signal at CLOSE against)."""
    eng, pb, p = _engine_with(env, tmp_path)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    arm = _ex(eng).arms[p.reg.arm_id]
    engine = AR.decision_bracket(eng.bars_1m, arm.spec, CLOSE)
    assert engine is not None
    return eng, arm, engine


# ---------------------------------------------------------------- bar parity (section 4, Q6)
def test_the_nightly_recompute_from_the_engines_stored_minutes_equals_the_engines_bracket_for_the_same_candidate(
        env, tmp_path):
    eng, arm, engine = _engine_bracket(env, tmp_path)
    store = _stored(tmp_path, eng.bars_1m)
    night = I.stored_recompute(store, HOST, now=NIGHT)
    got = night(arm.spec, {"account_id": "icm-probe", "decision_utc": CLOSE})
    assert got == engine                                       # exactly, not within a tolerance
    s = exploration.Pending(arm_id=arm.arm_id, side=1, bar_ts=CLOSE, stop_usd=got.stop_dist,
                            target_usd=got.target_dist, hold_bars=got.max_hold_s // 3600)
    assert AR.bracket_refusal(eng, arm, s, CLOSE + pd.Timedelta(seconds=2)) is None
    row = {"stop_dist": engine.stop_dist, "target_dist": engine.target_dist, "max_hold_s": engine.max_hold_s,
           "decision_ns": int(CLOSE.value), "recorded_ns": int(CLOSE.value) + 1_000_000_000, "entry_ns": None}
    assert S.bracket_void(row, got) is None                    # the engine's candidate stands at night


def test_minutes_stored_after_the_decision_are_not_read_by_the_nightly_recompute(env, tmp_path):
    """Point in time: minutes after the decision, in the store by night, change nothing (T6 through the store)."""
    eng, arm, engine = _engine_bracket(env, tmp_path)
    later = eng.bars_1m.tail(30).copy()
    later["ts_utc"] = pd.to_datetime(later["ts_utc"], utc=True) + pd.Timedelta(hours=2)
    later["visible_at"] = later["ts_utc"] + pd.Timedelta(minutes=1)
    for c in ("bid_open", "bid_high", "bid_low", "bid_close", "ask_open", "ask_high", "ask_low", "ask_close"):
        later[c] = later[c] * 1.05
    store = _stored(tmp_path, pd.concat([eng.bars_1m, later], ignore_index=True))
    night = I.stored_recompute(store, HOST, now=NIGHT)
    assert night(arm.spec, {"account_id": "icm-probe", "decision_utc": CLOSE}) == engine


def test_another_window_gives_another_wilder_atr_so_the_window_must_be_the_engines(env, tmp_path):
    """Why the window matters: Wilder ATR depends on where its window starts. The same minutes cut shorter give
    another bracket, which would void a bracket the engine rightly accepted."""
    eng, arm, engine = _engine_bracket(env, tmp_path)
    got = exploration.arm_bars(eng.bars_1m[eng.bars_1m["visible_at"] <= CLOSE], arm.spec, CLOSE)
    assert got is not None
    shorter = S.bracket(S.spec_of(arm.spec), got[0].tail(20).reset_index(drop=True), CLOSE)
    assert shorter is not None and S.bracket_mismatch(shorter, engine) is not None


def test_a_window_minute_the_engine_replaced_after_the_decision_leaves_the_candidate_unrecomputable_not_refused(
        env, tmp_path):
    """The engine decides on a sampled minute when the broker's bar is late and replaces it within GIVE_UP; the store
    keeps only the last copy. A replacement logged (`broker_bar_replaced`) within REPLACE_SPAN before the decision
    means the store no longer shows what the engine held: no recompute (void for the read, never a refusal)."""
    eng, arm, engine = _engine_bracket(env, tmp_path)
    held = eng.bars_1m[eng.bars_1m["visible_at"] <= CLOSE]
    at = {"account_id": "icm-probe", "decision_utc": CLOSE}

    def replaced(tmp: Path, back: int) -> tuple[Store, pd.DataFrame]:
        """The engine's minutes with the one `back` minutes before CLOSE replaced by the broker's (a wider range
        than sampled), the store holding only that last copy, written as live."""
        i = held.index[-back]
        revised = eng.bars_1m.copy()
        for c in ("bid_high", "ask_high"):
            revised.loc[i, c] = revised.loc[i, c] + 25.0
        return _stored(tmp, revised), revised.loc[[i]]

    store, minute = replaced(tmp_path / "near", 3)              # a minute of the decision bar
    blind = I.stored_recompute(store, HOST, now=NIGHT)(arm.spec, at)
    assert blind is not None and blind != engine                 # the hazard is real: not what the engine held
    _replaced_event(store, minute)
    assert I.stored_recompute(store, HOST, now=NIGHT)(arm.spec, at) == I.REPLACED_MINUTE
    # a minute replaced more than REPLACE_SPAN before the decision was replaced before it: the stored copy is the
    # one the engine held, so the night recomputes from it
    back = int(I.REPLACE_SPAN / pd.Timedelta(minutes=1)) + 2
    store, minute = replaced(tmp_path / "far", back)
    _replaced_event(store, minute)
    expected = AR.decision_bracket(pd.concat([held.drop(index=minute.index), minute]).sort_values("ts_utc"),
                                   arm.spec, CLOSE)
    assert expected is not None and expected != engine
    assert I.stored_recompute(store, HOST, now=NIGHT)(arm.spec, at) == expected


def _replaced_event(store: Store, minute: pd.DataFrame, detail: str = "1 minute(s) replaced") -> None:
    """The engine's dq row for a replaced minute (`broker_bars._replace`: ts_utc = the minute)."""
    store.append("dq_events", pd.DataFrame([{"ts_utc": pd.Timestamp(minute["ts_utc"].iloc[0]),
                                             "check": broker_bars.REPLACED, "severity": "warning",
                                             "detail": detail}]),
                 source="icm-probe", symbol="XAUUSD", dedupe=False)


def test_the_replacement_span_covers_the_engines_give_up_and_one_rates_call():
    assert I.REPLACE_SPAN >= broker_bars.GIVE_UP + pd.Timedelta(minutes=broker_bars.FETCH_N + 1)


def _flagged_store(tmp: Path, minutes: pd.DataFrame, i: Any, written: pd.Timestamp, *,
                   flag: bool = True) -> Store:
    """The engine's minutes as stored live, minute `i` the broker's replacement (`broker_bars._replace` ->
    `history.queue_minutes`: flagged `replaced`, written at `written`)."""
    rows = minutes.assign(available_utc=pd.to_datetime(minutes["visible_at"], utc=True) + pd.Timedelta(seconds=1),
                          replaced=False)
    rows.loc[i, "replaced"], rows.loc[i, "available_utc"] = flag, written
    store = Store(tmp / "data")
    store.append("bars_1m_live", rows, source="icm", symbol="XAUUSD")
    _broker_m1(store, minutes)
    return store


def test_a_replacement_logged_near_the_decision_but_stored_before_it_is_recomputed_not_voided(env, tmp_path):
    """The dq event (`broker_bar_replaced`: its ts the first replaced minute, its detail the count and the largest
    close change) says that minutes were replaced, never when. The stored copy says when: flagged `replaced`, with
    its write time, which is after the engine swapped the bar in. Written before the decision, the engine held the
    broker's bar, so the night recomputes from it; written after, K1 voids. Only an event the store cannot show
    (no flagged copy of its minute, fewer flagged minutes than it counts, a detail that does not parse) voids."""
    eng, arm, engine = _engine_bracket(env, tmp_path)
    held = eng.bars_1m[eng.bars_1m["visible_at"] <= CLOSE]
    at = {"account_id": "icm-probe", "decision_utc": CLOSE}
    i = held.index[-3]                                          # a minute of the decision bar, inside REPLACE_SPAN
    revised = eng.bars_1m.copy()
    for c in ("bid_high", "ask_high"):
        revised.loc[i, c] = revised.loc[i, c] + 25.0
    expected = AR.decision_bracket(revised, arm.spec, CLOSE)
    assert expected is not None and expected != engine

    before = _flagged_store(tmp_path / "before", revised, i, CLOSE - pd.Timedelta(seconds=30))
    _replaced_event(before, revised.loc[[i]])
    assert I.stored_recompute(before, HOST, now=NIGHT)(arm.spec, at) == expected

    after = _flagged_store(tmp_path / "after", revised, i, CLOSE + pd.Timedelta(seconds=30))
    _replaced_event(after, revised.loc[[i]])
    assert I.stored_recompute(after, HOST, now=NIGHT)(arm.spec, at) == I.REPLACED_MINUTE

    two = _flagged_store(tmp_path / "two", revised, i, CLOSE - pd.Timedelta(seconds=30))
    _replaced_event(two, revised.loc[[i]], detail="2 minute(s) from sampled ticks replaced by the broker's bars")
    assert I.stored_recompute(two, HOST, now=NIGHT)(arm.spec, at) == I.REPLACED_MINUTE     # one of two not shown

    vague = _flagged_store(tmp_path / "vague", revised, i, CLOSE - pd.Timedelta(seconds=30))
    _replaced_event(vague, revised.loc[[i]], detail="minutes replaced")
    assert I.stored_recompute(vague, HOST, now=NIGHT)(arm.spec, at) == I.REPLACED_MINUTE   # fails closed

    bare = _flagged_store(tmp_path / "bare", revised, i, CLOSE - pd.Timedelta(seconds=30), flag=False)
    _replaced_event(bare, revised.loc[[i]])
    assert I.stored_recompute(bare, HOST, now=NIGHT)(arm.spec, at) == I.REPLACED_MINUTE    # a pre-flag store


def test_the_night_reads_the_count_of_the_replacement_event_the_engine_writes(monkeypatch):
    """The count is parsed from the engine's own detail text (`broker_bars._replace`), so a change to that text
    fails here, not silently at night (an unparseable detail voids)."""
    t = pd.Timestamp("2026-11-10 10:00", tz="UTC")
    cols = {"bid_open": 1.0, "bid_high": 1.0, "bid_low": 1.0, "bid_close": 1.0, "ask_open": 1.1, "ask_high": 1.1,
            "ask_low": 1.1, "ask_close": 1.1, "tick_count": 1, "spread_mean": 0.1, "spread_max": 0.1}
    mine = pd.DataFrame([{"ts_utc": t + pd.Timedelta(minutes=k), "visible_at": t + pd.Timedelta(minutes=k + 1),
                          **cols} for k in range(3)])
    eng = type("E", (), {"bars_1m": mine, "_dq_pending": [], "_resamplers": {}, "_ctx_cache": {},
                         "_bars_clean": None})()
    bb = broker_bars.BrokerBars()
    bb.fallback = set(pd.DatetimeIndex(mine["ts_utc"][:2]))
    monkeypatch.setattr("goldbot.engine.history.queue_minutes", lambda eng, done: None)
    broker_bars._replace(eng, bb, mine.iloc[:2].assign(bid_close=1.05, bid_high=1.05))
    [ev] = [e for e in eng._dq_pending if e.check == broker_bars.REPLACED]
    assert ev.ts_utc == t and I.replaced_count(ev.detail) == 2
    assert I.replaced_count("minutes replaced") is None and I.replaced_count(None) is None


def test_unreadable_replacement_events_leave_every_candidate_of_the_account_unrecomputable(env, tmp_path,
                                                                                           monkeypatch):
    eng, arm, _ = _engine_bracket(env, tmp_path)
    store = _stored(tmp_path, eng.bars_1m)
    real = store.read

    def read(table: str, **kw: Any) -> pd.DataFrame:
        if table == "dq_events":
            raise OSError("unreadable")
        return real(table, **kw)
    monkeypatch.setattr(store, "read", read)
    night = I.stored_recompute(store, HOST, now=NIGHT)
    assert night(arm.spec, {"account_id": "icm-probe", "decision_utc": CLOSE}) == I.DQ_UNREADABLE


# ---------------------------------------------------------------- the nightly job acts on the engine's journal
SLOT = pd.Timestamp("2026-11-25 06:25", tz="UTC")


def _ctx(env: dict[str, Any], store: Store) -> Any:
    from goldbot.config import load_settings
    return type("Ctx", (), {"settings": load_settings(), "state_dir": env["state_dir"], "store": store,
                            "accounts": list(load_accounts(env["accounts_path"], logins=False).values())})()


def _journal(store: Store, account: str, action: str, arm_id: str, ts: pd.Timestamp, **detail: Any) -> None:
    """One engine journal row, as `Engine.flush_journal` writes it."""
    store.append("decisions", pd.DataFrame([{"ts_utc": ts, "account_id": account, "agent_id": "explore:" + arm_id,
                                             "action": action, "p": None, "mult": None, "proposal_id": None,
                                             "detail": json.dumps({"arm": arm_id, **detail})}]),
                 source=account, symbol="XAUUSD", dedupe=False)


def _status(state: Path) -> list[tuple[str, str]]:
    with Database.open(str(state), "aux").connection() as conn:
        return [(str(a), str(r)) for a, r in conn.execute("SELECT arm_id, rule FROM exploration_arm_status")]


def test_the_nightly_job_retires_a_discovered_arm_on_a_journalled_control_change(env, tmp_path):
    from goldbot.ops import jobs
    p = register(env)
    store = Store(tmp_path / "data")
    _journal(store, "icm-demo", AR.CONTROL_CHANGED, p.reg.arm_id, pd.Timestamp("2026-11-24 03:00", tz="UTC"),
             control=p.reg.arm_id + "C", why="changed after registration")
    out = jobs.arm_lifecycle(_ctx(env, store), SLOT)
    [r] = [x for x in L.reads_of(Database.open(str(env["state_dir"]), "aux"), "2026-11-24")
           if x.arm_id == p.reg.arm_id and x.broker == "icm"]
    assert r.decision == "RETIRE" and "control changed" in r.reason and r.void_from is not None, out
    assert any(a == p.reg.arm_id and "control changed" in rule for a, rule in _status(env["state_dir"]))


def test_the_nightly_job_retires_a_discovered_arm_on_a_bracket_void_the_engine_journalled_at_the_entry(env, tmp_path,
                                                                                               monkeypatch):
    from goldbot.ops import jobs
    p = register(env)
    arm_id = p.reg.arm_id
    obs = _disc_obs(_obs(0.0, arm_id=arm_id, control=arm_id + "C", days=2, end="2026-11-24"), arm_id=arm_id)
    obs["account_id"] = "icm-demo"
    taken = obs[(obs["arm_id"] == arm_id) & obs["taken"]].iloc[0]
    monkeypatch.setattr(L, "read_obs", lambda *a, **k: obs)
    store = Store(tmp_path / "data")
    _journal(store, "icm-demo", AR.BRACKET_VOID, arm_id, taken["decision_utc"] + pd.Timedelta(seconds=2),
             bar=taken["decision_utc"].isoformat(), why="bracket_mismatch")
    jobs.arm_lifecycle(_ctx(env, store), SLOT)
    [r] = [x for x in L.reads_of(Database.open(str(env["state_dir"]), "aux"), "2026-11-24") if x.arm_id == arm_id and x.broker == "icm"]
    assert r.decision == "RETIRE" and r.kill == I.ENGINE_VOID_KILL and r.n_bracket_void >= 1
    assert any(a == arm_id and "bracket integrity" in rule for a, rule in _status(env["state_dir"]))


def test_an_unreadable_journal_holds_a_discovered_arm_as_unverified_never_evidence(env, tmp_path, monkeypatch):
    from goldbot.ops import jobs
    p = register(env)
    store = Store(tmp_path / "data")
    real = store.read

    def read(table: str, **kw: Any) -> pd.DataFrame:
        if table == "decisions":
            raise OSError("unreadable")
        return real(table, **kw)
    monkeypatch.setattr(store, "read", read)
    jobs.arm_lifecycle(_ctx(env, store), SLOT)
    [r] = [x for x in L.reads_of(Database.open(str(env["state_dir"]), "aux"), "2026-11-24")
           if x.arm_id == p.reg.arm_id and x.broker == "icm"]
    assert r.decision == "HOLD" and r.unverified and not r.validated and "journal" in r.reason


def test_the_journal_is_read_from_the_earliest_discovered_arm_registration_on(env, tmp_path):
    p = register(env)
    store = Store(tmp_path / "data")
    _journal(store, "icm-demo", AR.CONTROL_CHANGED, p.reg.arm_id, pd.Timestamp("2026-11-01", tz="UTC"))   # before since
    _journal(store, "icm-demo", "exploration:sent", p.reg.arm_id, pd.Timestamp("2026-11-24", tz="UTC"))  # not read
    _journal(store, "icm-demo", AR.BRACKET_VOID, p.reg.arm_id, pd.Timestamp("2026-11-24", tz="UTC"), bar="x")
    from goldbot.research.arms import Arm
    arm = Arm.model_validate(json.loads(arm_rows(env)[0].row))
    got = I.integrity_inputs(store, {"icm-demo": ("icm", "XAUUSD")}, [arm], now=SLOT)
    assert got.journal is not None and got.recompute is not None and got.hosts is not None
    assert list(got.journal["action"]) == [AR.BRACKET_VOID]
    assert got.hosts["icm-demo"].journal_why is None                       # coverage reads every row, not only voids
    assert len(got.hosts["icm-demo"].days) == 1
    assert I.integrity_inputs(store, {"icm-demo": ("icm", "XAUUSD")}, [], now=SLOT) == I.NightInputs()


def test_the_night_reads_the_engines_whole_minute_memory():
    """READ_DAYS of minutes before the earliest registration cover the engine's whole 1m memory (about 62 trading
    days), so no learning timeframe's window is read shorter at night than the engine read it."""
    from goldbot.engine.runner import EngineConfig
    assert I.ENGINE_MINUTES == EngineConfig.model_fields["max_bars_in_memory"].default
    assert I.READ_DAYS * 23 * 60 * 5 / 7 >= I.ENGINE_MINUTES


def test_the_nightly_job_passes_every_configured_account_on_a_live_key_as_a_sharer(env, tmp_path, monkeypatch):
    """Quant re-check of 5a9c15ba (fails open): `hosts` holds only the demo probe_only exploring accounts, but any
    account on the same (broker, symbol) live key writes the minutes the night reads (a live account once unlocked, a
    demo re-roled off probe_only, exploration off). Quant and code review of 6fec4099 (A): a disabled account wrote
    inside READ_DAYS too, so every configured account counts, enabled or not, and the job hands the night every
    account's key (`keys`) so dq_events evidence from an account on no configured key is read as well."""
    from goldbot.ops import jobs
    register(env)
    ctx = _ctx(env, Store(tmp_path / "data"))
    demo = next(a for a in ctx.accounts if a.account_id == "icm-demo")
    other = demo.model_copy(update={"account_id": "icm-live-x", "mode": "live", "probe_only": False})
    off = demo.model_copy(update={"account_id": "icm-off", "probe_only": False,
                                  "exploration": demo.exploration.model_copy(update={"enabled": False})})
    elsewhere = demo.model_copy(update={"account_id": "vantage-x", "broker": "vantage", "symbol": "XAUUSD+"})
    disabled = demo.model_copy(update={"account_id": "icm-disabled", "enabled": False})
    ctx.accounts = [*ctx.accounts, other, off, elsewhere, disabled]
    seen: dict[str, Any] = {}

    def spy(store: Any, hosts: Any, arms: Any, **kw: Any) -> I.NightInputs:
        seen.update(hosts=dict(hosts), **kw)
        return I.NightInputs()
    monkeypatch.setattr(I, "integrity_inputs", spy)
    jobs.arm_lifecycle(ctx, SLOT)
    assert "icm-live-x" not in seen["hosts"] and "icm-off" not in seen["hosts"]
    assert {"icm-live-x", "icm-off", "icm-disabled"} <= set(seen["sharers"]["icm-demo"])
    assert seen["keys"]["icm-disabled"] == ("icm", "XAUUSD") and seen["keys"]["vantage-x"] == ("vantage", "XAUUSD+")
    assert "vantage-x" not in seen["sharers"]["icm-demo"] and "icm-demo" not in seen["sharers"]["icm-demo"]


def test_a_sharer_outside_the_hosts_with_a_late_unreplaced_minute_voids_and_unreadable_stays_unverified(
        env, tmp_path, monkeypatch):
    eng, arm, _ = _engine_bracket(env, tmp_path)
    store = _stored(tmp_path, eng.bars_1m)
    stamp = pd.DatetimeIndex([pd.Timestamp(eng.bars_1m["ts_utc"].iloc[-60])]).tz_convert("UTC")
    detail = (f"1 minute(s) {stamp[0]}..{stamp[0]} from sampled ticks: the broker's 1m bar was late or missing; "
              "replaced when it arrives")
    store.append("dq_events", pd.DataFrame({"ts_utc": stamp, "check": [I.BAR_LATE], "severity": ["warning"],
                                            "detail": [detail]}), source="icm-live-x", symbol="XAUUSD", dedupe=False)
    row = {"account_id": "icm-probe", "decision_utc": CLOSE}
    elsewhere = {**HOST, "icm-live-x": ("other", "XAUUSD")}
    assert I.stored_recompute(store, HOST, now=NIGHT, keys=elsewhere)(arm.spec, row) != I.SAMPLED_MINUTE  # other key
    shared = {"icm-probe": ("icm-live-x",)}
    assert I.stored_recompute(store, HOST, now=NIGHT, sharers=shared)(arm.spec, row) == I.SAMPLED_MINUTE
    real = store.read

    def read(table: str, **kw: Any) -> pd.DataFrame:
        if table == "dq_events" and kw.get("source") == "icm-live-x":
            raise OSError("unreadable")
        return real(table, **kw)
    monkeypatch.setattr(store, "read", read)
    assert I.stored_recompute(store, HOST, now=NIGHT, sharers=shared)(arm.spec, row) == I.DQ_UNREADABLE
