# Amendment (0 K): RBR15's named control, the vantage cohort ended, RBR15RL retired

Signatures (filled in only from the reviewers' own outputs):
- quant-reviewer: _pending_ (section 1: erratum, 0 K; section 2: no read is changed)
- research-director: _pending_ (section 2: vantage cohort `until` under rule 7; the icm-probe RBR15 ruling stays
  with the 12-08 waiver read)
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

**Vantage-demo: `until` 2027-01-15 -> 2026-12-06.** Rule 7 lets the cohort end early: "tighten only; the research
director sets `until`". Two reasons:
- RBR15, its main sender, is clearly negative on both measures.
- The cohort was set up for rl-v1 section 7b and R201's slip gate. rl-v1 is closed by dependency (K 0), so rule 8's
  end ("ends with the vantage instance if rl-v1 section 7b fails") is already decided.

S1A and S1B stop with it. Their n is small, but both measures are negative.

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
