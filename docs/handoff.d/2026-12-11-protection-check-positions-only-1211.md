- `protection_check` (RUNBOOK 0.3f P3) can pass again: it failed `ObserveOnlyRefused` on every account (CFO read
  2026-12-11), because it read `account_positions` through an observe-only client and ADR 0063 keeps positions out of
  OBSERVE_METHODS. It now reads through `PositionsOnlyBroker` (goldbot/ops/protection_check.py): one allowed method,
  `account_positions`; every other bridge method, orders, stop changes and closes included, is refused by the client
  before the network. OBSERVE_METHODS and the bridge are unchanged (brain-only change; no MT5 box deploy).
