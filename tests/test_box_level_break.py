"""box-learn-v1 demo take-all arms (docs/research/prereg-2026-12-15-box-learn-v1.md section A4; ADR 0125 sections 3
and 4a, round DR): the `box_level_break` rule, its replay-only random-ladder twin `box_level_control`, the `bxl`
bracket (a wide disaster stop D_T = k x ATR14 of the arm's timeframe, the next box as target, a time exit), the
level-touch entry (`engine/level_touch.py`: armed at the broken edge for `entry_ttl_bars`, sent at the close of the
first 1m bar whose ask (long) / bid (short) went at least one tick through it) and the per-account lot setting."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml

from goldbot.data.calendar import SessionTable
from goldbot.data.resample import resample_bars, ticks_to_1m
from goldbot.data.store import Store
from goldbot.data.synthetic import synthetic_ticks
from goldbot.engine import exploration, level_touch
from goldbot.execution.broker import Tick
from goldbot.features import smc_replica as smc
from goldbot.ops import accounts as acc_mod
from goldbot.research import arm_rules as R
from goldbot.research import arm_rules_box_level as B
from goldbot.research import arm_rules_redbox as X
from goldbot.research import arms as A
from tests.test_exploration_engine import CLOSE, _at, _engine, _sent

NO = np.zeros(0, dtype=np.int64)
ROOT = Path(__file__).resolve().parents[1]
HOLD = {"15m": 96, "1h": 48, "4h": 24}
TFS: tuple[A.Timeframe, ...] = ("15m", "1h", "4h")
END = "2027-02-02T22:00:00Z"
ARMS = {"BXL15": "15m", "BXL1H": "1h", "BXL4H": "4h"}
TWINS = {"BXL15": "BXLC15", "BXL1H": "BXLC1H", "BXL4H": "BXLC4H"}
TICK = 0.01


def _params(tf: str, **kw: Any) -> dict[str, Any]:
    return {"per_trade_bracket": "bxl", "entry_mode": "level_touch", "entry_ttl_bars": 4,
            "disaster_atr": B.DISASTER_ATR[tf], "target": "next_box", "hold_bars": HOLD[tf], "min_stop_usd": 1.0,
            "end_utc": END, **kw}


def _arm(tf: A.Timeframe = "15m", rule: str = "box_level_break", arm_id: str = "BXX", **kw: Any) -> A.Arm:
    return A.Arm(id=arm_id, rule=rule, timeframe=tf, params=_params(tf, **kw))


def _ladders(n: int, tops: list[float], bots: list[float]) -> list[tuple[np.ndarray, np.ndarray]]:
    return [(np.array(tops, float), np.array(bots, float))] * n


@pytest.fixture(scope="module")
def b1() -> pd.DataFrame:
    return ticks_to_1m(synthetic_ticks("2023-08-01", "2023-12-20", ticks_per_minute=1, seed=7))


def _ctx(b1: pd.DataFrame, tf: str) -> R.RuleContext:
    return R.RuleContext(bars=resample_bars(b1, tf).reset_index(drop=True), b1=b1.reset_index(drop=True),
                         blackout_lo=NO, blackout_hi=NO)


# ------------------------------------------------------------------------------------------------ the rule
def test_a_body_close_through_a_box_top_arms_a_long_at_that_top_with_the_next_box_edge_beyond_it_as_target() -> None:
    c = np.array([99.0, 101.0])
    got = B.events(c, np.array([np.nan, 2.0]), _ladders(2, [100.0, 112.0], [97.0, 109.0]), 96, 3.0)
    [row] = got.to_dict("records")
    assert row["side"] == 1 and row["level"] == 100.0                  # the broken edge, not the close
    assert row["target_level"] == 109.0                                # the next box's near edge beyond the level
    assert row["risk_usd"] == pytest.approx(3.0 * 2.0)                 # D_T = k x ATR14, nothing structural
    assert row["target_r"] * row["risk_usd"] == pytest.approx(109.0 - 100.0)
    assert row["max_bars"] == 95 and row["atr"] == 2.0


def test_a_short_arms_at_the_broken_bottom_and_targets_the_nearest_edge_below_it() -> None:
    c = np.array([101.0, 99.0])
    got = B.events(c, np.array([1.0, 1.0]), _ladders(2, [102.0, 95.0], [100.0, 90.0]), 48, 2.5)
    [row] = got.to_dict("records")
    assert row["side"] == -1 and row["level"] == 100.0 and row["target_level"] == 95.0
    assert row["risk_usd"] == pytest.approx(2.5)


def test_a_break_with_no_box_beyond_the_level_is_armed_with_the_hold_as_its_only_exit() -> None:
    """Card A1: "If there is no next box, the event is recorded NO_NEXT_BOX and only the hold applies"; never skipped
    (take every break)."""
    c = np.array([99.0, 101.0])
    [row] = B.events(c, np.array([1.0, 1.0]), _ladders(2, [100.0], [97.0]), 96, 3.0).to_dict("records")
    assert row["skip"] is None and np.isnan(row["target_level"]) and row["target_r"] == X.NO_TARGET_R


@pytest.mark.parametrize(("tf", "k"), [("15m", 3.0), ("1h", 2.5), ("4h", 2.0)])
def test_the_disaster_stop_is_the_cards_multiple_of_atr14_on_the_arms_own_timeframe(b1, tf, k) -> None:
    from goldbot.features.technical import atr
    ctx = _ctx(b1, tf)
    got = R.RULE_FUNCS["box_level_break"](_arm(tf), ctx)
    assert len(got) > 0, "the fixture must give breaks, else the test is vacuous"
    a = atr(ctx.mid, 14).to_numpy(float)
    assert B.DISASTER_ATR[tf] == k
    np.testing.assert_allclose(got["risk_usd"].to_numpy(float), k * a[got["idx"].to_numpy(int)])
    assert (got["max_bars"] == HOLD[tf] - 1).all()
    assert {"level", "target_level", "atr", "mfi", "trend_swing", "box_height"} <= set(got.columns)


@pytest.mark.parametrize("tf", TFS)
@pytest.mark.parametrize("rule", ["box_level_break", "box_level_control"])
def test_appending_bars_never_changes_a_past_candidate(b1, tf, rule) -> None:
    """Prefix truncation: a decision on the close of bar t reads bars <= t only."""
    arm = _arm(tf, rule=rule, arm_id="BXLCX" if rule == "box_level_control" else "BXX")
    full = R.RULE_FUNCS[rule](arm, _ctx(b1, tf))
    cut = b1[b1["ts_utc"] < pd.Timestamp("2023-11-22", tz="UTC")]
    head = R.RULE_FUNCS[rule](arm, _ctx(cut, tf))
    assert len(head) > 0
    cols = ["idx", "side", "risk_usd", "target_r", "level", "target_level"]
    pd.testing.assert_frame_equal(full[full["idx"] < len(resample_bars(cut, tf)) - 1][cols].reset_index(drop=True),
                                  head[head["idx"] < len(resample_bars(cut, tf)) - 1][cols].reset_index(drop=True))


# ------------------------------------------------------------------------------------- live window = history (T3)
MINUTES = {"15m": 15, "1h": 60, "4h": 240}
DECISION = ("side", "risk_usd", "target_r", "level", "target_level")
N_T3 = 200                                              # BXL-LIVE-BOX-WINDOW: "at least 200 candidates per T and rule"


def _walk(tf: str, n: int = 2_600, seed: int = 11) -> pd.DataFrame:
    """Seeded decision bars of `tf` (store schema), each the range of 16 steps of a random walk. Its pivots come like
    gold's: now and then none for 20 to 45 bars, the stretches on which a short window has lost its boxes."""
    rng = np.random.default_rng([seed, MINUTES[tf]])
    x = 2000.0 + np.cumsum(rng.normal(0.0, 0.3 * np.sqrt(MINUTES[tf] / 15), n * 16)).reshape(n, 16)
    o, c = np.concatenate(([2000.0], x[:-1, -1])), x[:, -1]
    px = {"open": o, "high": np.maximum(x.max(1), o), "low": np.minimum(x.min(1), o), "close": c}
    ts = pd.date_range("2015-01-01", periods=n, freq=f"{MINUTES[tf]}min", tz="UTC")
    return pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=MINUTES[tf]),
                         **{f"{s}_{k}": v + off for s, off in (("bid", -0.1), ("ask", 0.1)) for k, v in px.items()},
                         "tick_count": rng.integers(20, 200, n).astype(float), "spread_mean": 0.2, "spread_max": 0.2})


def _bars_ctx(bars: pd.DataFrame) -> R.RuleContext:
    return R.RuleContext(bars=bars.reset_index(drop=True), b1=bars, blackout_lo=NO, blackout_hi=NO)


def _pivot_age(bars: pd.DataFrame) -> np.ndarray:
    """Bars since the last pivot was confirmed, at each bar."""
    m = R.mid(bars)
    ph, pl = smc.pivot_points(m["high"].to_numpy(float), m["low"].to_numpy(float),
                              smc.DEFAULT_PARAMS.sr_pivot_len)
    i = np.arange(len(m))
    return i - np.maximum.accumulate(np.where(np.isfinite(ph) | np.isfinite(pl), i, -1))


@pytest.mark.parametrize("tf", TFS)
def test_live_on_its_lookback_window_gives_the_history_candidate_for_the_arm_and_the_twin(tf, monkeypatch) -> None:
    """TWIN-PARITY T3: at a decision close the live-length window gives the full history's decision, the same presence,
    side, level and target and the same stop (Wilder's ATR forgets its start: 1e-9), for each rule on N_T3 history
    candidates and on every bar of a stretch without a pivot, where a short window has stale boxes or none (a break it
    invents counts). The boxes of a window are the replica's own, computed once for the two rules; the recorded
    review features are not part of the decision and are left out."""
    bars = _walk(tf)
    arms = {r: _arm(tf, rule=r, arm_id=i) for r, i in (("box_level_break", "BXX"), ("box_level_control", "BXLCX"))}
    monkeypatch.setattr(X, "_features", lambda bars, out: out)
    full = {r: R.RULE_FUNCS[r](a, _bars_ctx(bars)).set_index("idx") for r, a in arms.items()}
    [n] = {exploration.lookback(a) for a in arms.values()}
    warm = np.arange(len(bars)) >= 700                       # history itself is past its own warm-up, for any window
    quiet = np.flatnonzero(warm & (_pivot_age(bars) >= 17))
    at = set(quiet)
    for f in full.values():                                  # N_T3 of each rule's candidates, shared where they coincide
        broke = [t for t in f.index if warm[t]]
        assert len(set(broke) & set(quiet)) >= 5, "no break in a stretch without a pivot: a short window would pass"
        broke.sort(key=lambda t: (t not in at, not all(t in g.index for g in full.values()), t))
        at |= set(broke[:N_T3])
    boxes, wrong, compared = X._boxes, [], dict.fromkeys(arms, 0)
    for t in sorted(int(x) for x in at):
        win = _bars_ctx(bars.iloc[t - n + 1:t + 1])
        assert B.window_refusal(win.mid) is None, f"bar {t} refused: this window should hold the channel state"
        got = boxes(win.mid)
        monkeypatch.setattr(X, "_boxes", lambda _, got=got: got)
        for rule, arm in arms.items():
            live = R.RULE_FUNCS[rule](arm, win).set_index("idx")
            here, there = n - 1 in live.index, t in full[rule].index
            compared[rule] += there
            if here != there:
                wrong.append((rule, t, "live only" if here else "history only"))
            elif there and not all(live.loc[n - 1, k] == pytest.approx(full[rule].loc[t, k], rel=1e-9, abs=0.0,
                                                                       nan_ok=True) for k in DECISION):
                wrong.append((rule, t, "another side, stop or target"))
    assert min(compared.values()) >= N_T3
    assert not wrong, f"{len(wrong)} of {compared} candidates ({len(quiet)} quiet bars) differ: {wrong}"


def _state(bars: pd.DataFrame) -> tuple[tuple[float, ...], tuple[float, ...]]:
    tops, bots = X._boxes(R.mid(bars))[-1]
    return tuple(tops), tuple(bots)


def test_the_boxes_are_exact_once_the_last_pivot_has_its_whole_context_and_not_one_bar_sooner() -> None:
    """CHANNEL_BARS is derived, not a guessed margin: the last recompute reads the pivots confirmed in the 300 bars before
    it, the oldest of which needs 10 bars more. A window whose last pivot has exactly that many bars gives the history's
    boxes on every pivot; one bar fewer loses that oldest pivot on some."""
    bars = _walk("15m")
    trace = X._boxes(R.mid(bars))
    pivots = np.flatnonzero(_pivot_age(bars) == 0)
    pivots = pivots[pivots >= 700][:120]
    full = [(tuple(trace[p][0]), tuple(trace[p][1])) for p in pivots]
    n = B.CHANNEL_BARS
    assert n == 311
    assert [_state(bars.iloc[p - n + 1:p + 1]) for p in pivots] == full
    assert [_state(bars.iloc[p - n + 2:p + 1]) for p in pivots] != full


def test_a_window_is_refused_unless_a_pivot_was_confirmed_after_the_channel_context_filled() -> None:
    """The window's first bar may be built from part of its minutes, so it does not count towards the context."""
    bars = _walk("15m")
    p = int(np.flatnonzero((_pivot_age(bars) == 0) & (np.arange(len(bars)) >= 700))[0])
    ok, short = (R.mid(bars.iloc[p - k + 1:p + 1]).reset_index(drop=True) for k in (B.CHANNEL_BARS + 1, B.CHANNEL_BARS))
    assert B.window_refusal(ok) is None
    assert B.window_refusal(short) == B.PIVOT_TOO_EARLY
    assert B.window_refusal(ok.iloc[:0]) == B.window_refusal(ok.iloc[-300:].iloc[:8]) == B.NO_PIVOT
    ramp = ok.assign(**{k: 2000.0 + np.arange(len(ok)) for k in ("open", "high", "low", "close")})
    assert B.window_refusal(ramp) == B.NO_PIVOT               # a one-way market confirms no pivot at all


def test_the_engines_minute_memory_holds_the_whole_lookback_on_every_timeframe() -> None:
    """`exploration.lookback` clips a rule's bars to the engine's 1m memory without a word: a clip would bring the short
    window back on 4h, the timeframe with the fewest bars in memory."""
    for tf in TFS:
        for rule in B.BOX_LEVEL_RULES:
            got = exploration.lookback(_arm(tf, rule=rule))
            assert got == B.LOOKBACK_BARS[rule] == 375 and got * MINUTES[tf] <= exploration.LOOKBACK_MAX_1M


@pytest.mark.parametrize("tf", TFS)
def test_the_window_the_engine_slices_from_its_memory_gives_the_history_decision(tf) -> None:
    """The engine's own supply: 90 000 1m bars, `exploration.arm_bars` (minutes counted in rows, a first bar that may
    start inside a bar, the daily break): at 4h too, where the memory bounds the window, it holds the lookback."""
    days = {"15m": 25, "1h": 60, "4h": 130}[tf]
    minutes = ticks_to_1m(synthetic_ticks("2024-01-02", str(pd.Timestamp("2024-01-02") + pd.Timedelta(days=days))[:10],
                                          ticks_per_minute=1, seed=3))
    bars = resample_bars(minutes, tf).reset_index(drop=True)
    arm = _arm(tf)
    full = R.RULE_FUNCS["box_level_break"](arm, _bars_ctx(bars)).set_index("idx")
    full = full[full.index >= B.LOOKBACK_BARS["box_level_break"] + 60].tail(12)
    assert len(full) == 12
    for t, row in full.iterrows():
        close = pd.Timestamp(bars["visible_at"].iloc[int(t)])                                # type: ignore[call-overload]
        memory = minutes[minutes["visible_at"] <= close].tail(exploration.LOOKBACK_MAX_1M).reset_index(drop=True)
        got = exploration.arm_bars(memory, arm, close)
        assert got is not None and len(got[0]) >= B.LOOKBACK_BARS["box_level_break"]
        ctx = _bars_ctx(got[0])
        assert B.window_refusal(ctx.mid) is None
        live = R.RULE_FUNCS["box_level_break"](arm, ctx).set_index("idx")
        for k in DECISION:
            assert live.loc[len(got[0]) - 1, k] == pytest.approx(row[k], rel=1e-9, nan_ok=True), (t, k)


def test_no_candidate_is_decided_at_or_after_the_rows_end(b1) -> None:
    ctx = _ctx(b1, "1h")
    got = R.RULE_FUNCS["box_level_break"](_arm("1h", end_utc="2023-10-01T00:00:00Z"), ctx)
    assert len(got) and (ctx.close_ts[got["idx"].to_numpy(int)] < pd.Timestamp("2023-10-01", tz="UTC")).all()


def test_the_twin_runs_the_same_construction_on_the_seeded_random_ladder(b1) -> None:
    ctx = _ctx(b1, "15m")
    arm, twin = R.RULE_FUNCS["box_level_break"](_arm("15m"), ctx), \
        R.RULE_FUNCS["box_level_control"](_arm("15m", rule="box_level_control", arm_id="BXLCX"), ctx)
    assert len(twin) > 0 and not arm[["idx", "level"]].equals(twin[["idx", "level"]])
    assert twin["skip"].isna().all()                  # armed like the arm; the engine records it, never sends it


@pytest.mark.parametrize("bad", [{"disaster_atr": 2.0}, {"hold_bars": 48}, {"max_stop_usd": 40.0},
                                 {"entry_mode": "market"}, {"entry_ttl_bars": 0}, {"per_trade_bracket": "redbox"}])
def test_a_row_off_the_cards_bracket_is_refused_at_load(bad) -> None:
    with pytest.raises(ValueError):
        _arm("15m", **bad)


def test_a_row_on_a_timeframe_the_card_does_not_run_is_refused_at_load() -> None:
    with pytest.raises(ValueError):
        A.Arm(id="BXX", rule="box_level_break", timeframe="5m", params=_params("15m"))


# ------------------------------------------------------------------------------------------------ the fill rule
def _bar(start: pd.Timestamp, **px: float) -> dict[str, Any]:
    mid = px.pop("mid")
    row = {"ts_utc": start, "visible_at": start + pd.Timedelta(minutes=1), "tick_count": 10.0,
           "spread_mean": 0.2, "spread_max": 0.2}
    for side, off in (("bid", -0.1), ("ask", 0.1)):
        for k in ("open", "high", "low", "close"):
            row[f"{side}_{k}"] = mid + off
    row.update(px)
    return row


@pytest.mark.parametrize("side", [1, -1])
def test_a_bare_touch_of_the_level_is_no_fill_and_one_tick_through_it_is(side) -> None:
    lv = 100.0
    k = "ask_low" if side > 0 else "bid_high"
    at = pd.Timestamp("2025-03-04 20:00", tz="UTC")
    assert not level_touch.touched(_bar(at, mid=lv + side * 2, **{k: lv}), side, lv, TICK)
    assert not level_touch.touched(_bar(at, mid=lv + side * 2, **{k: lv - side * 0.005}), side, lv, TICK)
    assert level_touch.touched(_bar(at, mid=lv + side * 2, **{k: lv - side * TICK}), side, lv, TICK)
    assert level_touch.touched(_bar(at, mid=lv + side * 2, **{k: lv - side * 3.0}), side, lv, TICK)


# ------------------------------------------------------------------------------------------------ in the engine
def _boxes_at_last_close(monkeypatch: pytest.MonkeyPatch, exact: bool = True) -> None:
    """The last bar's close breaks a box (level half-way between the last two closes) and a second box lies $4 beyond
    the close in the trade direction; ATR14 is $1. The boxes are given, so the window check (the test engine holds two
    days of minutes) is answered too, unless `exact` is False."""
    if exact:
        monkeypatch.setattr(B, "window_refusal", lambda mid: None)
    def boxes(bars: pd.DataFrame) -> list[tuple[np.ndarray, np.ndarray]]:
        c = bars["close"].to_numpy(float)
        mid = (c[-2] + c[-1]) / 2.0
        if c[-1] >= c[-2]:
            tops, bots = np.array([mid, c[-1] + 5.0]), np.array([mid - 2.0, c[-1] + 4.0])
        else:
            tops, bots = np.array([mid + 2.0, c[-1] - 4.0]), np.array([mid, c[-1] - 5.0])
        return [(tops, bots)] * len(bars)
    monkeypatch.setattr(X, "_boxes", boxes)
    # a $1 ATR14 (the synthetic ticks' is about $12): D_T 15m = $3, inside the test account's risk per trade
    monkeypatch.setattr(B, "atr", lambda bars, n: pd.Series(1.0, index=bars.index))


def _engine_arm(arm_id: str, rule: str = "box_level_break", **kw: Any) -> exploration.Arm:
    spec = A.Arm(id=arm_id, rule=rule, timeframe="15m", params=_params("15m", **kw), max_open=2,
                 role="control" if rule == "box_level_control" else "strategy",
                 control_mode="replay_only" if rule == "box_level_control" else "broker")
    return exploration.Arm(spec=spec, style="intraday", control_share=0.01 if rule == "box_level_control" else None)


def _armed(eng: Any) -> dict[str, Any]:
    [row] = [d for d in eng.decisions if d.get("action") == level_touch.ARMED]
    return row


def _minute(eng: Any, pb: Any, start: pd.Timestamp, *, mid: float, touch: dict[str, float] | None = None,
            quote: tuple[float, float] | None = None) -> Tick:
    """One more complete 1m bar opening at `start`, then a pass 2 s after it closes (at `quote`, else its close)."""
    px: dict[str, float] = {"mid": mid, **(touch or {})}
    row = pd.DataFrame([_bar(start, **px)])
    eng.bars_1m = pd.concat([eng.bars_1m, row.astype(eng.bars_1m.dtypes.to_dict())], ignore_index=True)
    bid, ask = quote if quote is not None else (mid - 0.1, mid + 0.1)
    tick = Tick(ts_utc=start + pd.Timedelta(minutes=1, seconds=2), bid=bid, ask=ask)
    pb.on_tick(tick)
    eng._last_tick = tick
    eng._refresh_account(tick)
    exploration.on_pass(eng, tick)
    return tick


def _obs(eng: Any, cols: str) -> list[tuple[Any, ...]]:
    with eng.exploration.db.connection() as conn:
        return [tuple(r) for r in conn.execute(f"SELECT {cols} FROM exploration_obs").fetchall()]


def _through(side: int, level: float) -> dict[str, float]:
    return {"ask_low": level - TICK} if side > 0 else {"bid_high": level + TICK}


def _spy(eng: Any) -> list[Any]:
    seen: list[Any] = []
    check = eng.gate.check

    def spy(intent: Any, *a: Any, **kw: Any) -> Any:
        gd = check(intent, *a, **kw)
        seen.append((intent, gd))
        return gd

    eng.gate.check = spy
    return seen


@pytest.mark.parametrize(("arm_id", "rule"), [("BXL15", "box_level_break"), ("BXLC15", "box_level_control")])
def test_a_decision_on_a_window_without_a_late_enough_pivot_is_refused_and_journalled(tmp_path, monkeypatch, arm_id,
                                                                                      rule) -> None:
    """BXL-LIVE-BOX-WINDOW: "a decision without a pivot confirmed in the window is refused and journalled", never silently
    skipped. The engine holds two days of minutes here, fewer 15m bars than the channel state reads."""
    _boxes_at_last_close(monkeypatch, exact=False)            # there is a break on this close, and it is not trusted
    kw = {"control": "replay:BXL15"} if rule == "box_level_control" else {}
    eng, pb = _engine(tmp_path, [_engine_arm(arm_id, rule, **kw)], caps={arm_id: 100.0})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = [d for d in eng.decisions if d.get("action") == level_touch.WINDOW_REFUSED]
    assert row["arm"] == arm_id and row["tf"] == "15m" and row["ts"] == CLOSE.isoformat()
    assert row["reason"] == B.PIVOT_TOO_EARLY and row["needs"] == B.CHANNEL_BARS + 1
    assert row["bars"] < B.CHANNEL_BARS
    assert not [d for d in eng.decisions if d.get("action") == level_touch.ARMED]
    assert not seen and not _sent(eng) and not eng.exploration.level_watch      # type: ignore[union-attr]


LEGS = {"BXL15": "15m", "BXLC15": "15m", "BXL1H": "1h", "BXLC1H": "1h", "BXL4H": "4h", "BXLC4H": "4h"}


@pytest.fixture(scope="module")
def autumn() -> pd.DataFrame:
    """Gold's minutes as a complete broker feed has them, 2024-08-15 to 2025-01-10: the daily breaks, the weekends, the
    US/EU DST-gap week, Thanksgiving, Christmas and New Year."""
    m = ticks_to_1m(synthetic_ticks("2024-08-15", "2025-01-10", ticks_per_minute=1, seed=9))
    return m[SessionTable().expected_open(pd.DatetimeIndex(m["ts_utc"]))].reset_index(drop=True)


def _level_engine(tmp_path: Path, minutes: pd.DataFrame, legs: dict[str, str] = LEGS) -> Any:
    """An engine on IC Markets' clock (NY+7) with the six level rows, holding `minutes`, up to its memory."""
    arms = []
    for a, tf in legs.items():
        twin = a.startswith("BXLC")
        kw = {"control": "replay:" + a.replace("BXLC", "BXL")} if twin else {}
        arms.append(exploration.Arm(spec=A.Arm(
            id=a, rule="box_level_control" if twin else "box_level_break", timeframe=tf,       # type: ignore[arg-type]
            params=_params(tf, **kw), max_open=2, role="control" if twin else "strategy",
            control_mode="replay_only" if twin else "broker"), style="intraday", control_share=0.01 if twin else None))
    eng, _ = _engine(tmp_path, arms, caps=dict.fromkeys(legs, 100.0))
    eng.sessions = SessionTable(server_tz="NY+7")
    eng.bars_1m = minutes.tail(exploration.LOOKBACK_MAX_1M).reset_index(drop=True)
    return eng


def _refusals(eng: Any) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if d.get("action") == level_touch.WINDOW_REFUSED]


def test_a_level_decision_on_a_window_with_a_hole_is_refused_for_both_legs(tmp_path, autumn) -> None:
    """BXL-WINDOW-HOLE: 660 traded minutes missing inside the window leave the bar count long enough, and the boxes were
    others at every close measured. The hole is the engine's own rule (`history.open_gaps`), refused on every T."""
    close = pd.Timestamp("2024-12-12 16:00", tz="UTC")
    whole = autumn[autumn["visible_at"] <= close]
    at = len(whole) - 2_400
    eng = _level_engine(tmp_path, whole.drop(whole.index[at:at + 660]))
    for tf in TFS:                                                          # the bar count alone would not refuse it
        got = exploration.arm_bars(eng.bars_1m, _arm(tf), close)
        assert got is not None and B.window_refusal(R.mid(got[0])) is None
    exploration.step(eng, close)
    rows = {d["arm"]: d for d in _refusals(eng)}
    assert set(rows) == set(LEGS) and len(_refusals(eng)) == len(LEGS)
    for d in rows.values():
        assert d["reason"] == level_touch.HISTORY_GAP and d["ts"] == close.isoformat() and d["open_min"] > 600
        assert d["from"] == (whole["ts_utc"].iloc[at]).isoformat()
    assert not [d for d in eng.decisions if d.get("action") == level_touch.ARMED] and not eng.exploration.level_watch


def test_a_hole_before_the_window_or_a_closure_a_broker_pull_covered_refuses_nothing(tmp_path, autumn) -> None:
    close = pd.Timestamp("2024-12-12 16:00", tz="UTC")
    whole = autumn[autumn["visible_at"] <= close]
    legs = {k: v for k, v in LEGS.items() if v == "15m"}
    before = len(whole) - 9_000                                             # older than 375 bars of 15m, not of 1h
    eng = _level_engine(tmp_path, whole.drop(whole.index[before:before + 660]), legs)
    exploration.step(eng, close)
    assert not _refusals(eng)
    at = len(whole) - 2_400
    (tmp_path / "b").mkdir()
    eng = _level_engine(tmp_path / "b", whole.drop(whole.index[at:at + 660]), legs)
    eng.history.covered.append((whole["ts_utc"].iloc[at], whole["ts_utc"].iloc[at + 660]))
    exploration.step(eng, close)
    assert not _refusals(eng)


@pytest.mark.parametrize("close", ["2024-11-04 16:00", "2024-12-03 16:00", "2025-01-03 16:00"])
def test_a_window_over_normal_weekends_daily_breaks_and_holidays_is_not_refused(tmp_path, autumn, close) -> None:
    """The DST-gap week, Thanksgiving, Christmas and New Year, each inside a window of every T."""
    at = pd.Timestamp(close, tz="UTC")
    eng = _level_engine(tmp_path, autumn[autumn["visible_at"] <= at])
    exploration.step(eng, at)
    assert not _refusals(eng)
    assert not [d for d in eng.decisions if d.get("action") == "exploration_rule_error"]
    assert {a for a, t in eng.exploration.last_bar.items() if t == at} == set(LEGS)       # every rule did run


def test_a_streak_of_refused_closes_is_published_kept_over_a_restart_and_ends_on_a_good_window(tmp_path,
                                                                                              autumn) -> None:
    """Both reviews: "a refusal streak nobody sees". An accepted close is journalled when it ends a streak, so a restart
    reads from the journal whether the streak is still running."""
    legs = {"BXL15": "15m"}
    closes = [pd.Timestamp("2024-12-12 16:00", tz="UTC") + pd.Timedelta(minutes=15 * i) for i in range(4)]
    whole = autumn[autumn["visible_at"] <= closes[-1]]
    at = int((whole["visible_at"] <= closes[0]).sum()) - 2_400
    holed = whole.drop(whole.index[at:at + 660])
    store = Store(tmp_path / "store")
    eng = _level_engine(tmp_path, holed, legs)
    eng.store = store
    for c in closes[:2]:
        exploration.step(eng, c)
    eng.flush_journal()
    want = {"since": closes[0].isoformat(), "last": closes[1].isoformat(), "closes": 2, "tf": "15m",
            "reason": level_touch.HISTORY_GAP}
    assert level_touch.published(eng) == {"level_window_refused": {"BXL15": want}}
    again = _level_engine(tmp_path, holed, legs)                             # a restart: the same journal, no memory
    again.store = store
    level_touch.recover(again, again.exploration, closes[1])
    exploration.step(again, closes[2])
    assert level_touch.published(again)["level_window_refused"]["BXL15"]["closes"] == 3
    again.bars_1m = whole.reset_index(drop=True)                             # the fill healed the hole
    exploration.step(again, closes[3])
    assert level_touch.published(again) == {"level_window_refused": {}}
    [ok] = [d for d in again.decisions if d.get("action") == level_touch.WINDOW_OK]
    assert ok["arm"] == "BXL15" and ok["closes"] == 3
    again.flush_journal()
    third = _level_engine(tmp_path, whole, legs)
    third.store = store
    level_touch.recover(third, third.exploration, closes[3])
    assert level_touch.published(third) == {"level_window_refused": {}}


def test_a_break_is_armed_at_its_level_and_sent_only_once_a_1m_bar_trades_one_tick_through_it(tmp_path,
                                                                                               monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    side, lv, tgt = armed["side"], armed["level"], armed["target_level"]
    assert not _sent(eng) and not seen                                       # the close itself sends nothing
    assert armed["snapshot_ref"].startswith("box-learn-v1:15m:") and armed["features"]["mfi"] is not None
    # a bare touch of the level (ask = L for a long, bid = L for a short): no fill
    bare = {"ask_low": lv} if side > 0 else {"bid_high": lv}
    _minute(eng, pb, CLOSE, mid=lv + side * 0.5, touch=bare)
    assert not _sent(eng) and not seen
    # one tick through: a market order at the close of that 1m bar, through the RiskGate
    tick = _minute(eng, pb, CLOSE + pd.Timedelta(minutes=1), mid=lv + side * 0.2, touch=_through(side, lv))
    [order] = _sent(eng)
    assert order["action"] == "exploration:executed:auto", eng.decisions
    [(intent, gd)] = seen
    assert intent.purpose == "exploration" and intent.arm_id == "BXL15" and gd.allowed
    assert intent.volume_max == intent.volume_min == 0.01                     # the account's lot setting, 0.01
    [tr] = eng.open.values()
    price = tick.ask if side > 0 else tick.bid
    assert tr.tp == pytest.approx(tgt, abs=0.011)                             # the next box's edge, as a price
    assert tr.sl == pytest.approx(price - side * armed["stop_usd"], abs=0.011)    # D_T from the fill
    assert armed["stop_usd"] == pytest.approx(3.0 * armed["atr"])
    assert tr.max_bars == 96                                                  # the time exit: 96 bars of 15m
    [rec] = exploration.trades(str(tmp_path), "icm-probe")
    assert rec.decision_utc == CLOSE and rec.signal_utc == CLOSE + pd.Timedelta(minutes=2)


def test_the_candidate_row_keys_on_the_break_and_carries_the_level_and_snapshot_reference(tmp_path,
                                                                                         monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    [(decision_ns, ref, taken)] = _obs(eng, "decision_ns, snapshot_ref, taken")
    assert decision_ns == int(CLOSE.value) and taken == 1
    assert ref == armed["snapshot_ref"] and f"level={armed['level']:.3f}" in ref


def test_no_touch_within_the_entry_ttl_records_the_break_no_retest_and_sends_nothing(tmp_path, monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    away = armed["level"] + armed["side"] * 3.0
    _minute(eng, pb, CLOSE + pd.Timedelta(minutes=59), mid=away)               # the TTL's last minute: no touch
    assert not seen and not _sent(eng)
    [skip] = [d for d in eng.decisions if d.get("action") == "exploration_skipped:" + level_touch.NO_RETEST]
    assert skip["arm"] == "BXL15" and not eng.exploration.level_watch           # type: ignore[union-attr]
    # a touch after the TTL ends sends nothing either
    _minute(eng, pb, CLOSE + pd.Timedelta(minutes=60), mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert not seen and not _sent(eng)


def test_a_touch_whose_quote_is_already_past_the_target_is_refused_not_sent(tmp_path, monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    side, lv, tgt = armed["side"], armed["level"], armed["target_level"]
    past = tgt + side * 1.0
    _minute(eng, pb, CLOSE, mid=lv, quote=(past - 0.1, past + 0.1), touch=_through(side, lv))
    assert not _sent(eng)
    assert [d for d in eng.decisions if d.get("action") == "exploration_refused:" + level_touch.TARGET_PASSED]


def test_the_account_lot_setting_is_the_lot_asked_for_and_a_gate_refusal_at_it_is_never_resized(tmp_path,
                                                                                                monkeypatch) -> None:
    """ADR 0125 4a: "A trade the gate would refuse at the set lot is refused, never resized down"."""
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    eng.cfg = eng.cfg.model_copy(update={"lot": 0.02})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    [(intent, gd)] = seen
    assert intent.volume_max == pytest.approx(0.02) and not gd.allowed
    assert "exploration_not_min_lot" in gd.reasons                           # the RiskGate's own fence refuses
    assert not pb.positions() and not eng.open


def test_a_disaster_stop_over_the_arms_per_trade_max_loss_is_refused_even_on_an_unlimited_demo(tmp_path,
                                                                                               monkeypatch) -> None:
    """Card A4: the RiskGate "refuses when D_T x lot exceeds the arm's max_loss"; on an ADR 0097 unlimited demo the
    minimum-lot arms lose their per-trade cap, the bxl rows keep it (never resized)."""
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 0.5})
    monkeypatch.setattr(eng.gate, "unlimited", lambda *a, **k: True)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert not pb.positions() and not _sent(eng)
    assert [d for d in eng.decisions if d.get("action") == "exploration_refused:arm_cap"], eng.decisions


def test_the_replay_only_twin_is_armed_and_recorded_at_its_touch_and_never_reaches_the_gate(tmp_path,
                                                                                            monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    monkeypatch.setattr(X, "random_ladder", lambda arm_id, tops, bots: (tops, bots))    # the arm's own geometry
    eng, pb = _engine(tmp_path, [_engine_arm("BXLC15", "box_level_control", control="replay:BXL15")])
    calls: list[Any] = []
    monkeypatch.setattr(eng.gate, "check", lambda *a, **k: calls.append(a))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert not calls and not _sent(eng) and not pb.positions()
    assert [d for d in eng.decisions if d.get("action") == "exploration_refused:replay_only"]
    [(taken, reason)] = _obs(eng, "taken, blocked_reason")
    assert taken == 0 and reason == "replay_only"


# ------------------------------------------------------------------------------------------------ the config
def _rows() -> dict[str, dict[str, Any]]:
    raw = yaml.safe_load((ROOT / "config" / "exploration_arms.yaml").read_text())
    return {r["id"]: r for r in raw["arms"]}


def test_the_bxl_rows_hash_to_their_frozen_config_hash_and_name_their_own_k_row() -> None:
    rows = _rows()
    for arm_id, tf in {**ARMS, **{TWINS[a]: t for a, t in ARMS.items()}}.items():
        arm = A.Arm(**rows[arm_id])
        assert arm.timeframe == tf and arm.config_hash == A.arm_hash(arm), arm_id
    for arm_id in ARMS:
        arm = A.Arm(**rows[arm_id])
        assert arm.learning["k_id"] == A.learning_k_id(arm_id, A.arm_hash(arm), arm.learning["prereg"])


def test_the_arm_hash_is_stable_under_run_policy_and_moves_with_the_bracket() -> None:
    row = _rows()["BXL4H"]
    arm = A.Arm(**row)
    same = A.Arm(**{**row, "note": "edited prose", "learning": {**row["learning"], "since": "2026-12-21"}})
    assert A.arm_hash(same) == A.arm_hash(arm) == "%s" % row["config_hash"]
    moved = A.Arm(**{**row, "params": {**row["params"], "entry_ttl_bars": 5}})
    assert A.arm_hash(moved) != A.arm_hash(arm)


def test_the_three_learning_arms_and_their_twins_carry_the_cards_caps_window_and_bracket() -> None:
    rows = _rows()
    for arm_id, tf in ARMS.items():
        r, twin = rows[arm_id], rows[TWINS[arm_id]]
        assert r["role"] == "learning" and r["rule"] == "box_level_break"
        assert r["control_mode"] == "replay_only"       # quant re-review 2026-12-17 M1: orders are a later change
        assert r["evidence"] == (f"data arm: learning K row {r['learning']['k_id']}, no history or confirm pass, never "
                                 "qualification (docs/research/prereg-2026-12-15-box-learn-v1.md#a4; ADR 0125 section "
                                 "7; docs/research/ruling-2026-12-16-bxl-evidence.md)")       # ruling 2026-12-16 s3
        assert "evidence" not in twin                                       # the twins are not exempt
        assert r["max_open"] == {"15m": 2, "1h": 2, "4h": 1}[tf]
        block = r["learning"]
        assert block["control"] == TWINS[arm_id] and block["loss_cap_gbp"] == 150.0
        assert pd.Timestamp(block["until"]) - pd.Timestamp(block["since"]) == pd.Timedelta(days=45)
        assert r["params"] == _params(tf, end_utc=r["params"]["end_utc"], prereg=r["params"]["prereg"])
        assert twin["role"] == "control" and twin["control_mode"] == "replay_only"
        assert twin["rule"] == "box_level_control" and twin["params"]["control"] == f"learning:{arm_id}"
        assert A.control_match_refusal(A.Arm(**r), A.Arm(**twin)) is None


def test_the_arms_are_registered_on_icm_probe_not_icm_demo_at_the_cards_per_trade_max_loss() -> None:
    accs = acc_mod.load_accounts(logins=False)
    probe, demo = accs["icm-probe"], accs["icm-demo"]
    for arm_id, cap in {"BXL15": 25.0, "BXL1H": 40.0, "BXL4H": 65.0}.items():
        assert probe.exploration.arms[arm_id].max_loss == cap
        assert TWINS[arm_id] in probe.exploration.arms
        assert arm_id not in demo.exploration.arms and TWINS[arm_id] not in demo.exploration.arms
    # card A4: BXL4H's D_T (about $73 at 0.01 lot, about GBP 58) fits its cap; the gate caps the widest stop at it
    assert probe.exploration.arms["BXL4H"].max_loss >= 58.0
    assert probe.lot == 0.01


def test_the_lot_setting_defaults_to_0_01_and_is_refused_off_the_0_01_step_or_not_positive() -> None:
    assert acc_mod.Account.model_fields["lot"].default == 0.01
    base = acc_mod.load_accounts(logins=False)["icm-probe"]
    assert base.model_copy(update={"lot": 0.03}).lot == 0.03
    for bad in (0.0, -0.01, 0.015):
        with pytest.raises(ValueError):
            acc_mod.Account.model_validate({**base.model_dump(), "lot": bad})


@pytest.mark.parametrize("key, value", [("disaster_atr", 9.0), ("entry_ttl_bars", 5), ("entry_mode", "market"),
                                        ("target", "fixed")])
def test_a_twin_off_its_arms_level_touch_entry_disaster_multiple_or_target_is_no_match(key: str, value: Any) -> None:
    row = _rows()
    arm, twin = A.Arm(**row["BXL1H"]), row["BXLC1H"]
    off = A.Arm.model_construct(**{**twin, "params": {**twin["params"], key: value}})
    assert A.control_match_refusal(arm, off) == f"control BXLC1H {key} does not match BXL1H's per-trade bracket"


def test_the_bxl_entry_keys_never_widen_the_spec_rule_learning_params() -> None:
    from goldbot.research import arm_rules_spec as S
    assert not set(A.PER_TRADE_BXL_SAME) & S.LEARNING_KEYS
    assert S.LEARNING_KEYS == {"per_trade_bracket", "hold_bars", "min_stop_usd", "max_stop_usd", "end_utc"}


# ------------------------------------------------------------------------------------------------ a watch never vanishes
def _restart(tmp_path: Path, old: Any, close: pd.Timestamp) -> tuple[Any, Any]:
    """A fresh engine on the same state and journal (a killed process: nothing flushed at the end)."""
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    eng.store = old.store
    exploration.on_pass(eng, _at(eng, pb, close))
    return eng, pb


def _journalled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    eng.store = Store(tmp_path / "store")
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    return eng, pb


def test_a_level_armed_when_the_engine_restarts_is_recorded_lost_on_restart_and_never_sent(tmp_path,
                                                                                         monkeypatch) -> None:
    """Trading-safety L1: the watches live in memory; the break keeps its candidate row, blocked, mu 0."""
    eng, _ = _journalled(tmp_path, monkeypatch)
    armed = _armed(eng)
    assert not _obs(eng, "taken")
    later = CLOSE + pd.Timedelta(minutes=15)
    eng2, pb2 = _restart(tmp_path, eng, later)
    rows = _obs(eng2, "candidate_id, decision_ns, taken, blocked_reason, mu, snapshot_ref, stop_dist, side, max_hold_s")
    assert rows == [(armed["candidate"], int(CLOSE.value), 0, level_touch.LOST_ON_RESTART, 0.0, armed["snapshot_ref"],
                     3.0, armed["side"], 96 * 900)]
    assert not [w for w in eng2.exploration.level_watch if w.decision_utc == CLOSE]      # the lost one is not watched
    # a third start finds it recorded: one row, not journalled twice
    eng3, _ = _restart(tmp_path, eng2, later + pd.Timedelta(minutes=15))
    lost = "exploration_skipped:" + level_touch.LOST_ON_RESTART
    assert armed["candidate"] not in [d["proposal"] for d in eng3.decisions if d.get("action") == lost]
    assert len([r for r in _obs(eng3, "candidate_id") if r == (armed["candidate"],)]) == 1


def test_a_break_already_sent_or_dropped_before_a_restart_is_not_recorded_lost(tmp_path, monkeypatch) -> None:
    eng, pb = _journalled(tmp_path, monkeypatch)
    armed = _armed(eng)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert len(_sent(eng)) == 1
    with eng.exploration.db.write() as conn:                        # the order's own candidate row was never written
        conn.execute("DELETE FROM exploration_obs")
    eng.decisions.append({"ts": CLOSE.isoformat(), "agent": None, "action": level_touch.ARMED, "arm": "BXL15",
                          "candidate": "dropped-1"})
    eng.decisions.append({"ts": CLOSE.isoformat(), "agent": None, "action": level_touch.DROPPED, "arm": "BXL15",
                          "decision": CLOSE.isoformat()})
    eng.flush_journal()
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=15))
    assert eng2.exploration.level_reads.recovered
    assert not _obs(eng2, "candidate_id")


def test_an_unreadable_journal_at_the_start_is_journalled_once_read_again_and_stops_nothing(tmp_path,
                                                                                           monkeypatch) -> None:
    eng, _ = _journalled(tmp_path, monkeypatch)
    read = Store.read
    monkeypatch.setattr(Store, "read", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    eng2, pb2 = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=15))
    armed = _armed(eng2)                                             # the new close is armed all the same
    _minute(eng2, pb2, CLOSE + pd.Timedelta(minutes=15), mid=armed["level"] + armed["side"] * 3.0)
    assert len([d for d in eng2.decisions if d.get("action") == level_touch.UNRECOVERED]) == 1
    assert not eng2.exploration.level_reads.recovered and not _obs(eng2, "taken")
    monkeypatch.setattr(Store, "read", read)
    _minute(eng2, pb2, CLOSE + pd.Timedelta(minutes=16), mid=armed["level"] + armed["side"] * 3.0)
    assert _obs(eng2, "decision_ns, blocked_reason") == [(int(CLOSE.value), level_touch.LOST_ON_RESTART)]
    assert [w.decision_utc for w in eng2.exploration.level_watch] == [CLOSE + pd.Timedelta(minutes=15)]


def _window_row(at: pd.Timestamp, action: str = level_touch.WINDOW_REFUSED, arm: str = "BXL15", **kw: Any) -> dict[str, Any]:
    return {"ts": at.isoformat(), "agent": None, "action": action, "arm": arm, "tf": "15m",
            "reason": level_touch.HISTORY_GAP, "since": (at - pd.Timedelta(hours=1)).isoformat(), "closes": 5, **kw}


@pytest.mark.parametrize("bad", [{"since": None}, {"closes": None}, {"closes": "many"}, {"reason": None}, {"tf": None}])
def test_a_refused_window_row_that_cannot_be_read_is_skipped_and_the_lost_levels_are_still_recorded(
        tmp_path, monkeypatch, bad) -> None:
    """Trading-safety C-2: one malformed row raised on every minute, so `recover` never completed."""
    eng, _ = _journalled(tmp_path, monkeypatch)
    good = CLOSE - pd.Timedelta(minutes=30)
    broken = _window_row(CLOSE - pd.Timedelta(minutes=15)) | bad
    eng.decisions += [_window_row(good), {k: v for k, v in broken.items() if v is not None}]
    eng.flush_journal()
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=1))          # no 15m close: nothing decided here yet
    assert eng2.exploration.level_reads.recovered
    assert not [d for d in eng2.decisions if d.get("action") == level_touch.UNRECOVERED]
    assert _obs(eng2, "blocked_reason") == [(level_touch.LOST_ON_RESTART,)]
    got = eng2.exploration.level_reads.refused["BXL15"]
    assert got.last == good and got.closes == 5                                 # the newest row that can be read


@pytest.mark.parametrize("detail", [None, "", "{", "[]", "3", "{}"])
def test_a_refused_window_row_with_a_missing_or_torn_detail_is_skipped(detail) -> None:
    at = CLOSE
    rows = pd.DataFrame({"ts_utc": [at, at + pd.Timedelta(minutes=15)], "action": [level_touch.WINDOW_REFUSED] * 2,
                         "detail": [json.dumps(_window_row(at, arm="BXL1H")), detail]})
    reads = level_touch.Reads()
    level_touch._resume(reads, rows, {"BXL15", "BXL1H"})
    assert set(reads.refused) == {"BXL1H"}


def test_a_streak_read_back_that_fails_never_stops_the_recovery_of_the_lost_levels(tmp_path, monkeypatch) -> None:
    eng, _ = _journalled(tmp_path, monkeypatch)

    def broken(*a: Any) -> None:
        raise RuntimeError("streaks")
    monkeypatch.setattr(level_touch, "_resume", broken)
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=1))
    assert eng2.exploration.level_reads.recovered
    assert _obs(eng2, "blocked_reason") == [(level_touch.LOST_ON_RESTART,)]


def _armed_row(at: pd.Timestamp, **kw: Any) -> dict[str, Any]:
    """An ARMED row of BXL15 as `arm` journals it."""
    return {"ts": at.isoformat(), "agent": None, "action": level_touch.ARMED, "arm": "BXL15", "tf": "15m",
            "candidate": f"cand-{at.isoformat()}", "side": 1, "level": 2700.0, "target_level": 2710.0, "stop_usd": 3.0,
            "hold_bars": 97, "expires": (at + pd.Timedelta(hours=1)).isoformat(), "snapshot_ref": "box-learn-v1:x", **kw}


def _unread(eng: Any) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if d.get("action") == level_touch.ROWS_UNREAD]


@pytest.mark.parametrize("bad", [{"expires": None}, {"expires": "soon"}, {"level": "high"}, {"level": float("nan")},
                                 {"side": 0}, {"side": None}, {"stop_usd": None}, {"stop_usd": -1.0}, {"hold_bars": "x"},
                                 {"candidate": None}, {"candidate": {"a": 1}}, {"arm": None}, {"arm": ["BXL15"]},
                                 {"snapshot_ref": None}, {"target_level": "none"}])
def test_an_armed_row_that_cannot_be_read_is_skipped_counted_and_given_no_outcome(tmp_path, monkeypatch, bad) -> None:
    """Trading-safety L-4: one malformed row raised on every minute, so the recovery never completed."""
    eng, _ = _journalled(tmp_path, monkeypatch)
    row = _armed_row(CLOSE - pd.Timedelta(minutes=15)) | bad
    eng.decisions.append({k: v for k, v in row.items() if v is not None})
    eng.flush_journal()
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=1))
    assert eng2.exploration.level_reads.recovered
    assert _obs(eng2, "decision_ns, blocked_reason") == [(int(CLOSE.value), level_touch.LOST_ON_RESTART)]
    [note] = _unread(eng2)
    assert note["rows"] == 1 and note["levels_held_back"] == 0
    assert not [d for d in eng2.decisions if d.get("action") == level_touch.UNRECOVERED]


@pytest.mark.parametrize("detail", ["", "{", "[]", "3", None])
@pytest.mark.parametrize("action", [level_touch.ARMED, level_touch.DROPPED])
def test_an_armed_or_dropped_row_with_a_torn_detail_never_keeps_the_recovery_from_completing(
        tmp_path, monkeypatch, action, detail) -> None:
    eng, _ = _journalled(tmp_path, monkeypatch)
    read = Store.read

    def torn(self: Any, dataset: str, *a: Any, **kw: Any) -> pd.DataFrame:
        d = read(self, dataset, *a, **kw)
        if dataset != "decisions" or "detail" not in d:
            return d
        row = {"ts_utc": CLOSE - pd.Timedelta(minutes=5), "action": action, "detail": detail}
        return pd.concat([d, pd.DataFrame([row]).astype({"ts_utc": d["ts_utc"].dtype})], ignore_index=True)
    monkeypatch.setattr(Store, "read", torn)
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=1))
    assert eng2.exploration.level_reads.recovered and _unread(eng2)[0]["rows"] == 1
    assert _obs(eng2, "blocked_reason") == [(level_touch.LOST_ON_RESTART,)]     # armed after the torn row was written


@pytest.mark.parametrize(("bad", "held_back"), [
    ({"decision": None}, 1), ({"decision": "then"}, 1), ({"arm": None}, 1),
    ({"decision": CLOSE.tz_localize(None).isoformat()}, 1),
    ({"arm": "BXL1H", "decision": None}, 0)])                                   # another arm's drop
def test_a_level_a_dropped_row_that_cannot_be_read_may_be_about_is_counted_and_never_recorded_lost(
        tmp_path, monkeypatch, bad, held_back) -> None:
    """The level may have been dropped (its arm was stopped), not lost: LOST_ON_RESTART would be an invented outcome."""
    eng, _ = _journalled(tmp_path, monkeypatch)
    at = CLOSE + pd.Timedelta(minutes=5)
    row = {"ts": at.isoformat(), "agent": None, "action": level_touch.DROPPED, "arm": "BXL15",
           "decision": CLOSE.isoformat()} | bad
    eng.decisions.append({k: v for k, v in row.items() if v is not None})
    eng.flush_journal()
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=6))
    assert eng2.exploration.level_reads.recovered
    assert len(_obs(eng2, "taken")) == 1 - held_back
    assert [(n["rows"], n["levels_held_back"]) for n in _unread(eng2)] == [(1, held_back)]


def test_a_recovery_with_every_row_readable_journals_no_note(tmp_path, monkeypatch) -> None:
    eng, _ = _journalled(tmp_path, monkeypatch)
    eng2, _ = _restart(tmp_path, eng, CLOSE + pd.Timedelta(minutes=1))
    assert eng2.exploration.level_reads.recovered and not _unread(eng2)


def test_a_streak_that_ended_in_this_process_is_not_brought_back_by_a_late_read_of_the_journal(tmp_path,
                                                                                               autumn) -> None:
    """Trading-safety C-2: the journal could not be read at the start; meanwhile the arm decided a close. The old streak
    is over, whether the arm has refused a close since or not."""
    legs = {"BXL15": "15m"}
    closes = [pd.Timestamp("2024-12-12 16:00", tz="UTC") + pd.Timedelta(minutes=15 * i) for i in range(4)]
    whole = autumn[autumn["visible_at"] <= closes[-1]]
    at = int((whole["visible_at"] <= closes[0]).sum()) - 2_400
    holed = whole.drop(whole.index[at:at + 660])
    eng = _level_engine(tmp_path, holed, legs)
    eng.store = Store(tmp_path / "store")
    exploration.step(eng, closes[0])
    eng.flush_journal()
    again = _level_engine(tmp_path, whole, legs)
    again.store = eng.store
    exploration.step(again, closes[1])                                          # decided before the journal is read
    level_touch.recover(again, again.exploration, closes[1])
    assert again.exploration.level_reads.recovered
    assert level_touch.published(again) == {"level_window_refused": {}}
    third = _level_engine(tmp_path, whole, legs)
    third.store = eng.store
    exploration.step(third, closes[1])
    third.bars_1m = holed.reset_index(drop=True)
    exploration.step(third, closes[2])                                          # and refused again: a new streak
    level_touch.recover(third, third.exploration, closes[2])
    assert level_touch.published(third)["level_window_refused"]["BXL15"]["closes"] == 1


def test_a_touch_that_fails_to_become_a_signal_is_recorded_level_error_and_never_sent(tmp_path, monkeypatch) -> None:
    """Trading-safety L2: "If `_fire` raises after its watch is removed, the break vanishes with only a log warning"."""
    _boxes_at_last_close(monkeypatch)
    eng: Any
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)

    def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("touch")
    monkeypatch.setattr(level_touch, "_fire", broken)
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert _obs(eng, "taken, blocked_reason, decision_ns") == [(0, level_touch.LEVEL_ERROR, int(CLOSE.value))]
    assert not seen and not _sent(eng) and not eng.exploration.level_watch


def test_a_watch_armed_after_the_minute_cursor_still_judges_its_earlier_minutes(tmp_path, monkeypatch) -> None:
    """Quant F8: one global cursor skipped the minutes between a late-armed watch's decision and that cursor."""
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    ex: Any = eng.exploration
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    [late] = ex.level_watch
    side, lv = armed["side"], armed["level"]
    # another break keeps the cursor moving while this one is not armed yet (a deferred close step)
    other = late.model_copy(update={"level": lv - side * 50.0, "snapshot_ref": "other"})
    ex.level_watch[:] = [other]
    _minute(eng, pb, CLOSE, mid=lv + side * 0.2, touch=_through(side, lv))
    assert not _sent(eng) and ex.level_watch[0].read_to == CLOSE + pd.Timedelta(minutes=1)
    ex.level_watch.append(late)
    _minute(eng, pb, CLOSE + pd.Timedelta(minutes=1), mid=lv + side * 0.5)                    # no touch in this one
    touched = [d for d in eng.decisions if d.get("action") == level_touch.TOUCHED]
    assert [d["ts"] for d in touched] == [(CLOSE + pd.Timedelta(minutes=1)).isoformat()]
    assert [w.snapshot_ref for w in ex.level_watch] == ["other"]


def test_a_judged_minute_is_never_read_again_for_its_watch(tmp_path, monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    lv, side = _armed(eng)["level"], _armed(eng)["side"]
    seen: list[pd.Timestamp] = []
    real = level_touch.touched

    def spy(bar: Any, *a: Any) -> bool:
        seen.append(bar["ts_utc"])
        return real(bar, *a)
    monkeypatch.setattr(level_touch, "touched", spy)
    for k in range(3):
        _minute(eng, pb, CLOSE + pd.Timedelta(minutes=k), mid=lv + side * 3.0)
    assert seen == [CLOSE + pd.Timedelta(minutes=k) for k in range(3)]


def test_a_zero_height_broken_box_is_sent_on_its_touch_not_refused_degenerate_box(tmp_path, monkeypatch) -> None:
    """Quant F2: a zero-height box is half of the breaks, and the replay-only twin is never filtered."""
    _boxes_at_last_close(monkeypatch)
    boxes = X._boxes

    def flat(bars: pd.DataFrame) -> list[tuple[np.ndarray, np.ndarray]]:
        out = []
        for tops, bots in boxes(bars):
            up = float(bars["close"].iloc[-1]) >= float(bars["close"].iloc[-2])
            edge = tops[0] if up else bots[0]
            out.append((np.array([edge, tops[1]]), np.array([edge, bots[1]])))
        return out
    monkeypatch.setattr(X, "_boxes", flat)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    assert armed["features"]["box_height"] == 0.0                               # the height stays in the journal
    _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    assert len(_sent(eng)) == 1, eng.decisions
    assert not [d for d in eng.decisions if "degenerate_box" in str(d.get("action"))]
