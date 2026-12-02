"""The bridge client backs off a refusing bridge (SRE 2026-12-02: during a 4 s bridge restart the icm-probe tunnel
logged 386 refused connections, up to 128 a second, the engine's passes calling straight through). Capped exponential
backoff with jitter, 50 ms rising to 1 s, on reads and entries; the exit path (close, modify) is capped at
EXIT_BACKOFF_MAX_S so an exit keeps several attempts inside the 6.5 s exit SLO and lands soon after the bridge is
back. A call inside a backoff window raises BridgeUnavailable with nothing sent; any answer resets it."""
from __future__ import annotations

import functools
from typing import Any

import pytest
import requests

from goldbot.engine.books import PASS_BUDGET_S
from goldbot.engine.order_send import ENTRY_PASS_S
from goldbot.execution import bridge_backoff
from goldbot.execution.bridge import BridgeUnavailable, RemoteBroker
from goldbot.execution.bridge_backoff import (
    BACKOFF_FIRST_S,
    BACKOFF_MAX_S,
    EXIT_BACKOFF_MAX_S,
    BridgeBackoff,
)

TOKEN = "t" * 40
EXIT_SLO_S = PASS_BUDGET_S + ENTRY_PASS_S      # order_send.exit_slo_s on a multi-book account (icm-probe): 6.5 s
RTT_S = 0.001                                  # a refused connect through the local tunnel answers in about 1 ms

TICK = (b'{"result": {"__record__": "Tick", "data": {"ts_utc": {"__ts__": "2025-03-05T10:00:00+00:00"}, '
        b'"bid": 1, "ask": 2}}}')
CLOSED = (b'{"result": {"__record__": "OrderResult", "data": {"ok": true, "retcode": 10009, "order_id": 1, '
          b'"position_id": 1, "filled_lots": 0.1, "price": 2400.0, "message": "done"}}}')


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class Bridge:
    """A bridge that refuses every connection while the clock is before `up_at`, then answers; counts attempts."""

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
        resp._content = CLOSED if '"close"' in data else TICK
        return resp


def _client(clock: Clock, bridge: Bridge, rand: float) -> RemoteBroker:
    return RemoteBroker("http://bridge", TOKEN, post=bridge,
                        backoff=BridgeBackoff(clock=clock, sleep=clock.sleep, rand=lambda: rand))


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


def test_a_call_inside_the_backoff_window_sends_nothing_and_raises_bridge_unavailable() -> None:
    clock = Clock()
    bridge = Bridge(clock)
    rb = _client(clock, bridge, 1.0)
    with pytest.raises(BridgeUnavailable):     # refused twice (the read's one retry): the window is now 100 ms
        rb.last_tick("XAUUSD")
    sent = len(bridge.attempts)
    with pytest.raises(BridgeUnavailable, match="backing off"):
        rb.last_tick("XAUUSD")
    assert len(bridge.attempts) == sent


def test_an_exit_against_a_bridge_back_at_three_seconds_completes_within_the_exit_slo() -> None:
    clock = Clock()
    bridge = Bridge(clock, up_at=3.0)
    rb = _client(clock, bridge, 1.0)            # the longest waits: reads have backed off to the full 1 s by then
    done = None
    while clock.t < EXIT_SLO_S and done is None:   # an engine pass: the tick read, then the decided close
        try:
            rb.last_tick("XAUUSD")
        except BridgeUnavailable:
            pass
        try:
            rb.close(1)
            done = clock.t
        except BridgeUnavailable:
            clock.t += 0.01                      # the engine's next pass (it sleeps 0.25 s; tighter is harsher here)
    assert done is not None and done <= 3.0 + EXIT_BACKOFF_MAX_S + 0.05
    assert done < EXIT_SLO_S


def test_the_exit_path_keeps_several_attempts_within_the_exit_slo_against_a_bridge_that_stays_down() -> None:
    clock = Clock()
    bridge = Bridge(clock)
    rb = _client(clock, bridge, 1.0)
    while clock.t < EXIT_SLO_S:
        try:
            rb.close(1)
        except BridgeUnavailable:
            pass
        clock.t += 0.01
    assert len(bridge.attempts) >= 10
    assert EXIT_BACKOFF_MAX_S * 10 <= EXIT_SLO_S < BACKOFF_MAX_S * 10


def test_the_backoff_resets_after_a_success() -> None:
    clock = Clock()
    bridge = Bridge(clock, up_at=5.0)
    rb = _client(clock, bridge, 1.0)
    _hammer(rb, clock, until=5.0)
    assert rb.backoff.failures >= 5
    clock.t += BACKOFF_MAX_S                    # the window has passed: the bridge is up again
    assert rb.last_tick("XAUUSD").bid == 1
    assert rb.backoff.failures == 0 and rb.backoff.wait_left(exit_path=False) == 0.0
    bridge.refuse_again = True                  # a fresh refusal starts at the first step, not at the cap
    with pytest.raises(BridgeUnavailable):
        rb.last_tick("XAUUSD")
    assert 0.0 < rb.backoff.wait_left(exit_path=False) <= 2 * BACKOFF_FIRST_S


def test_a_read_retries_once_after_a_first_refusal_but_orders_and_exits_never_retry() -> None:
    clock = Clock()
    bridge = Bridge(clock, up_at=RTT_S * 1.5)     # refuses the first attempt only
    assert _client(clock, bridge, 1.0).last_tick("XAUUSD").bid == 1
    assert len(bridge.attempts) == 2 and bridge.attempts[1] - bridge.attempts[0] >= BACKOFF_FIRST_S * 0.75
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


def test_the_wait_doubles_from_fifty_ms_to_a_one_second_cap_with_at_most_a_quarter_off_for_jitter() -> None:
    clock = Clock()
    for rand, scale in ((0.0, 1 - bridge_backoff.JITTER), (1.0, 1.0)):
        b = BridgeBackoff(clock=clock, sleep=clock.sleep, rand=functools.partial(float, rand))
        waits = []
        for _ in range(8):
            b.refused()
            waits.append(round(b.wait_left(exit_path=False), 6))
        assert waits == [round(min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** k) * scale, 6) for k in range(8)]
        assert b.wait_left(exit_path=True) == pytest.approx(min(EXIT_BACKOFF_MAX_S, BACKOFF_MAX_S * scale))
