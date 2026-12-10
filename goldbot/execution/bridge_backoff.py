"""The bridge client's backoff from a refusing bridge (`RemoteBroker`, goldbot/execution/bridge.py).

SRE evidence 2026-12-02: during a 4 s bridge restart the icm-probe tunnel logged 386 refused connections, up to 128 a
second (11,217 such journal lines since 11-25): every engine pass called straight through to a bridge that was not
there, each read twice. Design rules:

- "Capped exponential backoff with jitter, 50 ms rising to a 0.5 s cap": every consecutive refused connection
  (`requests.ConnectionError`: refused, or reset before an answer; a connect timeout holds, below) doubles the window, BACKOFF_FIRST_S
  .. BACKOFF_MAX_S, and the window actually used is that step stretched by up to JITTER (never shorter, so the attempt
  rate stays bounded; clients that failed together do not come back in step).
- "A ReadTimeout counts as bridge unavailability" (SRE diagnosis 2026-12-10: on 12-09 icm-probe's bridge hung three
  times for about 4 min; a timeout armed no backoff, so every call of a pass waited out its own 10 s, a read twice, and
  one pass took 189-211 s with its exits 167-190 s behind the per-book timeouts). Any timeout (read, connect, or while
  the body is read) holds the client for TIMEOUT_HOLD_S (`timed_out`): every call inside the hold raises
  BridgeBackingOff unsent, so a hung bridge costs a pass about one timeout, not one per call. After the hold ONE call
  that is actually sent, whatever it is, is the probe (`claim_probe` right before the post, `release_probe` after it:
  the others stay held while it is in flight); another timeout holds again, any answer clears the hold.
- "The same method stays held with doubling backoff" (trading-safety H1 on e2a127c0: a live bridge whose ticks_many
  alone timed out made the batch, the first call of every pass, the probe every time, and no close went out in 455 s).
  A read that times out is also held on its own (`METHOD_HOLD_S`, 2 x TIMEOUT_HOLD_S doubling to METHOD_HOLD_MAX_S)
  until that method answers, so after TIMEOUT_HOLD_S another method probes and the exits run (the batch falls back to
  one last_tick per symbol). Never for the reads an exit needs (bridge.EXIT_READS) or an order call: those probe again
  every TIMEOUT_HOLD_S however often they time out, so no exit is pushed back by an escalating hold.
- One cap for every call, exits included (trading-safety L1, option a): the engine's own close retry decides an
  exit's cadence (a fresh tick and a positions read before the close, CLOSE_RETRY_MIN_S between tries), so an exit
  lands at most about BACKOFF_MAX_S x (1 + JITTER) plus one engine pass after the bridge is back, well inside the
  6.5 s exit SLO (books.PASS_BUDGET_S 5 + order_send.ENTRY_PASS_S 1.5).
- A call inside the window is not sent: it raises BridgeBackingOff (a BridgeUnavailable) at once, never a sleep on
  the tick thread, so every caller that catches BridgeUnavailable is unchanged; the entry path records it as not sent
  (order_send). The one exception is a read's single retry right after the first refusal of a streak, which waits out
  that first step (at most 60 ms).
- Any answer from the bridge (an HTTP status of any kind) resets the backoff and the hold, and so does time: a refusal more than
  STALE_AFTER_S after the last one starts a new streak at 50 ms (code review L2: an idle client never meets the next
  outage at the cap, and the "backing off" warning is logged for it).

This decides when a call goes out, never what it is: order semantics (never retried), RiskGate, sizing and every exit
decision are untouched.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Callable

BACKOFF_FIRST_S = 0.05        # the window after a first refused connection
BACKOFF_MAX_S = 0.5           # the cap for every call: about two attempts a second against a bridge that stays down
JITTER = 0.2                  # the window used is drawn uniformly from [x, (1 + JITTER) x] of the nominal step x
STALE_AFTER_S = 2 * BACKOFF_MAX_S   # a refusal this long after the last one starts a new streak
TIMEOUT_HOLD_S = 2.0          # after a timeout every call fails fast this long, then one call probes the bridge
METHOD_HOLD_S = 2 * TIMEOUT_HOLD_S   # a timed-out read's own first hold: past the common one, so another call probes
METHOD_HOLD_MAX_S = 30.0      # its cap: a read that alone keeps timing out costs one timeout about every 40 s
_MAX_DOUBLINGS = 16           # 2 ** 16 x 50 ms is far past the cap; keeps the power bounded


class BridgeBackoff:
    """One client's backoff state (a RemoteBroker's; thread-safe, the client's calls may come from a worker)."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 rand: Callable[[], float] = random.random) -> None:
        self._clock, self.sleep, self._rand = clock, sleep, rand
        self._lock = threading.Lock()
        self.failures = 0                      # consecutive refused connections in this streak
        self._failed_at = 0.0
        self._window = 0.0
        self.timeouts = 0                      # timeouts since the bridge last answered (an outage's, for the log)
        self._held_until = 0.0
        self._probe_until = 0.0                # a post-hold probe is in flight until then (one caller probes)
        self._method_held: dict[str, tuple[int, float]] = {}   # a read's own timeouts in a row, held until

    def wait_left(self) -> float:
        """Seconds until the next attempt may go out (0.0: now)."""
        with self._lock:
            if not self.failures:
                return 0.0
            return max(0.0, self._failed_at + self._window - self._clock())

    def held_left(self, method: str) -> float:
        """Seconds `method` is still held after a timeout (0.0: it may go out): its own hold, the common hold, or a
        post-hold probe in flight. Asking claims nothing (trading-safety delta M1 of f09cf145)."""
        with self._lock:
            now = self._clock()
            _, until = self._method_held.get(method, (0, 0.0))
            if now < until:
                return until - now
            if not self.timeouts:
                return 0.0
            return max(0.0, self._held_until - now, self._probe_until - now)

    def claim_probe(self, probe_s: float) -> bool | None:
        """Called right before a call is actually sent. None: no outage, nothing to claim. True: this call is the
        post-hold probe; every other call stays held until `release_probe` (its post returned or raised) or `probe_s`
        has passed. False: another probe is in flight, this call must not go out. Only a sent call may claim: a slot
        claimed by a call the refusal window then stopped would hold every call, closes included, for `probe_s`."""
        with self._lock:
            if not self.timeouts:
                return None
            now = self._clock()
            if now < self._probe_until:
                return False
            self._probe_until = now + probe_s
            return True

    def release_probe(self) -> None:
        """The probe's post returned or raised: the slot is free (its outcome is recorded by answered, timed_out or
        refused)."""
        with self._lock:
            self._probe_until = 0.0

    def timed_out(self, method: str, *, escalate: bool) -> bool:
        """`method` timed out: every call is held for TIMEOUT_HOLD_S from now, and with `escalate` this method alone
        for METHOD_HOLD_S doubling per timeout in a row up to METHOD_HOLD_MAX_S. True for the outage's first timeout."""
        with self._lock:
            now = self._clock()
            self.timeouts += 1
            self._held_until, self._probe_until = now + TIMEOUT_HOLD_S, 0.0
            if escalate:
                streak = self._method_held.get(method, (0, 0.0))[0] + 1
                step = min(METHOD_HOLD_MAX_S, METHOD_HOLD_S * 2 ** min(streak - 1, _MAX_DOUBLINGS))
                self._method_held[method] = (streak, now + step)
            return self.timeouts == 1

    def refused(self) -> bool:
        """A connection was refused: the window doubles (capped), jittered. True when this refusal starts a streak
        (none before it, or the last one more than STALE_AFTER_S ago)."""
        with self._lock:
            now = self._clock()
            if self.failures and now - self._failed_at > STALE_AFTER_S:
                self.failures = 0
            self.failures += 1
            nominal = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** min(self.failures - 1, _MAX_DOUBLINGS))
            self._window = nominal * (1.0 + JITTER * self._rand())
            self._failed_at, self._probe_until = now, 0.0
            return self.failures == 1

    def answered(self, method: str) -> tuple[int, int]:
        """The bridge answered `method`: the backoff, the common hold and that method's own hold end. Returns how many
        refusals in a row and timeouts there had been."""
        with self._lock:
            out = (self.failures, self.timeouts)
            self.failures = self.timeouts = 0
            self._probe_until = 0.0
            self._method_held.pop(method, None)
            return out
