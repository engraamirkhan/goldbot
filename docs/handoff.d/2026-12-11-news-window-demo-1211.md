- Demo entries respect the tier-1 news window again (implementer, 2026-12-11; research-director ruling
  NEWS-WINDOW-DEMO-ENTRIES option (c), quant signed with conditions C1.1-C4.3; ADR 0123 amends ADR 0072 item 4 and
  ADR 0097; K +0, a rail tightening). `news_blackout_entries: true` on icm-demo, icm-probe and vantage-demo, and
  `RiskGate.account_reasons` now refuses `news_blackout` in a tier-1 window (any tier-1 `calendar_events` row at
  `risk.blackout` -15/+30 min, ADP and the FOMC press conference included) when `blackout_entries` is true, even on
  the unlimited account; flipping the flag alone would not have reached icm-probe. The news-shock branch keeps its
  ADR 0097 behaviour. Exits never call the gate. The cohort disclosure is
  `docs/research/prereg-amendment-2026-12-11-cohort-news-window-disclosure.md`; findings row NEWS-WINDOW-DEMO-ENTRIES
  carries the five-part pass check and stays open until the first tier-1 event after the deploy.
  **Rollback:** `news_blackout_entries: false` on the three demo hosts and the gate's tier-1 term back under `not free`,
  then restart the engines.
  Tests: `tests/test_gate_demo_blackout.py` (incl. the 2026-12-09 18:50 UTC FOMC replay on icm-probe's shipped limits),
  `tests/test_gate_demo_unlimited.py`, `tests/test_accounts_demo_limits.py`, `tests/test_arm_lifecycle.py`
  (`test_a_news_blackout_refused_cohort_candidate_stays_in_lifecycle_obs_and_is_labelled`).
