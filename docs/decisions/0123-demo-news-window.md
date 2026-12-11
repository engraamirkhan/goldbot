# 0123: Demo entries respect the tier-1 news window (amends ADR 0072 item 4 and ADR 0097)

Status: accepted (research director, NEWS-WINDOW-DEMO-ENTRIES ruling 2026-12-11; quant-reviewer signed with conditions
C1.1-C4.3 the same day; trading-safety review on the implementing PR). Amends ADR 0072 item 4 and ADR 0097. K +0: a rail tightening, no new trial.

## Context
The window is defined as the gate applies it (quant C1.4): every `calendar_events` tier-1 event at settings
`risk.blackout` -15/+30 min. That set is wider than the settings comment's CPI, NFP, FOMC and PCE: it currently holds
CPI, Core PCE, NFP, ADP, the FOMC statement and rate, and the FOMC press conference.

ADR 0072 item 4 lifted this tier-1 window on the three demo learning hosts (`news_blackout_entries: false`) because "the arms' own rules already skip candidates in
the blackout window". That premise is false for every arm that sent orders: only `box_course` and `sweep_absorb` drop
`in_blackout` candidates, and neither sent a fill in the window. ADR 0097 then lifted every cap on the unlimited
account, the window included: `RiskGate.account_reasons` skipped the blackout whenever the account was `free`.

The research director re-derived the window from the archived tier-1 calendar for 2026-11-24..12-11 (it matches the
stamped `in_blackout` / `blackout_kind = tier1` flag on all 613 demo exploration fills): 33 fills in the window, 30 of
them on the unlimited account. In the window: n 33, -£47.46, mean -0.361 R, worst stop -5.42 R (entered 10 minutes
before FOMC on 2026-12-09). Out of it: n 580, -£238.54, mean -0.100 R, worst stop -2.08 R. The in-minus-out mean R is
-0.266 with a day-cluster bootstrap CI90 of -0.88..+0.23: not significant. The case is not profit. It rests on:

- tail risk: the one gapped stop is the worst of 344 stops (ADR 0106 puts survival first);
- transferability: live accounts refuse these entries (`blackout_entries: true`), so a demo fill in the window is
  evidence for a rule that cannot trade live;
- label integrity: candidate labels in the window match those outside it (-0.314 R vs -0.319 R), the realised fills
  do not (-0.361 R vs -0.100 R). Refused candidates are still recorded and labelled in `exploration_obs`, so blocking
  the window costs no labels.

## Decision
1. `config/accounts.yaml`: `news_blackout_entries: true` on icm-demo, icm-probe and vantage-demo. Live rows are
   unchanged (already true).
2. `RiskGate.account_reasons`: a tier-1 calendar window (`in_blackout` with `blackout_kind` tier1: any tier-1
   `calendar_events` row at `risk.blackout` -15/+30 min) refuses an entry `news_blackout` when
   `RiskLimits.blackout_entries` is true, **even on an ADR 0097 unlimited account**. Flipping the flag alone would not
   have reached the unlimited account. The news-shock branch (and a window of unknown kind) keeps its ADR 0097
   behaviour: it refuses unless the account is unlimited. Changing it is out of scope (no shock-window fills in the
   sample; trading-safety to rule on it with the same evidence test).
3. The gate stays entries-only. Exits never call it, so a position open into the window closes by its own stop,
   target or hold.
4. Every arm read is segmented by window from today, as a reported column beside the registered read; it never
   replaces it. Fills sent before the change stay in each pre-registered read as registered. Z9D stays
   `replay_only` (the 12-11 ruling is not reversed on a post-hoc exclusion).

## Consequences
- No new demo fill inside a tier-1 window on any account; forward arm reads are out-of-window by construction.
- Controls (quant C4.1): the LC* controls are `replay_only` and send nothing, so the gate never touches them. The twin
  match holds because the twin report reads the r2 labels of arm candidates, taken and refused alike, against the
  control labels; a candidate refused `news_blackout` is still recorded (taken 0) and r2-labelled, and stays in
  `arm_lifecycle.lifecycle_obs` (tests/test_arm_lifecycle.py
  `test_a_news_blackout_refused_cohort_candidate_stays_in_lifecycle_obs_and_is_labelled`).
- The quant sign-off conditions and the cohort disclosure are in
  `docs/research/prereg-amendment-2026-12-11-cohort-news-window-disclosure.md` (0 K, no reading rule changed).
- Expected money is about £0 for the four cohort arms still sending; the change is tail control and live-transferable
  evidence, not a profit claim.
- Holding through a release is not gated by an entry window (2 such fills, -£4.50 in the sample); that is an exits
  question for the exits-researcher and must never block an exit.
- Pass check (findings row NEWS-WINDOW-DEMO-ENTRIES): from the deploy onward, across at least one tier-1 event, (1) 0
  filled exploration, control or cost-probe entries on a demo account with `in_blackout` and `blackout_kind = tier1`;
  (2) at least one window candidate in `exploration_obs` with `blocked_reason = news_blackout`; (3) at least 90 % of
  the refused window candidates carry `label_sim_r`; (4) 0 gate refusals on a close and 0 closes with a refusal or
  retry `exit_reason` inside the window; (5) after the first tier-1 event, window label coverage of at least 90 % per
  cohort arm and per LC* twin, with a gap of at most 10 points between them (quant C4.3). Until a tier-1 event has passed after the deploy the row reads pending; the
  2026-12-09 18:50 UTC replay test in CI is the pre-event proxy.
- Rollback: the same two edits reversed (`news_blackout_entries: false` on the three demo hosts; the gate's tier-1 term
  back under `not free`), then restart the engines.
