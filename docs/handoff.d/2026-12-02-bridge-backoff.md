- The engine's bridge client backs off a refusing bridge (2026-12-02, branch fix/bridge-backoff; SRE: a 4 s bridge
  restart drew 386 refused connections through the icm-probe tunnel, up to 128 a second, 11,217 such journal lines
  since 11-25). `RemoteBroker` (goldbot/execution/bridge.py) keeps a `BridgeBackoff`
  (goldbot/execution/bridge_backoff.py, a bridge file: deploy in the 21:00 UTC window, the bridge itself is
  unchanged): every consecutive refused connection doubles the window from 50 ms to a 1 s cap, the window used drawn
  from its last quarter (jitter); a call inside it raises BridgeUnavailable with nothing sent (fail fast, never a sleep
  on the tick thread; the caller's handling is as before). The exit path (close, modify) caps its window at 0.5 s: at
  least 13 attempts inside the 6.5 s exit SLO and at most 0.5 s late once the bridge is back. A read timeout arms
  nothing; any answer resets it. A read's one retry after a first refusal waits out the first step (at most 50 ms).
  One WARNING when backing off starts and one INFO when the bridge answers again replace the per-call noise. The
  backoff is per client: the engine's separate clients (sender, bars, sessions, history, books, levels) each keep
  their own. Order semantics, RiskGate, sizing and exit decisions are unchanged.
- The start log of a spec-retired arm that is a configured learning cohort member (ADR 0095) now says "the learning
  cohort decides next" instead of "no new entries" (goldbot/engine/exploration.py; log only).
