"""The bridge client backs off a refusing bridge (SRE 2026-12-02: during a 4 s bridge restart the icm-probe tunnel
logged 386 refused connections, up to 128 a second, the engine's passes calling straight through). Capped exponential
backoff with jitter, 50 ms rising to 0.5 s, for every call (trading-safety L1, option a: one cap, no exit special
case). A call inside a backoff window raises BridgeBackingOff (a BridgeUnavailable) with nothing sent; any answer
resets it, and a refusal long after the last one starts a new streak (code review L2)."""
from __future__ import annotations

import functools
import logging
from typing import Any

import pytest
import requests

from goldbot.execution import bridge_backoff
from goldbot.execution.bridge import BridgeBackingOff, BridgeUnavailable, RemoteBroker
from goldbot.execution.bridge_backoff import BACKOFF_FIRST_S, BACKOFF_MAX_S, JITTER, BridgeBackoff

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


def test_a_read_timeout_is_not_a_refusal_and_arms_no_backoff() -> None:
    clock = Clock()

    def slow(url: str, data: str, **kw: Any) -> Any:
        raise requests.ReadTimeout("slow")

    rb = RemoteBroker("http://bridge", TOKEN, post=slow, backoff=BridgeBackoff(clock=clock, sleep=clock.sleep))
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")
    assert rb.backoff.failures == 0


def test_the_wait_doubles_from_fifty_ms_to_a_half_second_cap_never_shorter_than_the_nominal_step() -> None:
    clock = Clock()
    for rand, scale in ((0.0, 1.0), (1.0, 1 + JITTER)):
        b = BridgeBackoff(clock=clock, sleep=clock.sleep, rand=functools.partial(float, rand))
        waits = []
        for _ in range(8):
            b.refused()
            waits.append(round(b.wait_left(), 6))
        assert waits == [round(min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** k) * scale, 6) for k in range(8)]
