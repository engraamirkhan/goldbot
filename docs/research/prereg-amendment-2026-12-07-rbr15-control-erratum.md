# Amendment (0 K): RBR15's named control, the vantage cohort ended, RBR15RL retired

Signatures (filled in only from the reviewers' own outputs):
- quant-reviewer: SIGNED section 1 on 2026-12-07 with conditions C1-C6 (signature text in section 1)
- research-director, 2026-12-07: SIGNED (section 2, run policy, 0 K). The vantage-demo cohort `until` moves from
  2027-01-15 to 2026-12-06 (tightening, rule 7); the governing reason is rule 8: rl-v1 section 7b is closed by dependency
  (K 0). The net-R table is a loss-stopping observation only, never evidence, never cited in a card. S1A and S1B stop with
  the cohort. Vantage slip, the R201 slip-gate counts and the rl-v1 7b counts stop accruing; vantage cost priors freeze at
  their last measured values. C3 holds: the seven vantage pairs stay count-only for the life of sr-v2. Scope: (a) the
  icm-probe RBR15 line of this section is superseded by the ruling of 2026-12-07 (RBR15-WAIVER-HARM-WATCH: STOP,
  `control_mode: replay_only` on the RBR15 row), so "a global replay_only on RBR15 was rejected" no longer governs;
  (b) icm-probe Z3D keeps sending under the house floor only and switches to replay_only the day its realised fill net R
  falls under -0.25 R over 30+ fills in 14 days, or its day-clustered 90 % realised-fill CI lies wholly below 0 at
  n >= 200, read at each Friday report; its own r2 CI (-0.17..-0.06) is below 0, so it holds no evidence status;
  (c) no twin excess decides a send or a retirement until P1-P5 report.
- trading-safety-reviewer: _pending_ (sections 2 and 3 remove sends only; RiskGate, stops and exits are unchanged)

Implementer lane `fix/rbr15-control-and-losers-1207`, 2026-12-07.

**Amends:** nothing in any card's text. Section 1 brings the code in line with `prereg-2026-11-24-self-retrain.md`
(section "Rows, per broker": "RBRC15 is RBR15's named control once PR #435 names it"). Sections 2 and 3 change run policy
only (a cohort's `until`, and `retired_day`, which is not hashed: `research.arms.arm_hash` covers id, rule, timeframe, params and
max_open).

## 1. Erratum: `named_controls` reads `replay:<id>` (0 K)

**The defect.** `goldbot/ops/jobs.py` `named_controls()` mapped a control row to its arm only when the row's
`params.control` started with `learning:`. PR #435 wrote RBRC15's control as `replay:RBR15`, so sr-v2 never mapped
it. RBR15 then fell back to the matched-stop rule. That rule found no control: RBRC15's median stop is $4.61 against
RBR15's $4.00, outside the card's 10 %. The 2026-12-06 run therefore read RBR15 with n_oos 199 and n_control 0. The card
names RBRC15. The strategy catalogue (`load_catalog`) pairs RBR15 with RBRC15, and so does the nightly twin report.

**The fix.** A control row whose `params.control` is `replay:<id>` is now `<id>`'s named control, as `learning:<id>`
already was. A learning block's own `control` still wins over it. The change is confined to the mapping, with no other
code change.

**What it changes (measured on the brain, counts only).** `scripts/research/g3_read.py --counts` ran at the 12-06
run's cutoff (2026-12-04 21:00 UTC) on main 5ef870bf: once with the current mapping, once with the fix.
- icm RBR15: n_control goes from 0 to 165. n_oos (199), n_kept (103) and n_days (7) are unchanged.
- At the 12-13 run's cutoff (2026-12-11 21:00 UTC), the linear projection is n_control 280 and n_oos 339. The floors
  are met (n_oos >= 200, n_kept >= 100, n_days >= 10, n_control >= 50).
- The other 17 (broker, arm) reads (icm 11, vantage 6) are byte-identical in both runs.
- The map gains three keys: RBR15 -> RBRC15, RBR1H -> RBRC1H and RBR4H -> RBRC4H. No existing key changes. RBR1H and
  RBR4H are excluded by the card (#432 STOPped them; non-prenamed replay_only rows), so they are not read. RBRC1H and
  RBRC4H join the set of named controls. The fallback admits them only for a 1h or 4h arm, and no 1h or 4h arm is read.
  The twin report already read all three pairs from the catalogue; it now names the source `named`.

**Why 0 K and not pre-data.** The pairing was fixed in the card on 2026-11-24, before any RBR15 row existed. This
erratum does not choose a control; it makes the code read the control the card already named. It is still **not
pre-data for the rows already read**: RBR15 rows from 2026-11-25 were printed on 11-30
(`prereg-2026-11-30-sr-v2-1.md`, F1). The twin report has shown RBR15 against RBRC15 every night since 12-05. This lane
also read RBR15's own r2 and fill means for section 2. Nothing here changes a gate, a floor, a fold or a statistic.

**G3.** `scripts/research/g3_read.py` freezes `named_controls_source_sha256` (the sha256 of `goldbot/ops/jobs.py`) in
the 2027-01-10 counts snapshot. The verdict refuses on any code drift from that snapshot's git head. This erratum lands
before 2027-01-10. Every sr-v2 run from 2026-12-13 to 2027-01-10, and the snapshot itself, therefore run the corrected
mapping, unchanged in flight from 12-13 on. The 11-29 and 12-06 runs read RBR15 without a control, and their records
stay as written.

**C1 (quant): the run's judged set at the 12-06 cutoff, with and without the fix (counts only).**
Read-only on the brain: an `aux.db` copy, the job's `job_inputs`, the sr-v2 count spec and the job's count-only set,
on main 5ef870bf.

| | without the fix | with the fix |
|---|---|---|
| sr-v2 `judged_pairs` | [] | [] |
| `holm_m` | 0 | 0 |
| icm RBR15 n_oos / n_kept / n_days / n_control | 199 / 103 / 7 / 0 | 199 / 103 / 7 / 165 |
| icm RBR15 eligible | no (n_oos 199 < 200) | no (n_oos 199 < 200) |
| vantage RBR15 n_control | not read | not read |

- **No pre-named pair met the floors at this cutoff**, with or without the fix, so the judged set and m are unchanged
  for the 12-06 run.
- **vantage RBR15.** The vantage read admitted no RBR15 row by this cutoff: its pairs were S1A, S1B, Z10D, Z3D, Z5P and
  Z9D. So there is no vantage RBR15 n_control either way, and matched-stop never ran for it. From the run where vantage
  RBR15 rows are admitted, it is read count-only (C3), and its named control RBRC15 (registered on vantage-demo) applies.
- **Why matched-stop missed RBRC15 on icm.** Over all admitted rows, RBC15 ($3.98) and RBRC15 ($4.40) are within 10 % of
  RBR15's $4.10. But `control_rows` matches on the control rows from the arm's OOS start (2026-11-25). There RBC15 has
  no rows (it ended 2026-11-22), and RBRC15's median ($4.61) is outside 10 % of RBR15's ($4.00). So the fallback picked
  nothing, and n_control was 0.
- **K and Holm from 12-13.** Once icm RBR15 meets the floors (projected at the 12-13 run: n_oos 339, n_control 280), it
  enters `judged_pairs`, books K + 1 for that run under "K = pairs judged", and the run's Holm m grows by one.
  MAX_JUDGED is 10 and 0 pairs are eligible today, so no pair is displaced unless ten or more become eligible in one
  run. The ranking is label-blind, by n_rows.

**C2 (quant).** `scripts/research/g3_read.py` now calls `read_arms` with the job's own count-only set in both places:
- the route-B reproduction;
- the counts (`job_inputs["count_only"]` = `self_retrain.count_only_arms(ctx.accounts)`, per broker).

The verdict therefore never re-derives a vantage pair as judged when the job counted it only. Test:
`test_g3_route_b_reproduction_reads_vantage_pairs_count_only_like_the_job`.

**C5 (quant).**
- Every sr-v2 RBR15 result is reported with the RBRC15 twin-parity status (open question below).
- No RBRC15 relabel before the G3 verdict without a further quant-signed erratum (not pre-data).
- The twin report decides nothing until parity checks P1-P5 report.

**Quant signature.** "quant-reviewer, 2026-12-07: SIGNED (section 1, 0 K erratum). The signed sr-v2 card
(prereg-2026-11-24-self-retrain.md:56,59, committed before the quant signature and before any RBR15 row) names RBRC15 as
RBR15's control; PR #435 wrote it as `replay:RBR15`, so named_controls reading that prefix is a code-to-card correction,
not a choice. The erratum books 0 K; from the run where icm RBR15 first meets the floors sr-v2 books K for it under its
signed 'K = pairs judged' rule and the run's Holm m grows by one. Conservative: a stronger control can only lower
RBR15's edge vs control. RBR15's OOS rows are not pre-data (printed 2026-11-30, sr-v2-1 F1). Conditions C1, C2, C3, C5
as recorded. The twin report decides nothing until parity checks P1-P5 are answered."

## 2. Vantage-demo's cohort ends; icm-probe's RBR15 and Z3D keep sending (run policy)

Standing rule 2026-11-22: only arms with evidence place orders. The demo learning cohort is the exception, and it is
for learning. A cohort row whose **own** net R is clearly negative is better recorded replay-only: it earns the same r2
labels at zero risk. The arm-vs-twin excess is **not** used here. The random twins read net positive (icm RBRC15
+0.21 R, LCZ3D +0.32 R, vantage RBRC15 +0.42 R on the 12-06 twin report). That is implausible for a random entry and is
an open labelling and costing parity question (below).

Own net R since the cohort start, day-clustered 90 % bootstrap (read 2026-12-07 on the brain):

| broker | arm | r2 net R, all candidates | realised fills (`label_fill_r`) | decision |
|---|---|---|---|---|
| vantage | RBR15 | -0.733 (n 78, 3 days) [-0.78, -0.68] | -0.32 (n 22) [-0.55, -0.19] | stops sending |
| vantage | S1A | -1.46 (n 8, 3 days) | -0.96 (n 5) | stops sending (same switch) |
| vantage | S1B | -0.96 (n 8, 3 days) | -0.28 (n 5) | stops sending (same switch) |
| icm | RBR15 | -0.224 (n 282, 9 days) [-0.33, -0.10] | -0.18 (n 35) [-0.34, +0.56] | **left sending, for the research director on 12-08** |
| icm | Z3D | -0.118 (n 251, 7 days) [-0.17, -0.06] | -0.07 (n 155) [-0.18, +0.02] | **left sending** |

**Vantage-demo: `until` 2027-01-15 -> 2026-12-06** (rule 7: "tighten only; the research director sets `until`").

**The governing reason (quant C6) is rule 8.** The cohort was set up for rl-v1 section 7b and R201's slip gate. rl-v1 is
closed by dependency (K 0), so rule 8's end ("ends with the vantage instance if rl-v1 section 7b fails") is decided.

The net-R table above is a **loss-stopping observation only**. It is never evidence and is never cited in a card. S1A
and S1B stop with the cohort.

From the end, these stop accruing:
- vantage measured slippage;
- R201 slip-gate counts;
- rl-v1 section 7b counts.

Vantage cost priors freeze at their last measured values.

**C3 (quant).** "For the life of sr-v2, the seven vantage pairs (rl_update.ARMS["vantage"]) stay counts-only and never
judged, whatever the cohort's until and whether or not the cohort block exists. Their rows from 2026-12-02 were
outcome-read in this amendment and are never pre-data evidence."

`self_retrain.count_only_arms` now returns that frozen set whatever the accounts say. Test:
`test_count_only_arms_holds_after_the_vantage_cohort_until_passes_or_is_removed`.

The switch is per account and keeps the labels:
- past `until`, every member is retired on vantage (`exploration_arm_cohort_expired`);
- every member stays in `Exploration.recording`: "a named arm refused only by the date window records replay-only as it
  did before the cohort" (`engine/exploration_cohort.py`). Candidates are recorded taken 0 and r2 labelled;
- the twin report and sr-v2's count-only vantage pairs (`count_only_arms`, read from config) keep their rows;
- the replay cap of 1000 records a UTC day per book has room (the largest day in the last 7 days was 267, on icm-probe).

A global `control_mode: replay_only` on RBR15 was rejected. The ARM-SPEC row is shared by both accounts, so it would also
stop icm-probe (below).

**icm-probe RBR15: not moved here.** It is under the research director's waiver of 2026-12-01 (PERF-BLEEDING-ARMS,
to 12-15). The waiver is not void:
- the finding passes on 12-07;
- condition 3 is met: the sr-v4 harm watch scored RBR15 rows 12-01..12-04 (t 136);
- it is the only (account, arm) pair the sr-v4 Phase B gate binds (`SR_V4_GATED`). The gate made 67 decisions from
  12-01 (48 rejected, 5 explore, 14 stale), so only 4 RBR15 fills went out on icm-probe from 12-01;
- moving it would also take icm's only gate-eligible pair out of health's served count.

What the research director should weigh on 12-08 (RBR15-WAIVER-HARM-WATCH):
- its own r2 net R has a 90 % CI wholly below 0;
- the harm watch has run outside its simulated envelope since 12-01 (trailing mean 32 candidates a day against the
  envelope's 22), so its error rate is not the card's;
- the waiver's premise, "RBR15 = random twin", rests on the twin labels in question.

The one-line change, if ruled: `control_mode: replay_only` on the RBR15 row. It is hash-neutral and keeps every RBR15
row on both brokers. RBR15 is PRENAMED, so its replay_only rows stay in sr-v2's read, and sr-v4 v0 scores every
candidate of a replay-only row.

**icm-probe Z3D: left sending.** Its realised fills after the broker's costs are not clearly negative (the CI includes
0). Neither measure is under the house bleeding floor of -0.25 R. Z3D on vantage sends nothing already (N-1a).

**Rollback.** vantage-demo `until: "2027-01-15"`, then restart. RiskGate, stops, exits and every cap stay as they are.

## 3. RBR15RL retired (run policy)

rl-v1 (H-112) is closed by dependency, K 0, never started (`prereg-amendment-2026-12-02-dp-v1-encoder-v3.md`). RBR15RL
was still registered on icm-demo, icm-probe and vantage-demo in `control_mode: broker`. It sent nothing: its K row is
unbooked and every account's `rl_policy` is null. It has recorded 0 candidates in the last 7 days.

RBR15RL now has `retired_day: 2026-12-07` with the closure as its rule. It stays `broker`, so it is not in
`recording` and writes nothing; nobody reads an RL row of a closed card. Its hash and k_id are unchanged. Its
registrations stay, so `ops.accounts.shared_arm_problems` and the family claim checks hold unchanged. With the RL member
retired, RBR15's family has no sender left.

## Open question for quant (not decided here)

Why do the random twins read net positive (+0.21 to +0.42 R) where the arms read negative? The twin report compares r2
against r2 ("no fill cost enters either side"). Check:
- that `redbox_control` and `scalp_control` candidates are labelled with the same legs, stop overshoot and cost model
  as their arms;
- that the control's seeded ladder does not select favourable stop distances (RBRC15's median stop is $4.61, RBR15's is
  $4.00).

Until that is answered, no twin excess should decide a send or a retirement.
