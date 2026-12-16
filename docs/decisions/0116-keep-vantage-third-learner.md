# 0116: Keep vantage-demo as the third learning account (supersedes ADR 0115 decisions 1 and 3)

**Superseded in part by [ADR 0125](0125-focus-box-learn-no-spend.md) (focus of record, owner 2026-12-15):** no paid host is kept or replaced for learning volume; paid hosts are reviewed at W4.

Status: accepted (PD + quant ruling, 2026-11-30; owner direction 2026-11-30)

## Context
ADR 0115 (draft PR #573, not on main) retired `vantage-demo`: account off, host shut down, and learning restricted to
live learning brokers. On 2026-11-30 the owner set the direction that **all three demo accounts are learners**, each
with its own reinforcement-learning variant (rl-v1, being pre-registered). The data-engineer diagnosis of the
evidence ADR 0115 relied on:
- **0 fills were policy, not the account:** the gold-only ruling of 2026-11-13, `replay_only` controls from
  2026-11-20, and ADR 0095 (learning probes on icm-probe only).
- **0 featured rows were two bugs, both fixed:** 0d8bfe8a and #564 (KeyError 'arm_id').
- **The pass-budget overruns (273 in 7 days at the red-team, 313 in 7.5 days by 11-30) came from the 10 non-gold
  books**, which have had no live arm since the 2026-11-14 gold-only ruling and cost ~90 % of vantage's bars-phase
  time.

The real harm ADR 0115 named stands: a failed read of one broker held every broker's activations (vantage on
2026-11-29 held icm).

## Decision
1. **vantage-demo stays enabled, gold only.** `config/accounts.yaml` `vantage-demo` `instruments: []` (dated
   comment). A position left open in a removed book keeps a wind-down book: entries refused, no arm, exits run
   (`goldbot/ops/services/engine.py` `wind_down_books`, M3 of the #310 safety review; the bridge guard keeps managing
   every registry block of the account, `account_managed_bases`). Tests:
   `tests/test_owner_instrument_list.py::test_a_position_left_open_in_a_book_vantage_demo_no_longer_lists_keeps_its_exits`.
2. **Kept from ADR 0115: decision 2, learning brokers** (`goldbot/ops/jobs.py` `learning_brokers`, read by the weekly
   `self_retrain` and the nightly `exploration_learn`): the brokers of the enabled accounts with exploration on, minus
   `research.self_retrain.retired_brokers`, which now ships **`[]`** (icm and vantage both learn). A broker outside
   that set is never read, has no run row and no judged pair, and its active models are demoted; unlisted it WARNs
   (quant C1), and a failed demotion never holds a learning broker (quant L2). The list stays as the lever for a
   future retirement.
3. **F4, conservative Holm completion** (quant ruling 2026-11-30; replaces quant (a)'s "a failed read holds every
   broker"): when a run broker's read fails, every pre-named arm registered on that broker (configured on its
   accounts or with its rows in `exploration_obs`; every pre-named arm if that read fails) enters the run's Holm
   family at p = 1, so m may exceed MAX_JUDGED; its unread pairs book no K and its active models are demoted; other
   brokers' pairs may activate (`research/self_retrain.py` `decide(unread=...)`, `jobs.unread_prenamed`). Amendment
   text in `docs/research/prereg-2026-11-24-self-retrain.md` section 3, written before any vantage pair is judged
   (0 K).
4. **Dropped from ADR 0115:** decision 1 (`enabled: false`) and decision 3 (the host shutdown and VM deletion steps).
   ADR 0115 is not on main; when PR #573 is closed or rebased, it carries a "Superseded in part by ADR 0116" line.

**Backstop:** if vantage has fewer than 30 rewarded rows by 2026-12-31, or rl-v1 is not quant-signed by 2026-12-18,
the retirement in ADR 0115 is reopened.

## Consequences
- vantage keeps its £4.52 a month host and its gold learning; the brain loses the ~90 % of vantage's bars-phase time
  that went to dead books.
- One broker's failed read now costs the others statistical power (a larger m), never a whole week's activations.
  A larger m is conservative: it can only raise the other pairs' adjusted p values.
- The non-gold arms stay registered on vantage-demo (retired 2026-11-14) but have no book, so they never run.
  Rollback of decision 1: restore the 10 instruments, restart.
