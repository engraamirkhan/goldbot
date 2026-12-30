- Config faults at the engine's load demote their row instead of stopping the engine (finding
  CONFIG-FAULT-STOPS-ENGINE, open until the trading-safety review): with a state dir (the engine)
  `exploration.config_for` keeps such a row configured with its entries refused, in `demoted`, journalled
  `exploration_arm_demoted`, as TWIN-LOAD-DEMOTE does; its open positions keep their stop, target and hold (the hold
  of the row as it is now, if its rule body was edited). Faults: a shared rl-v1 or replay-only control id whose row
  could send, a GEO row on an account without `geo_policy`, a policy row registered with pyramid adds (or growth
  sizing, rl), one that breaks its family's rules or is named by the cohort, and controls whose fixed shares of a pot
  exceed 1. A learning row with growth sizing or adds was refused already and now shows in health.
  `arm_load:<account>` WARNs on each (health loads with `demote_faults=True`). Without a state dir (deploy preflight,
  CI, registration) the same faults still raise, so a deploy that carries one is refused, judged before the evidence
  demotion (the preflight's copy has no registry); so is one with a registered arm whose row is bad, an unreadable
  discovered-arm file, or a row check that fails with anything but a ValueError. A healthy row is not demoted for
  sharing a base or a pot with a faulty one, and a fault never replaces a hash or invalid refusal on the row.
  `arm_load` also WARNs on a registered arm with a bad row. In the engine a spec row whose own check raises something
  other than a ValueError is the one row refused, not the whole file; a row that does not read back as itself (a NaN)
  never replaces its last good copy; a spec file that fails to parse as a ValueError (an impossible date, not UTF-8)
  is an unreadable file, kept from the last good rows. Still refused at start, by the trading-safety ruling of
  2026-12-30 (docs/ops/ruling-2026-12-30-config-faults-at-load.md): a registered arm with a bad row and no last good
  row, an unreadable spec with none remembered, two arms with one order key, an aux.db that cannot be opened.
