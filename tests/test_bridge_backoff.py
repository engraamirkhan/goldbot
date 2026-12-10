"""The bridge client backs off a refusing bridge (SRE 2026-12-02: during a 4 s bridge restart the icm-probe tunnel
logged 386 refused connections, up to 128 a second, the engine's passes calling straight through). Capped exponential
backoff with jitter, 50 ms rising to 0.5 s, for every call (trading-safety L1, option a: one cap, no exit special
case). A call inside a backoff window raises BridgeBackingOff (a BridgeUnavailable) with nothing sent; any answer
resets it, and a refusal long after the last one starts a new streak (code review L2). A timeout (SRE 2026-12-10: a
hung bridge cost every call of a pass its own 10 s) is never retried and holds every call for TIMEOUT_HOLD_S, after
which one call probes the bridge."""
from __future__ import annotations

import functools
import json
import logging
from typing import Any

import pandas as pd
import pytest
import requests

from goldbot.execution import bridge_backoff
from goldbot.execution.bridge import BACKING_OFF_REFUSAL, BridgeBackingOff, BridgeUnavailable, RemoteBroker
from goldbot.execution.bridge_backoff import (
    BACKOFF_FIRST_S,
    BACKOFF_MAX_S,
    JITTER,
    METHOD_HOLD_MAX_S,
    TIMEOUT_HOLD_S,
    BridgeBackoff,
)
from goldbot.execution.broker import OrderIntent

TOKEN = "t" * 40
RTT_S = 0.001                                  # a refused connect through the local tunnel answers in about 1 ms

TICK = (b'{"result": {"__record__": "Tick", "data": {"ts_utc": {"__ts__": "2025-03-05T10:00:00+00:00"}, '
        b'"bid": 1, "ask": 2}}}')


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class Bridge:
    """A bridge that refuses every connection while the clock is before `up_at` (or `refuse_again`), then answers."""

    def __init__(self, clock: Clock, up_at: float = float("inf")) -> None:
        self.clock, self.up_at = clock, up_at
        self.attempts: list[float] = []
        self.refuse_again = False

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        self.attempts.append(self.clock.t)
        self.clock.t += RTT_S
        if self.clock.t < self.up_at or self.refuse_again:
            raise requests.ConnectionError("Connection refused")
        resp = requests.Response()
        resp.status_code = 200
        resp._content = TICK
        return resp


def _client(clock: Clock, bridge: Bridge, rand: float) -> RemoteBroker:
    return RemoteBroker("http://bridge", TOKEN, post=bridge,
                        backoff=BridgeBackoff(clock=clock, sleep=clock.sleep, rand=functools.partial(float, rand)))


def _hammer(rb: RemoteBroker, clock: Clock, until: float, every_s: float = 1 / 128) -> None:
    """The engine's reads at the incident's rate: a last_tick every 7.8 ms, failures swallowed as engine_pass does."""
    while clock.t < until:
        try:
            rb.last_tick("XAUUSD")
        except BridgeUnavailable:
            pass
        clock.t += every_s


@pytest.mark.parametrize("rand", [0.0, 1.0])     # the shortest and the longest jittered waits
def test_reads_against_a_refusing_bridge_make_about_five_attempts_a_second_or_fewer(rand: float) -> None:
    clock = Clock()
    bridge = Bridge(clock)
    _hammer(_client(clock, bridge, rand), clock, until=10.0)
    for start in [x / 10 for x in range(0, 91)]:          # every 1 s window over the 10 s, the restart's first included
        assert sum(start <= a < start + 1.0 for a in bridge.attempts) <= 5, start
    assert len([a for a in bridge.attempts if a < 4.0]) / 4.0 <= 5       # the incident's 4 s restart: was 128 a second


def test_a_call_inside_the_backoff_window_sends_nothing_and_raises_bridge_backing_off() -> None:
    clock = Clock()
    bridge = Bridge(clock)
    rb = _client(clock, bridge, 1.0)
    with pytest.raises(BridgeUnavailable):     # refused twice (the read's one retry): the window is now about 100 ms
        rb.last_tick("XAUUSD")
    sent = len(bridge.attempts)
    for call in (lambda: rb.last_tick("XAUUSD"), lambda: rb.close(1)):
        with pytest.raises(BridgeBackingOff, match="nothing sent"):
            call()
    assert len(bridge.attempts) == sent
    assert issubclass(BridgeBackingOff, BridgeUnavailable)     # every caller catching BridgeUnavailable still does


def test_closes_back_off_like_every_other_call_with_one_cap() -> None:
    """Trading-safety L1 (a): no exit special case; the engine's own close retry (CLOSE_RETRY_MIN_S, a fresh tick and a
    positions read first) decides an exit's cadence, and one 0.5 s cap keeps it inside the 6.5 s exit SLO."""
    assert not hasattr(bridge_backoff, "EXIT_BACKOFF_MAX_S") and not hasattr(bridge_backoff, "EXIT_METHODS")
    assert BACKOFF_MAX_S == 0.5
    b = BridgeBackoff(clock=Clock(), rand=functools.partial(float, 1.0))
    for _ in range(10):
        b.refused()
    assert b.wait_left() == pytest.approx(BACKOFF_MAX_S * (1 + JITTER))


def test_the_backoff_resets_after_a_success() -> None:
    clock = Clock()
    bridge = Bridge(clock, up_at=5.0)
    rb = _client(clock, bridge, 1.0)
    _hammer(rb, clock, until=5.0)
    assert rb.backoff.failures >= 5
    clock.t += 2 * BACKOFF_MAX_S                # the window has passed: the bridge is up again
    assert rb.last_tick("XAUUSD").bid == 1
    assert rb.backoff.failures == 0 and rb.backoff.wait_left() == 0.0
    bridge.refuse_again = True                  # a fresh refusal starts at the first step, not at the cap
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")
    assert 0.0 < rb.backoff.wait_left() <= 2 * BACKOFF_FIRST_S * (1 + JITTER) + 1e-9


def test_a_refusal_long_after_the_last_one_starts_a_new_streak_and_warns_again(caplog) -> None:
    """Code review L2: a client that was idle (no call for more than 2 x BACKOFF_MAX_S since its last refusal) never
    meets the next outage at the cap: its window restarts at 50 ms and the backing-off WARNING is logged again."""
    clock = Clock()
    bridge = Bridge(clock)
    rb = _client(clock, bridge, 1.0)
    with caplog.at_level(logging.WARNING, logger="goldbot.bridge"):
        _hammer(rb, clock, until=3.0)
        assert rb.backoff.wait_left() > 0.0 or rb.backoff.failures >= 5
        clock.t += 2 * BACKOFF_MAX_S + 0.01     # idle past the stale limit
        with pytest.raises(BridgeUnavailable):
            rb.last_tick("XAUUSD")
    assert rb.backoff.failures == 2             # the new streak's refusal and the read's one retry
    assert 0.0 < rb.backoff.wait_left() <= 2 * BACKOFF_FIRST_S * (1 + JITTER) + 1e-9
    assert sum("backing off" in r.getMessage() for r in caplog.records) == 2


def test_a_refusal_within_the_stale_limit_continues_the_streak() -> None:
    clock = Clock()
    b = BridgeBackoff(clock=clock, rand=functools.partial(float, 1.0))
    assert b.refused() is True                  # a new streak
    clock.t += 2 * BACKOFF_MAX_S - 0.01
    assert b.refused() is False and b.failures == 2


def test_a_read_retries_once_after_a_first_refusal_but_orders_and_exits_never_retry() -> None:
    clock = Clock()
    bridge = Bridge(clock, up_at=RTT_S * 1.5)     # refuses the first attempt only
    assert _client(clock, bridge, 1.0).last_tick("XAUUSD").bid == 1
    assert len(bridge.attempts) == 2 and bridge.attempts[1] - bridge.attempts[0] >= BACKOFF_FIRST_S
    for method, args in (("close", (1,)), ("modify", (1, 2390.0, None))):
        clock = Clock()
        once = Bridge(clock, up_at=RTT_S * 1.5)
        with pytest.raises(BridgeUnavailable):
            getattr(_client(clock, once, 1.0), method)(*args)
        assert len(once.attempts) == 1


class Hanging:
    """A bridge that never answers while the clock is before `up_at`: each request waits out the client's full timeout
    (the clock moves on by it) and raises `exc` (ReadTimeout by default), as icm-probe's bridge did on 2026-12-09."""

    def __init__(self, clock: Clock, up_at: float = float("inf"), exc: type[Exception] = requests.ReadTimeout) -> None:
        self.clock, self.up_at, self.exc = clock, up_at, exc
        self.sent: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        self.sent.append((self.clock.t, json.loads(data)["method"]))
        if self.clock.t < self.up_at:
            self.clock.t += kw["timeout"]
            raise self.exc("Read timed out")
        self.clock.t += RTT_S
        resp = requests.Response()
        resp.status_code = 200
        resp._content = TICK
        return resp


def _hanging_client(clock: Clock, bridge: Hanging) -> RemoteBroker:
    return RemoteBroker("http://bridge", TOKEN, post=bridge, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))


def test_a_read_timeout_makes_every_later_call_fail_fast_unsent_for_the_hold_window() -> None:
    """SRE 2026-12-10: a ReadTimeout armed no backoff, so each of a pass's calls waited out its own 10 s (twice for a
    read) against a dead bridge and one pass took 190 s. Now the first timeout holds every later call for
    TIMEOUT_HOLD_S: each raises BridgeBackingOff at once, nothing sent."""
    clock = Clock()
    bridge = Hanging(clock)
    rb = _hanging_client(clock, bridge)
    with pytest.raises(BridgeUnavailable) as first:
        rb.last_tick("XAUUSD")
    assert type(first.value) is BridgeUnavailable and "ReadTimeout" in str(first.value)
    assert len(bridge.sent) == 1                        # a timed-out read is not retried into a second full timeout
    t = clock.t
    for call in (lambda: rb.last_tick("XAUUSD"), lambda: rb.account(), lambda: rb.close(1),
                 lambda: rb.place_order(OrderIntent(client_order_id="c", symbol="XAUUSD", side=1, lots=0.1,
                                                    sl=2390.0, tp=2410.0, magic=260101))):
        with pytest.raises(BridgeBackingOff, match=f"^{BACKING_OFF_REFUSAL}: .*nothing sent"):
            call()
    assert len(bridge.sent) == 1 and clock.t == t       # no wait, nothing sent


def test_after_the_hold_window_one_call_probes_the_bridge_and_an_answer_clears_the_hold() -> None:
    clock = Clock()
    bridge = Hanging(clock, up_at=30.0)
    rb = _hanging_client(clock, bridge)
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")                          # times out at t=10
    clock.t += TIMEOUT_HOLD_S - 0.01
    with pytest.raises(BridgeBackingOff):
        rb.last_tick("XAUUSD")
    clock.t += 0.02
    with pytest.raises(BridgeUnavailable) as probe:     # the window has passed: one call goes out, and times out again
        rb.last_tick("XAUUSD")
    assert type(probe.value) is BridgeUnavailable and len(bridge.sent) == 2
    clock.t = 30.0 + TIMEOUT_HOLD_S                     # the bridge is back and the window has passed
    assert rb.last_tick("XAUUSD").bid == 1
    assert rb.backoff.held_left("last_tick") == 0.0 and rb.backoff.timeouts == 0
    assert rb.last_tick("XAUUSD").bid == 1 and len(bridge.sent) == 4     # every call goes straight out again


def test_a_connect_timeout_holds_like_a_read_timeout() -> None:
    """requests.ConnectTimeout is both a ConnectionError and a Timeout: it costs a full timeout, so it holds."""
    clock = Clock()
    bridge = Hanging(clock, exc=requests.ConnectTimeout)
    rb = _hanging_client(clock, bridge)
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")
    assert len(bridge.sent) == 1 and rb.backoff.held_left("last_tick") == pytest.approx(TIMEOUT_HOLD_S)
    with pytest.raises(BridgeBackingOff):
        rb.last_tick("XAUUSD")


@pytest.mark.parametrize("method", ["place_order", "close", "modify"])
def test_an_order_call_that_times_out_stays_a_plain_bridge_unavailable_and_is_never_resent(method: str) -> None:
    """Its outcome is unknown (it may have reached the terminal): never BridgeBackingOff (which the entry path reads as
    a definite "not sent"), never retried; the engine's look-up by client order id settles it (BACKLOG 72)."""
    clock = Clock()
    bridge = Hanging(clock)
    rb = _hanging_client(clock, bridge)
    args: dict[str, tuple[Any, ...]] = {
        "place_order": (OrderIntent(client_order_id="c", symbol="XAUUSD", side=1, lots=0.1, sl=2390.0, tp=2410.0,
                                    magic=260101),),
        "close": (1,), "modify": (1, 2390.0, None)}
    with pytest.raises(BridgeUnavailable) as caught:
        getattr(rb, method)(*args[method])
    assert type(caught.value) is BridgeUnavailable and not isinstance(caught.value, BridgeBackingOff)
    assert [m for _, m in bridge.sent] == [method]
    assert bridge.sent[0] == (0.0, method) and clock.t == rb.order_timeout_s


def test_a_timing_out_bridge_is_warned_once_per_outage_and_its_recovery_logged(caplog) -> None:
    clock = Clock()
    bridge = Hanging(clock, up_at=60.0)
    rb = _hanging_client(clock, bridge)
    with caplog.at_level(logging.INFO, logger="goldbot.bridge"):
        while clock.t < 60.0:
            try:
                rb.last_tick("XAUUSD")
            except BridgeUnavailable:
                pass
            clock.t += 0.25
        clock.t += TIMEOUT_HOLD_S
        assert rb.last_tick("XAUUSD").bid == 1
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "did not answer" in warned[0].getMessage()
    assert any("answering again" in r.getMessage() and "timed out" in r.getMessage() for r in caplog.records)


def test_a_refused_connection_still_backs_off_for_milliseconds_not_the_timeout_hold() -> None:
    clock = Clock()
    rb = _client(clock, Bridge(clock), 1.0)
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")
    assert rb.backoff.held_left("last_tick") == 0.0 and rb.backoff.timeouts == 0
    assert 0.0 < rb.backoff.wait_left() <= 2 * BACKOFF_FIRST_S * (1 + JITTER) + 1e-9


def test_the_wait_doubles_from_fifty_ms_to_a_half_second_cap_never_shorter_than_the_nominal_step() -> None:
    clock = Clock()
    for rand, scale in ((0.0, 1.0), (1.0, 1 + JITTER)):
        b = BridgeBackoff(clock=clock, sleep=clock.sleep, rand=functools.partial(float, rand))
        waits = []
        for _ in range(8):
            b.refused()
            waits.append(round(b.wait_left(), 6))
        assert waits == [round(min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** k) * scale, 6) for k in range(8)]


class Starved:
    """Trading-safety H1 on e2a127c0: a live bridge on which one read (`slow`, ticks_many by default) always waits out
    the client's timeout while every other call answers in a few milliseconds."""

    def __init__(self, clock: Clock, slow: str = "ticks_many") -> None:
        self.clock, self.slow = clock, slow
        self.sent: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        method = json.loads(data)["method"]
        self.sent.append((self.clock.t, method))
        if method == self.slow:
            self.clock.t += kw["timeout"]
            raise requests.ReadTimeout("Read timed out")
        self.clock.t += RTT_S
        resp = requests.Response()
        resp.status_code = 200
        resp._content = TICK if method == "last_tick" else b'{"result": null}'
        return resp


def _pass(rb: RemoteBroker) -> None:
    """A multi-book pass's calls in order: the quote batch first (books.QuoteFeed), then the exits' reads and a close."""
    for call in (lambda: rb.ticks_many(["XAUUSD"], pd.Timestamp("2026-12-10", tz="UTC")),
                 lambda: rb.last_tick("XAUUSD"), lambda: rb.positions(), lambda: rb.close(1)):
        try:
            call()
        except BridgeUnavailable:
            pass


def test_a_read_that_alone_keeps_timing_out_is_held_on_its_own_and_the_exits_keep_reaching_the_bridge() -> None:
    """H1: ticks_many is the first call of every pass, so with one shared hold it was always the probe, timed out and
    re-armed the hold: no close reached the bridge in 455 s. Now its own hold doubles (2 x TIMEOUT_HOLD_S up to
    METHOD_HOLD_MAX_S) while any other method probes after TIMEOUT_HOLD_S."""
    clock = Clock()
    bridge = Starved(clock)
    rb = _hanging_client(clock, bridge)       # type: ignore[arg-type]
    while clock.t < 455.0:
        _pass(rb)
        clock.t += 0.25
    closes = [t for t, m in bridge.sent if m == "close"]
    assert closes and closes[0] <= rb.timeout_s + TIMEOUT_HOLD_S + 2 * 0.25 + 0.01, closes[:3]
    gaps = [b - a for a, b in zip(closes, closes[1:])]
    assert max(gaps) <= rb.timeout_s + TIMEOUT_HOLD_S + 2 * 0.25 + 0.01      # at worst one batch timeout apart
    batches = [t for t, m in bridge.sent if m == "ticks_many"]
    assert len(batches) <= 455.0 / METHOD_HOLD_MAX_S + 5                    # its hold doubled to the cap
    assert [round(b - a - rb.timeout_s) for a, b in zip(batches, batches[1:])][:4] == [4, 8, 16, 30]


def test_a_fully_hung_bridge_still_costs_about_one_timeout_per_pass() -> None:
    clock = Clock()
    rb = _hanging_client(clock, Hanging(clock))
    for _ in range(40):
        start = clock.t
        _pass(rb)
        assert clock.t - start <= max(rb.timeout_s, rb.order_timeout_s)
        clock.t += 0.25


@pytest.mark.parametrize("method, call", [
    ("last_tick", lambda rb: rb.last_tick("XAUUSD")), ("positions", lambda rb: rb.positions()),
    ("account_positions", lambda rb: rb.account_positions()), ("close", lambda rb: rb.close(1))])
def test_exit_reads_and_order_calls_are_never_held_longer_than_the_common_hold(method: str, call: Any) -> None:
    """The reads an exit needs (EXIT_READS) and the order calls probe again every TIMEOUT_HOLD_S however often they time
    out: an exit is never pushed back by an escalating hold."""
    clock = Clock()
    rb = _hanging_client(clock, Starved(clock, slow=method))     # type: ignore[arg-type]
    for _ in range(6):
        with pytest.raises(BridgeUnavailable):
            call(rb)
        assert rb.backoff.held_left(method) == pytest.approx(TIMEOUT_HOLD_S)
        clock.t += TIMEOUT_HOLD_S


def test_after_the_hold_only_one_caller_probes_until_its_answer_or_its_timeout() -> None:
    """Code review LOW (a): the first call after the hold that is actually sent claims the probe; the others stay held
    while it is in flight, and the slot is freed when its post returns or raises."""
    clock = Clock()
    b = BridgeBackoff(clock=clock)
    b.timed_out("last_tick", escalate=False)
    clock.t += TIMEOUT_HOLD_S
    assert b.held_left("last_tick") == 0.0                        # nothing claimed by asking
    assert b.claim_probe(10.0) is True                            # this caller probes
    assert b.claim_probe(10.0) is False and b.held_left("positions") == pytest.approx(10.0)
    clock.t += 3.0
    assert b.held_left("positions") == pytest.approx(7.0)
    b.release_probe()                                             # its post returned (answer, refusal or timeout)
    assert b.held_left("positions") == 0.0 and b.claim_probe(10.0) is True
    b.answered("last_tick")
    b.release_probe()
    assert b.claim_probe(10.0) is None                            # no outage: nothing to claim, nothing held


class Restarting:
    """Trading-safety delta M1 of f09cf145: one timeout (the bridge hung), then the bridge restarts and refuses every
    connection until `up_at`, then answers."""

    def __init__(self, clock: Clock, up_at: float) -> None:
        self.clock, self.up_at = clock, up_at
        self.sent: list[tuple[float, str]] = []

    def __call__(self, url: str, data: str, **kw: Any) -> Any:
        method = json.loads(data)["method"]
        self.sent.append((self.clock.t, method))
        if len(self.sent) == 1:
            self.clock.t += kw["timeout"]
            raise requests.ReadTimeout("hung")
        if self.clock.t < self.up_at:
            self.clock.t += 0.002
            raise requests.ConnectionError("Connection refused")
        self.clock.t += 0.05
        resp = requests.Response()
        resp.status_code = 200
        resp._content = TICK if method == "last_tick" else b'{"result": null}'
        return resp


@pytest.mark.parametrize("up_at", [12.3, 22.2, 33.0])
def test_a_refusal_after_a_timeout_never_leaves_a_probe_claimed_with_nothing_in_flight(up_at: float) -> None:
    """M1: a call the refusal window stopped before sending claimed the probe slot and nothing ever freed it, so every
    call, closes included, was held 10-15 s after the bridge came back. Now only a call that is sent claims it: the
    close lands within one refusal step and one pass of the recovery, and the refusals keep their 0.5 s cadence."""
    clock = Clock()
    bridge = Restarting(clock, up_at)
    rb = RemoteBroker("http://bridge", TOKEN, post=bridge, backoff=BridgeBackoff(
        clock=clock, sleep=clock.sleep, rand=functools.partial(float, 0.0)))
    closed = None
    while closed is None and clock.t < up_at + 60.0:
        for name, call in (("last_tick", lambda: rb.last_tick("XAUUSD")), ("positions", lambda: rb.positions()),
                           ("close", lambda: rb.close(1))):
            try:
                call()
                if name == "close":
                    closed = clock.t
            except BridgeUnavailable:
                pass
        clock.t += 0.25
    assert closed is not None
    assert closed - up_at <= BACKOFF_MAX_S * (1 + JITTER) + 0.25 + 0.2, closed - up_at
    during = [t for t, _ in bridge.sent if rb.timeout_s + TIMEOUT_HOLD_S <= t < up_at]
    gaps = [b - a for a, b in zip(during, during[1:])]
    assert during and max(gaps) <= BACKOFF_MAX_S * (1 + JITTER) + 0.25 + 0.01, gaps


@pytest.mark.parametrize("method", ["last_tick", "close"])
def test_a_timeout_while_reading_the_body_counts_as_a_timeout(method: str) -> None:
    """Code review L1: requests raises ConnectionError(urllib3 ReadTimeoutError) when the timeout hits while the body is
    read (models.iter_content). It holds like a ReadTimeout and a read is not retried into a second timeout; an order
    call stays a plain BridgeUnavailable (its outcome unknown)."""
    from urllib3.exceptions import ReadTimeoutError
    clock = Clock()
    sent: list[str] = []

    def body_timeout(url: str, data: str, **kw: Any) -> Any:
        sent.append(json.loads(data)["method"])
        clock.t += kw["timeout"]
        raise requests.ConnectionError(ReadTimeoutError(None, url, "Read timed out."))  # type: ignore[arg-type]

    rb = RemoteBroker("http://bridge", TOKEN, post=body_timeout, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
    with pytest.raises(BridgeUnavailable) as caught:
        rb.last_tick("XAUUSD") if method == "last_tick" else rb.close(1)
    assert type(caught.value) is BridgeUnavailable and sent == [method]
    assert rb.backoff.timeouts == 1 and rb.backoff.failures == 0
    with pytest.raises(BridgeBackingOff):
        rb.positions()
