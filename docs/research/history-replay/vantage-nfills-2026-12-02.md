# Vantage r2 entry-cell n_fills before the cohort's first send (2026-12-02)

Process item of prereg-amendment-2026-12-01-vantage-learning-cohort.md §1: "Before the cohort sends, the
data-engineer prints label-free n_fills for vantage `london:entry` and `newyork:entry`." Counts only: no P&L, no R,
no outcomes, no prices or charges were read or printed.

## Result (brain, read-only, 2026-12-02 06:23 UTC)

| Cell (broker `vantage`) | n_fills, all ledger entry legs (§1, the `sr_v4_live_slip` definition) | cohort entries since 2026-12-02 (§4 rule 7) |
|---|---|---|
| `london:entry`  | 182 | 0 |
| `newyork:entry` | 178 | 0 |

- Same numbers for session day 2026-12-02 (legs before 2026-12-01 22:00 UTC) and 2026-12-03 (legs before
  2026-12-02 22:00 UTC): no vantage entry leg since 2026-11-20 (580 vantage gold entry legs in all sessions).
- They match the stored `sr_v4_live_slip` rows for vantage, session day 2026-12-02 (london:entry 182,
  newyork:entry 178), so the writer and this recount agree.
- Holdout legs cut: 0. Ledger rows left out (all brokers, the labeller's own counters): non_gold 1139,
  evidence_void 95, pyramid_add 10, unlimited_market_state 1, no_exit_price 0, censored 0, unknown_account 0.

## Query (the gate writer's own path, `goldbot/ops/sr_v4_cost_inputs.py` job)

1. `exploration_data.ledger_legs(aux.db opened mode=ro, broker_of from config/accounts.yaml, as_of=now)`, then
   `sr_v4_live.cut_holdout_legs`.
2. `sr_v4_live.live_slip(legs, brokers=["vantage"], days=[day], min_fills=50, prior_usd=0.15)`, which is
   `exploration_data.replay_costs_v2(..., before=session_start(day))`; n_fills = `fills["london:entry"]`,
   `fills["newyork:entry"]` (the `leg_slippage_table` cell counts, sessions from `calendar.DEFAULT_SESSIONS`).
   `bar_implied_stop_legs` was skipped: it changes stop legs only, never an entry count.
3. Rule 7 column: the same vantage entry legs whose ledger body has `evidence_class == "learning_cohort"` and
   `sent_utc >= 2026-12-02`.

Run over stdin as the goldbot user (`.venv/bin/python -`); script sha256
`fe253b0658ff89db0f89107da9c922e5f3851960c7f218c5354f72a2a4c8ad58`, checked before sending; nothing uploaded and
nothing written on the brain.

## Read for the research director

Both all-legs cells are already over `min_fills` 50 from the pre-2026-11-22 probe and arm fills, so the vantage
entry cells are measured today and the cohort's 40-70 fills only move them a little. The rule 7 stop counts (cohort
entries since `since`) start from 0, as rule 7 intends. One caveat sits outside this count: if quant C7 holds (95 % or
more of vantage entries within $0.005 of the quote), `replay_costs_v2` charges the entry cells from ICM instead and
these counts do not set the charge. Whether that is so is a cost read (fill vs quote), not a label read; it was not
taken here.
