# Research-director ruling 2026-12-15: focus on box-learn-v1, retire every running arm, close five learning specs

Status: **signed by the research-director 2026-12-15; in force on the W1 deploy** (CTO removal plan wave W0, docs only,
no deploy). Kill-only: nothing here adds a route to continue, graduate or promote an arm. No owner-only decision is
taken (sizing, risk limits, spend and going live are unchanged; no added spend). Amended 2026-12-16 by the
research-director on the quant-reviewer's findings F1, F2 and F5 (G3 forfeit stated, cohort read kept, GD-1 reads
lost listed) and the audit SHA and unasked gaps (section 7); no ruling is loosened.

Code SHA for audit re-derivation of sr-v2 run rows and GD-1 labels: main 3161fd5e (before W2 deletes the readers).

Decision source: owner directive 2026-12-15, "yes lets focus on it, and remove anything else from the system to make
it light weight and focused", where "it" is box-learn-v1 (card `docs/research/prereg-2026-12-15-box-learn-v1.md`,
branch research/box-learn-v1, H-114, under quant review). Plan of record: CTO focus removal plan 2026-12-15 (read-only,
main 3161fd5e), waves W0-W5.

quant co-sign: quant-reviewer 2026-12-15 — directive retirement only (no kill verdict, no edge claim); K unchanged (0 added, rows kept, #3440 kept); GD-1 stopped partial sample (n 30/32, fill vs replay-sim) is not evidence and is not pooled; box-learn dependencies preserved.

## 1. Money first (rule 1)

| Read | Number | Source |
|---|---|---|
| Cumulative net, all demo accounts | **-£1,185.03**, broker-matched through 14 Dec 23:47 UTC, unexplained £0.00 | scorecard 2026-12-15 (issue #34 card), row "Cumulative net" |
| Week to date (Mon 14 Dec to Tue 11:40 UTC) | -£38.26 on 17 fills; GD-1 -£43.13 of it (113 %); every other arm +£4.87 | scorecard 2026-12-15, row "Week to date" |
| Arms beating their matched random twin | **0** after BH (q 0.05) of 11 measurable rows | scorecard 2026-12-15, row "Arms beating their random twin" |
| GD-1 since 24 Nov (the only sending arms) | -£145.96 on 30 fills, 15 signal days per arm; day-level t -0.64 | scorecard 2026-12-15, row "GD-1 since its start" |
| **GD-1 vs its twin, re-derived here** | arm **-0.131 R** a fill (n 30: GD1D -0.129, GD1P -0.133); replay twin **-0.181 R** (n 32: GD1CD -0.207, GD1CP -0.154); excess +0.05 R on 15 signal days, not separable from 0; fill vs replay-sim, not like-for-like; descriptive only, no inference | re-derived by the research-director from `exploration_obs` on the brain (aux.db, read-only, 2026-12-15 ~16:30 UTC): `label_fill_r` for the arms, `label_sim_r` for the replay controls |
| GD-1 cost per trade | round trip about $0.46/oz (icm-demo/icm-probe, all three sessions) = about 0.01 R on a $48 stop | `nightly_costs` last result 2026-12-14 23:10 slot (brain scheduler_jobs) |

Reading: the loss is not a cost leak (cost is about 0.01 R a fill on GD-1; commission was 2.7 % of the week's loss). It
is gross: no running arm shows an edge over its control. The relayed "arm mean -0.09 R" for GD-1 was **not reproduced**:
the raw fills give -0.13 R a fill. Both numbers say the same thing: negative, with no excess over the twin that clears
noise. The figures in this section are the losers; there is no winner to report next to them.

Rule 1(c), the owner's method (box break+close + MFI on 15m/1h/4h), is the box-learn-v1 card itself. No running arm
encodes it (the CTO plan section 1: "no box arm among them").

## 2. Ruling 1: retire the 10 running arms

Each row below is every `status: run` row in `config/exploration_arms.yaml` without a `retired_day` on main 3161fd5e
(checked by grep; there are exactly 10). For each: `retired_day: "2026-12-15"`, `retired_rule: "focus ruling 2026-12-15
(docs/research/ruling-2026-12-15-focus.md): box-learn-v1 only"`. Rows, ids, config_hash and K rows stay (K-neutral: no
trial is added or removed). Labels and `exploration_obs` / `exploration_trades` rows are kept. Registrations in
`config/accounts.yaml` stay until W4 so any open position keeps every exit (0 open positions on all three engines at
the CTO read, 16:16 UTC).

| Arm | Row | Role, account | Evidence for retirement |
|---|---|---|---|
| GD1D | `config/exploration_arms.yaml:436`; `config/accounts.yaml:242` | learning, icm-demo | 15 fills, -0.129 R a fill, -£71.94 (scorecard 2026-12-15); context only, not evidence. Retired by the owner focus directive **before** its pre-registered sample (`until` 2027-01-04; 40-signal-day check about 2027-01-15): this is not a kill-rule verdict, GD-1 is recorded as neither passed nor failed. No kill check had fallen due (15 of 40 fills per arm, amendment section 5; the kill rule is in bp). These 30 fills and 32 replay labels are a stopped partial sample. They are never cited as GD-1 evidence either way and never pooled into a later read; any reopening uses a new card, a fresh sample and its own K. Reads lost by stopping it: the 40-fill cost check; the 120- and 250-fill loss and continue checks; the 300-fill learning read; the replay-vs-replay arm/control read; the 2027-02-16 read named in the G3 card (`prereg-2026-11-26-g3-read.md` G3-A "Known now"); and G3-F exit route 2 (a GD-1 promotion card) |
| GD1P | `config/exploration_arms.yaml:438`; `config/accounts.yaml:561` | learning, icm-probe | 15 fills, -0.133 R a fill, -£74.02; same signal as GD1D on a second account (GD1-ONE-SIGNAL-TWO-ACCOUNTS); same note as GD1D |
| GD1CD | `config/exploration_arms.yaml:437`; `config/accounts.yaml:243` | replay-only control of GD1D | controls a retired arm (`params.control "learning:GD1D"` stops with it) |
| GD1CP | `config/exploration_arms.yaml:439`; `config/accounts.yaml:562` | replay-only control of GD1P | controls a retired arm |
| S0 | `config/exploration_arms.yaml:38`; `config/accounts.yaml:414` | replay-only 1m random control, icm-probe | every 1m/5m $3 strategy arm it controls is retired or replay_only (ruling 2026-11-13 item 2; S1B/Z1P/Z5P/Z10D replay_only 12-14); last broker fill 2026-11-13 08:50 UTC (491 fills, all closed). It controls nothing that sends |
| S0R | `config/exploration_arms.yaml:39`; `config/accounts.yaml:415` | replay-only 1m random control, icm-probe | as S0; last broker fill 2026-11-19 10:35 UTC (221 fills, all closed) |
| Z3V | `config/exploration_arms.yaml:183`; comment `config/accounts.yaml:752` | strategy, Vantage, stage V2 | registered on no account until vantage-swing is live (H-81 3.2), which the focus removes; 0 rows in `exploration_obs`. Its icm sibling Z3D (sibling context, not Z3V's own read) reads -0.23 R vs twin (CI -0.35..-0.10, n 359; scorecard 2026-12-15) |
| Z5V | `config/exploration_arms.yaml:184`; comment `config/accounts.yaml:752` | strategy, Vantage, stage V2 | as Z3V; 0 rows in `exploration_obs`; sibling Z5P +0.02 R (CI -0.33..+0.40), replay_only since 12-14 |
| WKS0 | `config/exploration_arms.yaml:204`; `config/accounts.yaml:908` | weekend random control | XAUUSD247 lane `enabled: false` since 2026-10-31 (`config/accounts.yaml:873-877`, ADR 0063); 0 rows in `exploration_obs` |
| WKI0 | `config/exploration_arms.yaml:205`; `config/accounts.yaml:909` | weekend random control | as WKS0 |
| Demo learning cohort (ADR 0095; not an arm row, listed so its read is not lost) | `docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md` | cohort fills on icm-probe; fills ended 2026-12-14 (its arms replay_only) | The research director runs the cohort's pre-registered read ("Kill and continue test": cost per fill, slippage per leg, stop overshoot, mean(label_fill_r - label_sim_r), cells session x order type x timeframe with >= 30 fills) on the frozen fills by **2027-01-08**. Decision: end (renew needs a new card, which the focus excludes; fold needs a self-retrain passer, and sr-v2 is closed). Posted on #34. K 0. The measured fill-vs-label gap feeds box-learn-v1 Stage 0 |

After W1 no arm sends a demo entry. That silence is deliberate: W1 adds the `entry_status` state "no armed strategy
(focus 12-15, until box-learn serve date)" so health reads it as closed for a reason, not a WARN or page.

## 3. Ruling 2: close five learning specs (CLOSED_SPECS)

Each is recorded in `goldbot/ops/learning_contract.py` `CLOSED_SPECS` with `closed=date(2026, 12, 15)` and the decision
named below; its jobs leave `goldbot.ops.jobs.JOBS` in W1 (a closed spec still scheduled is FAIL in `review`). Code,
aux tables and labels stay for audit until W2/W3 remove the code.

| Spec | Jobs (W1 removes) | Decision source | Evidence |
|---|---|---|---|
| sr-v2 | `self_retrain`, `model_watch` | this ruling + `docs/research/prereg-2026-11-24-self-retrain.md`, `docs/research/prereg-2026-11-30-sr-v2-1.md` | every sr-v2 model shadow or demoted (CTO plan section 1); no served model, no twin pass. Forfeits G3 route B (prior ~3 %); G3 reads MAINTENANCE by G3-D |
| sr-v4 | `sr_v4_cost_inputs` x2, `sr_v4_harm` | this ruling + `docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md`, `docs/research/prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md` | `sr_v4_harm` watches RBR15 on icm-probe, an arm already off; last result 2026-12-15 00:20 slot `fired: false`, `out_of_envelope: true` |
| exploration-learner | `nightly_costs` learner output only | this ruling | with every arm retired the learner gets 0 labels and would FAIL after 3 zero-label days. **The `nightly_costs` job stays** (costs of record: round trip, swap, commission); only its `LEARNING_JOBS` entry (`learning_contract.py:235`) goes |
| recalibration-p9 | `recalibrate` | this ruling | last result 2026-12-12: every g0 champion `skipped`, "fewer than 50 recorded outcomes in 182 days" (n 13-39); the g0 agents are not traded |
| monthly-walkforward | `monthly_walkforward` | this ruling + ADR 0106 decision 7 / `docs/decisions/0109-run-manifest-serving-rule.md:43` (superseded for the focus period) | last result 2026-12-01: `trained: 0`, "no trainer configured in model_quality.monthly_trainers" |

The CTO plan lists no other spec for CLOSED_SPECS. rl-v1 and geo-v1 are already closed (`learning_contract.py:256-262`).
box-learn-v1 must not reuse geo-v1's job names (`geo_*` are hard-wired to the closed geo-v1 and would FAIL
`closed_but_scheduled`); its own spec id and jobs come with its card.

## 4. Ruling 3: one research line

**box-learn-v1 is the single live research line** (research-plan rule 4: 1 of at most 5). Owner: research-director;
budget, kill rule and dates are those of its card, which must pass quant review before any trial runs. Everything else
stops from today: no new trial, generator run or feed consumer starts.

Stopped (jobs removed in W1, code in W2/W3 per the CTO plan): tournament, research_director, weekly_review,
discovery_nightly and the autodisc/discovery/generator lines, sprint3000/catalogue/eval2, twin_report, attribution,
recalibrate, model_watch, self_retrain, sr_v4_*, monthly_walkforward, sr-v3, rl/dp/seq1 research parts, kog_weekly,
the red-box week, the weekend lane, exploration pyramid, and the TradingView ideas feed (`goldbot-tv-ideas`, no
consumer). swap_reconcile and the multi-instrument books go in W4.

Kept (not research; money rails, costs, reconciliation, governance): RiskGate and the engines, news and the calendar
(they feed the RiskGate shock and tier-1 blackout), nightly_costs, cost_refresh_check, tick_record, feed_reconcile,
broker_m1_copy, broker_ledger, limits_job, backup, restore_drill, arm_lifecycle, daily/monthly review, drift_watch
(repointed to box-learn later), har_days until W3. dukascopy-pull stays until the box-learn card names its refit source.
Protected for box-learn until its card lists its at most 40 features: features/*, feature_store, feature_snapshots,
history_replay, the r2 labeller, learning_contract, and the leak and discipline tests.

Any closed line reopens only with new mechanism evidence, a new card and its count in K (rule 3).

## 5. Ruling 4: register dispositions

| Row | Disposition | Evidence |
|---|---|---|
| EVIDENCE-ONLY-ORDERS (critical) | KEEP; W1 makes it structural | S1B, Z1P, Z10D, Z5P last filled 12-14 20:01 UTC, before #641; closes itself at 2 clean days; any fill after the 12-15 deploy is a live fault |
| GD1-CONTROL-NOT-RECORDING (high) | **FALSE ALARM**, close on its raiser's re-verify | re-derived here from `exploration_obs`: GD1CD 17 rows, newest decision 2026-12-15 10:00 UTC; GD1CP 17 rows, newest 2026-12-15 12:00 UTC (the CTO plan gave 10:00 for both); 16 of each labelled (`label_sim_r`). GD-1 retires in W1 |
| HOTLOAD-LEARNING-EVIDENCE (high) | Moot in W3 (hot-load removed; arm_registry holds 0 rows); guard test that no hot-load path exists; re-date to the W3 date | CTO plan section 6 |
| TWIN-CI-JOINT-BOOTSTRAP | Close as moot with W1/W2 (twin_report removed); becomes a requirement of the box-learn prereg if it uses a twin control | CTO plan section 6 |
| EVIDENCE-REF-BY-HASH | KEEP, W3 loader (applies to box-learn's evidence ref) | CTO plan section 6 |
| REGISTRY-MISSING-HEALTH | KEEP, W1 health (box-learn demoted at load must WARN) | CTO plan section 6 |
| CONFIG-FAULT-STOPS-ENGINE | KEEP, W3 (same loader change as no-rule retired rows) | CTO plan section 6 |
| P9-PROMO-GRACE | **Close**: the owner declined the upgrade (no added spend, directive 2026-12-15); replaced by P9-RECLAIM-EXPECTED | owner decision 2026-12-15 |
| P9-GRACE-FALLBACK | Fold into P9-RECLAIM-EXPECTED | CTO plan section 6 |
| P9-RECLAIM-EXPECTED (new, sre) | Open, W1, sre brief with PRC: a reclaimed box shows a `reclaimed` health state (no FAIL/page), per-account entry halt, exits kept on surviving bridges, broker-side SL/TP proven on any open position, rebuild from wine backups only after proof | CTO plan section 6 |

Rows are closed by a reviewed edit of their check (W5), never deleted.

## 6. Open item before W4

One stale book row: `exploration_trades` icm-probe I0-XBRUSD, `closed=0` since 2026-11-04, no broker position (day
41). It must be reconciled before W4 drops the non-gold registrations.

## 7. Unasked gaps (recorded so the box-learn card closes them)

- Training rows are never forward evidence: the F12 shadow look and the F14 forward pass (ADR 0125) use only
  candidates decided after the champion's fit cutoff.
- Swap is charged per rollover on the 1h and 4h next-box labels (a label held across 22:00 UTC pays each night it
  crosses), not only on the fills.

---
K: unchanged by this ruling (0 trials added; retired rows keep their K rows).
