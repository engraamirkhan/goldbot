"""The bridge client's backoff from a refusing bridge (`RemoteBroker`, goldbot/execution/bridge.py).

SRE evidence 2026-12-02: during a 4 s bridge restart the icm-probe tunnel logged 386 refused connections, up to 128 a
second (11,217 such journal lines since 11-25): every engine pass called straight through to a bridge that was not
there, each read twice. Design rules:

- "Capped exponential backoff with jitter, 50 ms rising to 1 s": every consecutive refused connection
  (`requests.ConnectionError`: refused, reset before an answer, connect timeout) doubles the window, BACKOFF_FIRST_S
  .. BACKOFF_MAX_S, and the window actually used is drawn from its last JITTER share (so clients that failed together
  do not come back in step). A read timeout is not a refusal: the bridge is there and slow, and the queue's own rules
  (BACKLOG 135) handle it.
- A call inside the window is not sent: it raises BridgeUnavailable at once (fail fast, never a sleep on the tick
  thread), exactly what a refused connection raised before, so every caller's handling is unchanged. The one
  exception is a read's single retry right after a first refusal, which waits out that first step (at most 50 ms).
- "Exits are never gated and never delayed beyond the 6.5 s exit SLO": the exit path (EXIT_METHODS: a close, and a
  stop change that protects an open position) uses a window capped at EXIT_BACKOFF_MAX_S, so an exit still makes at
  least 13 attempts inside the SLO and lands at most EXIT_BACKOFF_MAX_S after the bridge is back. Entries and reads
  back off fully.
- Any answer from the bridge (an HTTP status of any kind) resets the backoff: the next refusal starts at 50 ms again.

This decides when a call goes out, never what it is: order semantics (never retried), RiskGate, sizing and every exit
decision are untouched.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Callable

BACKOFF_FIRST_S = 0.05        # the window after a first refused connection
BACKOFF_MAX_S = 1.0           # the cap for reads and entries: about one attempt a second against a bridge that is down
EXIT_BACKOFF_MAX_S = 0.5      # the exit path's cap: 13 attempts inside the 6.5 s exit SLO (books.PASS_BUDGET_S 5 +
#                               order_send.ENTRY_PASS_S 1.5), at most ~2.7 a second while the bridge stays down
JITTER = 0.25                 # the window used is drawn uniformly from [(1 - JITTER) x, x] of the nominal one
EXIT_METHODS = frozenset({"close", "modify"})
_MAX_DOUBLINGS = 16           # 2 ** 16 x 50 ms is far past the cap; keeps the power bounded


class BridgeBackoff:
    """One client's backoff state (a RemoteBroker's; thread-safe, the client's calls may come from a worker)."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 rand: Callable[[], float] = random.random) -> None:
        self._clock, self.sleep, self._rand = clock, sleep, rand
        self._lock = threading.Lock()
        self.failures = 0                      # consecutive refused connections
        self._failed_at = 0.0
        self._window = 0.0

    def wait_left(self, *, exit_path: bool) -> float:
        """Seconds until the next attempt may go out (0.0: now). The exit path's window is capped."""
        with self._lock:
            if not self.failures:
                return 0.0
            window = min(self._window, EXIT_BACKOFF_MAX_S) if exit_path else self._window
            return max(0.0, self._failed_at + window - self._clock())

    def refused(self) -> None:
        """A connection was refused: the window doubles (capped), jittered."""
        with self._lock:
            self.failures += 1
            nominal = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** min(self.failures - 1, _MAX_DOUBLINGS))
            self._window = nominal * (1.0 - JITTER + JITTER * self._rand())
            self._failed_at = self._clock()

    def answered(self) -> int:
        """The bridge answered: reset. Returns how many refusals in a row there had been."""
        with self._lock:
            n, self.failures = self.failures, 0
            return n
