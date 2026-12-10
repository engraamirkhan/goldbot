"""The bridge backoff seen from the engine (reviews of fix/bridge-backoff, 2026-12-02):
- trading-safety L1: an exit through the engine's real sequence (tick read, positions read, close: `engine_pass`)
  against a bridge that comes back at t=3 s lands inside the 6.5 s exit SLO, with one 0.5 s cap for every call;
- trading-safety L2: an entry the backoff blocked before sending is a definite "not sent" (its row `rejected`,
  refusal code not_sent:mt5_box), never an ambiguous order that holds entries `unconfirmed_order_pending`;
- SRE 2026-12-10: a bridge that hangs (ReadTimeouts) holds a pass to one timeout, and an exit lands on the first
  pass after it answers again;
- P1 (before this change): one raising stop modify in `_reconcile` never loses the later positions' stops."""
from __future__ import annotations

import functools
import json
import logging
import threading
from http.server import HTTPServer
from typing import Any, Iterator

import pandas as pd
import pytest
import requests

from goldbot.engine import books, order_send, unconfirmed
from goldbot.engine.books import PASS_BUDGET_S
from goldbot.engine.order_send import ENTRY_PASS_S, Sender
from goldbot.execution.bridge import (
    BACKING_OFF_REFUSAL,
    BridgeBackingOff,
    BridgeUnavailable,
    RemoteBroker,
    make_handler,
)
from goldbot.execution.bridge_backoff import BACKOFF_MAX_S, JITTER, TIMEOUT_HOLD_S, BridgeBackoff
from goldbot.execution.broker import DEFINITE_REJECT_RETCODES, OrderIntent, OrderResult
from goldbot.execution.not_placed import NOT_SENT, not_placed, refusal_code
from goldbot.execution.paper import PaperBroker
from goldbot.ops.run import engine_pass
from tests.test_engine_safety import T0, _prop, _tick
from tests.test_order_not_confirmed import AGENT, PID, SL, TP, _engine

TOKEN = "t" * 40
EXIT_SLO_S = PASS_BUDGET_S + ENTRY_PASS_S      # order_send.exit_slo_s on a multi-book account (icm-probe): 6.5 s
LOOP_SLEEP_S = 0.25                            # ops/services/engine.py: the engine loop sleeps this between passes


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


@pytest.fixture
def served() -> Iterator[tuple[str, PaperBroker]]:
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    httpd = HTTPServer(("127.0.0.1", 0), make_handler(pb, TOKEN))
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", pb
    httpd.shutdown()
    httpd.server_close()


class Restarting:
    """The tunnel to a real bridge: every connection is refused while the clock is in [down_from, up_at)."""

    def __init__(self, clock: Clock) -> None:
        self.clock, self.down_from, self.up_at = clock, float("inf"), float("inf")
        self.seen: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        method = json.loads(data)["method"]
        self.seen.append((self.clock.t, method))
        if self.down_from <= self.clock.t < self.up_at:
            self.clock.t += 0.001
            raise requests.ConnectionError("Connection refused")
        return requests.post(url, data=data, **kw)


def test_an_exit_through_the_engine_pass_lands_within_the_exit_slo_when_the_bridge_is_back_at_three_seconds(
        served, tmp_path) -> None:
    url, pb = served
    clock = Clock()
    tunnel = Restarting(clock)
    rb = RemoteBroker(url, TOKEN, post=tunnel,      # the longest jittered waits
                      backoff=BridgeBackoff(clock=clock, sleep=clock.sleep, rand=functools.partial(float, 1.0)))
    eng, _ = _engine(tmp_path, pb)
    eng.broker = rb
    eng.clock = lambda: T0 + pd.Timedelta(seconds=clock.t)
    res = eng._execute(_prop(PID), AGENT, 0.1, SL, TP, requested=2400.2)
    assert res is not None and res.ok and res.position_id is not None
    pid = res.position_id
    tunnel.down_from, tunnel.up_at = 0.0, 3.0           # the bridge restarts; the engine decides the close at t=0
    eng._policy_close(pid, eng.open[pid], "time_exit")
    assert pid in eng._close_due and [p.position_id for p in pb.positions()] == [pid]
    done = None
    while clock.t < EXIT_SLO_S + 1.0:
        pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))     # the terminal's market moves on meanwhile
        engine_pass(eng, rb, "XAUUSD")                              # the loop body: tick read, then the exits
        if not pb.positions():
            done = clock.t
            break
        clock.t += LOOP_SLEEP_S
    assert done is not None and done < EXIT_SLO_S, (done, tunnel.seen[-6:])
    assert done <= 3.0 + BACKOFF_MAX_S * (1 + JITTER) + LOOP_SLEEP_S + 0.05
    after = [m for t, m in tunnel.seen if t >= 3.0]
    assert after.index("last_tick") < after.index("close")         # the real sequence, a fresh tick first
    assert any(m in ("positions", "account_positions") for m in after[:after.index("close")])
    assert pid not in eng.open and pid not in eng._close_due


class _BackingOff(PaperBroker):
    """`place_order` blocked by the client's backoff: raised before anything was sent."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(equity=10_000, **kw)
        self.sends = 0

    def place_order(self, intent: OrderIntent) -> OrderResult:
        self.sends += 1
        raise BridgeBackingOff(f"{BACKING_OFF_REFUSAL}: bridge place_order: backing off, nothing sent")


@pytest.mark.parametrize("worker", [False, True])     # a direct client, and the bridge sender's worker thread
def test_an_entry_blocked_by_the_backoff_is_not_sent_and_leaves_no_unconfirmed_order_pending(tmp_path, worker):
    pb = _BackingOff()
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    if worker:
        eng.order_sender = Sender(pb, wait_s=5.0)
    res = eng._execute(_prop(PID), AGENT, 0.1, SL, TP, requested=2400.2)
    assert res is not None and not res.ok and not order_send.unanswered(res)
    assert eng._orders[PID].status == "rejected" and eng._orders[PID].status != unconfirmed.AMBIGUOUS
    code = refusal_code(res, paper=False, definite=DEFINITE_REJECT_RETCODES)
    assert code == f"{NOT_SENT}:mt5_box"
    np_ = not_placed(code)
    assert np_ is not None and np_.not_sent and np_.by == "mt5_box"
    assert "unconfirmed_order_pending" not in eng.gate.account_reasons(eng.state)
    assert not eng.state.tick_error and pb.sends == 1


class _ModifyRaises(PaperBroker):
    """`modify` raises for the positions in `bad` (a bridge blip on one call), rejects those in `rejected` (10016,
    the broker's invalid stops), and counts every call per position."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(equity=10_000, **kw)
        self.bad: set[int] = set()
        self.rejected: set[int] = set()
        self.calls: list[int] = []

    def modify(self, position_id: int, sl: float | None, tp: float | None) -> OrderResult:
        self.calls.append(position_id)
        if position_id in self.bad:
            raise BridgeBackingOff(f"{BACKING_OFF_REFUSAL}: bridge modify: backing off, nothing sent")
        if position_id in self.rejected:
            return OrderResult(ok=False, retcode=10016, order_id=None, position_id=position_id, filled_lots=0.0,
                               price=None, message="invalid stops")
        return super().modify(position_id, sl, tp)


def test_a_raising_stop_modify_on_one_position_still_reinstates_the_next_positions_stop(tmp_path, monkeypatch):
    pb = _ModifyRaises()
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    a = eng._execute(_prop("icm-demo-72-a"), AGENT, 0.1, SL, TP, requested=2400.2)
    b = eng._execute(_prop("icm-demo-72-b"), AGENT, 0.1, SL, TP, requested=2400.2)
    assert a is not None and b is not None and a.position_id is not None and b.position_id is not None
    for pid in (a.position_id, b.position_id):
        pb._positions[pid].sl = None                  # both stops lost at the broker
    pb.bad = {a.position_id}
    swept: list[set[int]] = []
    from goldbot.engine import exploration
    monkeypatch.setattr(exploration, "sweep", lambda eng_, live: swept.append(set(live)))
    eng._reconcile(T0)                                # never raises
    stops = {p.position_id: p.sl for p in pb.positions()}
    assert stops[b.position_id] == SL and stops[a.position_id] is None
    assert swept == [{a.position_id, b.position_id}]
    rows = {d["position"]: d for d in eng.decisions if d.get("action") == "reinstate_stops"}
    assert rows[a.position_id]["ok"] is False and rows[b.position_id]["ok"] is True
    assert eng._modify_backoff[a.position_id] == (0, T0 + pd.Timedelta(seconds=eng.cfg.reconcile_every_s))   # LOW-b


def test_a_raising_orphan_stop_modify_keeps_the_engine_stop_for_the_next_pass(tmp_path, monkeypatch) -> None:
    pb = _ModifyRaises()
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    a = eng._execute(_prop("icm-demo-72-a"), AGENT, 0.1, SL, TP, requested=2400.2)
    b = eng._execute(_prop("icm-demo-72-b"), AGENT, 0.1, SL, TP, requested=2400.2)
    assert a is not None and b is not None and a.position_id is not None and b.position_id is not None
    for pid in (a.position_id, b.position_id):
        pb._positions[pid].sl = None
        eng.open[pid].sl = None                       # an orphan without a stop on either side
    monkeypatch.setattr(eng, "_atr_now", lambda: 2.0)
    pb.bad = {a.position_id}
    eng._reconcile(T0)
    stops = {p.position_id: p.sl for p in pb.positions()}
    assert stops[a.position_id] is None and stops[b.position_id] is not None
    assert eng.open[a.position_id].sl is not None      # the reinstate path sends it again on a later pass
    rows = {d["position"]: d for d in eng.decisions if d.get("action") == "orphan_stop"}
    assert rows[a.position_id]["ok"] is False and rows[b.position_id]["ok"] is True


def test_a_raising_reinstate_is_retried_every_reconcile_while_a_broker_reject_still_doubles_its_backoff(tmp_path):
    """Trading-safety LOW-b on b831beb8: a modify that raised (no answer: nothing to learn from the broker) is retried
    on the next reconcile pass, reconcile_every_s later, never doubled; a real reject keeps 30 s, then 60 s."""
    pb = _ModifyRaises()
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    a = eng._execute(_prop("icm-demo-72-a"), AGENT, 0.1, SL, TP, requested=2400.2)
    b = eng._execute(_prop("icm-demo-72-b"), AGENT, 0.1, SL, TP, requested=2400.2)
    assert a is not None and b is not None and a.position_id is not None and b.position_id is not None
    ra, rb_ = a.position_id, b.position_id
    for pid in (ra, rb_):
        pb._positions[pid].sl = None
    pb.bad, pb.rejected = {ra}, {rb_}
    every = pd.Timedelta(seconds=eng.cfg.reconcile_every_s)
    assert every == pd.Timedelta(seconds=30)
    eng._reconcile(T0)
    assert eng._modify_backoff[ra] == (0, T0 + every)
    assert eng._modify_backoff[rb_] == (1, T0 + every)
    eng._reconcile(T0 + every)                              # the next reconcile pass: both are sent again
    assert pb.calls.count(ra) == 2 and pb.calls.count(rb_) == 2
    assert eng._modify_backoff[ra] == (0, T0 + 2 * every)    # never doubled
    assert eng._modify_backoff[rb_] == (2, T0 + every + 2 * every)   # a reject: 30 s, then 60 s
    eng._reconcile(T0 + 2 * every)
    assert pb.calls.count(ra) == 3 and pb.calls.count(rb_) == 2     # the rejected one still waits out its 60 s


def test_a_refused_connection_on_place_order_is_bridge_unavailable_and_an_ambiguous_order(tmp_path):
    """Trading-safety LOW-a on b831beb8: a send whose connection failed may have reached the bridge, so it stays the
    plain BridgeUnavailable (never BridgeBackingOff) and the order is unanswered, its row AMBIGUOUS (BACKLOG 72)."""
    def refused(url: str, data: str, **kw: Any) -> Any:
        raise requests.ConnectionError("Connection refused")

    rb = RemoteBroker("http://bridge", TOKEN, post=refused, backoff=BridgeBackoff(clock=Clock()))
    with pytest.raises(BridgeUnavailable) as caught:
        rb.place_order(OrderIntent(client_order_id=PID, symbol="XAUUSD", side=1, lots=0.1, sl=SL, tp=TP, magic=260101))
    assert type(caught.value) is BridgeUnavailable
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    eng.broker = RemoteBroker("http://bridge", TOKEN, post=refused, backoff=BridgeBackoff(clock=Clock()))
    res = eng._execute(_prop(PID), AGENT, 0.1, SL, TP, requested=2400.2)
    assert res is not None and order_send.unanswered(res) and res.message == f"{order_send.UNANSWERED}: BridgeUnavailable"
    assert eng._orders[PID].status == unconfirmed.AMBIGUOUS


class Hung:
    """The tunnel to a bridge that hangs (SRE 2026-12-10, icm-probe 12-09: three ~4 min stalls, ReadTimeouts): while the
    clock is in [down_from, up_at) every request waits out the client's full timeout (the clock moves on by it) and
    raises ReadTimeout; otherwise it goes to the real bridge."""

    def __init__(self, clock: Clock, down_from: float = float("inf"), up_at: float = float("inf")) -> None:
        self.clock, self.down_from, self.up_at = clock, down_from, up_at
        self.seen: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        method = json.loads(data)["method"]
        self.seen.append((self.clock.t, method))
        if self.down_from <= self.clock.t < self.up_at:
            self.clock.t += kw["timeout"]
            raise requests.ReadTimeout("Read timed out")
        return requests.post(url, data=data, **kw)


PASS_BOUND_S = 30.0     # the target for one engine pass against a dead bridge (the watchdog restarts at 300 s)


def test_a_multi_book_pass_against_a_hung_bridge_waits_out_one_timeout_not_one_per_call(tmp_path) -> None:
    """Before: every book's tick read, positions read and close waited its own 10 s (twice for a read), 190 s a pass on
    icm-probe. After: the first timeout holds every later call of the pass, so the pass waits out one timeout."""
    from tests.test_due_books_first import _engine as multi_engine
    clock = Clock()
    hung = Hung(clock, down_from=0.0)
    rb = RemoteBroker("http://bridge", TOKEN, post=hung, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
    eng = multi_engine(tmp_path)
    assert len(eng.books) >= 6
    eng.broker = rb
    books.account_pass(eng, rb, engine_pass)
    assert clock.t <= rb.timeout_s + 1e-9 < PASS_BOUND_S, hung.seen
    assert len(hung.seen) == 1


def test_an_exit_lands_on_the_first_pass_after_a_hung_bridge_answers_again(served, tmp_path) -> None:
    """Exits are never gated: the hold only spaces the calls out. Worst case after the bridge is back: the hold window,
    one probe already in flight, one loop sleep, then the real sequence (tick, positions, close)."""
    url, pb = served
    clock = Clock()
    hung = Hung(clock)
    rb = RemoteBroker(url, TOKEN, post=hung, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
    eng, _ = _engine(tmp_path, pb)
    eng.broker = rb
    eng.clock = lambda: T0 + pd.Timedelta(seconds=clock.t)
    res = eng._execute(_prop(PID), AGENT, 0.1, SL, TP, requested=2400.2)
    assert res is not None and res.ok and res.position_id is not None
    pid = res.position_id
    hung.down_from, hung.up_at = clock.t, clock.t + 240.0     # a 4 min stall, as on 12-09
    eng._policy_close(pid, eng.open[pid], "time_exit")
    assert pid in eng._close_due and [p.position_id for p in pb.positions()] == [pid]
    done, longest = None, 0.0
    while clock.t < hung.up_at + 60.0:
        pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))
        start = clock.t
        engine_pass(eng, rb, "XAUUSD")
        longest = max(longest, clock.t - start)
        if not pb.positions():
            done = clock.t
            break
        clock.t += LOOP_SLEEP_S
    assert longest <= max(rb.timeout_s, rb.order_timeout_s) + 1e-6 < PASS_BOUND_S
    assert done is not None, hung.seen[-6:]
    assert done <= hung.up_at + TIMEOUT_HOLD_S + max(rb.timeout_s, rb.order_timeout_s) + LOOP_SLEEP_S + 0.05
    sent_down = [m for t, m in hung.seen if hung.down_from <= t < hung.up_at]
    assert len(sent_down) <= 240.0 / (rb.timeout_s + TIMEOUT_HOLD_S) + 2     # one probe per window, not per call
    after = [m for t, m in hung.seen if t >= hung.up_at]
    assert "close" in after and after.index("last_tick") < after.index("close")
    assert any(m in ("positions", "account_positions") for m in after[:after.index("close")])
    assert pid not in eng.open and pid not in eng._close_due


@pytest.mark.parametrize("exc, warned", [(BridgeBackingOff(f"{BACKING_OFF_REFUSAL}: held, nothing sent"), False),
                                         (BridgeUnavailable("bridge ticks_many: ReadTimeout"), True)])
def test_a_quote_batch_skipped_by_the_hold_is_not_warned_on_every_fast_pass(exc, warned, caplog) -> None:
    """A held client makes passes fast (about eight per hold window); the client already warned once for the outage, so
    a batch it did not send is DEBUG, while a batch that really failed stays a WARNING. Either way each book reads its
    own last_tick this pass."""
    class Broker:
        def ticks_many(self, symbols: Any, since: Any) -> Any:
            raise exc

    feed = books.QuoteFeed(Broker())
    with caplog.at_level(logging.DEBUG, logger="goldbot.engine"):
        feed.refresh(["XAUUSD", "XAGUSD"], T0)
    rows = [r for r in caplog.records if "ticks_many failed" in r.getMessage()]
    assert len(rows) == 1 and (rows[0].levelno == logging.WARNING) is warned
    assert feed.latest == {} and feed.batched


class Behind:
    """A bridge without an order lane while our own order holds its terminal until `release`: a request that would wait
    past its client's timeout times out there; one sent closer to the release is answered when the order lets go."""

    def __init__(self, clock: Clock, release: float) -> None:
        self.clock, self.release = clock, release

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        if self.clock.t < self.release:
            if self.clock.t + kw["timeout"] <= self.release:
                self.clock.t += kw["timeout"]
                raise requests.ReadTimeout("Read timed out")
            self.clock.t = self.release
        return requests.post(url, data=data, **kw)


def test_without_an_order_lane_an_exit_behind_our_own_order_lands_within_the_documented_bound(served, tmp_path):
    """order_send.exit_delay_bound_s (no order lane): the order's hold, plus TIMEOUT_HOLD_S (a read that timed out
    just before the order let go holds the client), plus one pass. Order holds over one whole probe cycle are tried,
    so every phase of the release against the client's timeouts is; the worst needs the hold's share of the bound."""
    url, pb = served
    clock = Clock()
    over = []                                                  # how long after the order let go each exit landed
    for k in range(int((order_send.READ_TIMEOUT_S + TIMEOUT_HOLD_S) / 0.25)):
        clock.t = 1000.0 * (k + 1)                             # the terminal's quotes only move forward
        rb = RemoteBroker(url, TOKEN, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
        eng, _ = _engine(tmp_path / str(k), pb)
        eng.broker = rb
        eng.clock = lambda: T0 + pd.Timedelta(seconds=clock.t)
        pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))
        res = eng._execute(_prop(f"{PID}-{k}"), AGENT, 0.1, SL, TP, requested=2400.2)
        assert res is not None and res.ok and res.position_id is not None
        pid = res.position_id
        hold = 30.0 + 0.25 * k
        release = clock.t + hold
        rb._post = Behind(clock, release=release)              # our order holds the terminal from here
        eng._policy_close(pid, eng.open[pid], "time_exit")      # its close waits out order_timeout_s: unknown, kept due
        done = None
        while clock.t < release + 60.0:
            pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))
            engine_pass(eng, rb, "XAUUSD")
            if pid not in {p.position_id for p in pb.positions()}:
                done = clock.t
                break
            clock.t += LOOP_SLEEP_S
        assert done is not None and done >= release, (k, done, release)
        assert done - release + hold <= order_send.exit_delay_bound_s(hold, order_lane=False), (k, done - release)
        over.append(done - release)
    assert max(over) > order_send.PASS_S, over                 # the bound before the hold was not enough


class Starving:
    """Trading-safety H1 on e2a127c0: the bridge is alive, but its quote batch (ticks_many) alone waits out the client's
    timeout; every other call goes to the real bridge and answers at once."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.seen: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        method = json.loads(data)["method"]
        self.seen.append((self.clock.t, method))
        if method == "ticks_many":
            self.clock.t += kw["timeout"]
            raise requests.ReadTimeout("Read timed out")
        return requests.post(url, data=data, **kw)


def test_a_due_close_reaches_a_bridge_whose_quote_batch_alone_keeps_timing_out(served, tmp_path) -> None:
    """The loop's multi-book pass (books.account_pass with a QuoteFeed, so ticks_many is its first call): a time exit
    decided while the client is held reaches the bridge within TIMEOUT_HOLD_S and two passes. With one shared hold the
    batch was always the post-hold probe and no close ever went out."""
    url, pb = served
    clock = Clock()
    tunnel = Starving(clock)
    rb = RemoteBroker(url, TOKEN, post=tunnel, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
    eng, _ = _engine(tmp_path, pb)
    eng.clock = lambda: T0 + pd.Timedelta(seconds=clock.t)
    res = eng._execute(_prop(PID), AGENT, 0.1, SL, TP, requested=2400.2)
    assert res is not None and res.ok and res.position_id is not None
    pid = res.position_id
    eng.broker = rb
    feed = books.QuoteFeed(rb)
    pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))
    books.account_pass(eng, rb, engine_pass, feed)            # the batch times out: the client is held
    assert rb.backoff.held_left("last_tick") > 0.0
    decided = clock.t
    eng._policy_close(pid, eng.open[pid], "time_exit")         # held: not sent, kept due
    assert pid in eng._close_due and [p.position_id for p in pb.positions()] == [pid]
    passes = 0
    while pb.positions() and clock.t < decided + 120.0:
        clock.t += LOOP_SLEEP_S
        pb.on_tick(_tick(T0 + pd.Timedelta(seconds=clock.t)))
        books.account_pass(eng, rb, engine_pass, feed)
        passes += 1
    assert not pb.positions(), [m for _, m in tunnel.seen[-8:]]
    one_pass = rb.timeout_s + LOOP_SLEEP_S                     # a pass whose batch times out
    assert clock.t - decided <= TIMEOUT_HOLD_S + 2 * one_pass, (clock.t - decided, passes)
    assert pid not in eng.open and pid not in eng._close_due


def test_a_tick_read_held_after_our_own_late_order_is_excused_for_the_hold_too(tmp_path) -> None:
    """Trading-safety L2: a read that timed out behind our own order holds the client TIMEOUT_HOLD_S, so a held read
    (BridgeBackingOff) is excused that much past the late reply's EXCUSE_S; any other failure is not."""
    import time as _time
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    eng, _ = _engine(tmp_path, pb)
    eng.order_sender = Sender(pb, wait_s=0.05)
    eng.order_sender.excuse_until = _time.monotonic() - 0.5        # the late reply's EXCUSE_S just ran out
    held = BridgeBackingOff(f"{BACKING_OFF_REFUSAL}: bridge last_tick: held, nothing sent")
    assert order_send.excused(eng, held)
    assert not order_send.excused(eng, BridgeUnavailable("bridge last_tick: ReadTimeout"))
    eng.order_sender.excuse_until = _time.monotonic() - TIMEOUT_HOLD_S - 0.5
    assert not order_send.excused(eng, held)


def test_a_look_up_skipped_by_the_hold_is_logged_quietly_not_as_an_exception(monkeypatch, caplog) -> None:
    """Code review LOW (b): a look-up whose bridge read was held (BridgeBackingOff, nothing sent) is retried next pass
    and logged at DEBUG; any other failure keeps its traceback."""
    from types import SimpleNamespace
    calls: list[Exception] = []

    def look(*a: Any, **kw: Any) -> bool:
        raise calls[-1]
    monkeypatch.setattr(unconfirmed, "_look", look)
    eng = SimpleNamespace(_looks=SimpleNamespace(last=None), _last_tick=None, _quote_invalid_since=None,
                          _orders={"c": SimpleNamespace(status=unconfirmed.AMBIGUOUS)})
    with caplog.at_level(logging.DEBUG, logger="goldbot.engine"):
        calls.append(BridgeBackingOff(f"{BACKING_OFF_REFUSAL}: held, nothing sent"))
        assert unconfirmed.resolve(eng, {}) is False      # type: ignore[arg-type]
        assert [r.levelno for r in caplog.records if "look-up" in r.getMessage()] == [logging.DEBUG]
        caplog.clear()
        calls.append(ValueError("malformed deal row"))
        unconfirmed.resolve(eng, {})                      # type: ignore[arg-type]
        assert [r.levelno for r in caplog.records if "look-up" in r.getMessage()] == [logging.ERROR]
