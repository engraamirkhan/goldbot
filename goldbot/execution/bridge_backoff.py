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
  one pass took 189-211 s with its exits 167-190 s behind the per-book timeouts). Any `requests.Timeout` (read or
  connect: it cost a full timeout) holds the client for TIMEOUT_HOLD_S (`timed_out`): every call inside the hold
  raises BridgeBackingOff unsent, so a pass waits out about one timeout, not one per call. After the hold the next call,
  whatever it is, goes out as the probe; another timeout holds again, any answer clears the hold. A hold is never
  stretched by a streak: an exit is attempted within TIMEOUT_HOLD_S (plus a probe already in flight) of the bridge
  answering again.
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

    def wait_left(self) -> float:
        """Seconds until the next attempt may go out (0.0: now)."""
        with self._lock:
            if not self.failures:
                return 0.0
            return max(0.0, self._failed_at + self._window - self._clock())

    def held_left(self) -> float:
        """Seconds the client still holds off after a timeout (0.0: a call may go out)."""
        with self._lock:
            return max(0.0, self._held_until - self._clock()) if self.timeouts else 0.0

    def timed_out(self) -> bool:
        """A call timed out: every call is held for TIMEOUT_HOLD_S from now. True for the outage's first timeout."""
        with self._lock:
            self.timeouts += 1
            self._held_until = self._clock() + TIMEOUT_HOLD_S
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
            self._failed_at = now
            return self.failures == 1

    def answered(self) -> tuple[int, int]:
        """The bridge answered: reset. Returns how many refusals in a row and timeouts there had been."""
        with self._lock:
            out = (self.failures, self.timeouts)
            self.failures = self.timeouts = 0
            return out
