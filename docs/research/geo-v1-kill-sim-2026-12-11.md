# geo-v1 kill and revert threshold: false-alarm simulation (0 K, label-blind), 2026-12-11

Card: `prereg-2026-12-11-geo-v1.md` section 8 (the threshold ladder) and section 10a (the shadow bootstrap). Ruling:
quant, 2026-12-11, on the promotion deadlock ("Kill simulation").

## What was run

`python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k.txt` at seed 20261129, with 10,000
replications per cell. The run reads no label, candidate or registry row. Only synthetic null rows are used, so the
true mean delta is 0.

- **Process.** sr-v4 rev 9's per-row empirical-Bernstein e-process (`sr_v4_harm.run_paths`, clip ±10 R, λ cap 1/2).
  This is the same arithmetic that `geo_demo.kill_rule` and `geo_loop.rollback_check` run.
- **Grid.** 12 cells:
  - two sources: the rev 9 synthetic block-bootstrap recipe, and Student t3 scaled to sd 1.2;
  - three dependence variants: none at 5 candidates a day, day ICC 0.075 at 5 a day, and day ICC 0.03 at 22 a day;
  - two row shares: shadow 1.0 (a shadow scores every candidate) and champion 0.72 (the model branch of the split).
- **Horizon.** At most 1,500 model rows, across 750 session days.
- **Pass rule.** At a rung, the false-alarm Clopper-Pearson 95 % upper bound must be at or below 0.055 in every cell.
  The ladder is 20, 25, 30 and 40, and every rung is read on the same paths.

## Result

**Rung 20 passes every cell.** `LOOP.kill_e = LOOP.revert_e = 20` (`goldbot/research/geo_constants.py`).

The worst cell is shadow, t3, ICC 0.03 at 22 a day. Its CP upper bounds by rung are:

| Rung | 20 | 25 | 30 | 40 |
|---|---|---|---|---|
| CP upper | 0.0308 | 0.0223 | 0.0176 | 0.0119 |

The worst champion cell has a CP upper of 0.0202 at rung 20.

Log sha256: `b03917f643493402068b871771b28ee0d6e388bbac8449750228c9abfa652e4e`. This value is pinned as
`LOOP.kill_sim_sha256`. The log is deterministic, and a rerun gave the same hash.

## Why this differs from sr-v4

20 failed for sr-v4 at ICC 0.03 at 22 a day. The difference is the horizon: geo-v1's watch is capped at 1,500 model
rows, and a shorter watch gives an anytime process fewer chances to cross.

## The second kill clause, superseded (quant S6 ruling Q1)

The first run read the old second clause (mean delta against G0 below −0.05 R once 500 rows are in) on the same null
paths: it fired on a harmless model 23 % to 41 % of the time, because at sd about 1.2 R and n = 500 the SE of the mean
(about 0.054 R) puts −0.05 R within one SE of zero. The ruling replaces it, and the 200-row rolling revert clause, with
a day-clustered bound: trip when n ≥ n_min, m̄ < −0.05 R and m̄ + KILL_Z·SE_day < 0, SE_day =
sqrt(Σ_d (S_d − n_d·m̄)²) / n (kill: n_min 500 over all model rows; revert: n_min 200, cumulative over the champion's
rows since its pointer). The bound is checked at each session-day end, as the nightly job reads it.

## S6 union run

`python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k-v2.txt`; seed 20261129, 10,000
replications a cell, horizon 1,500 model rows. Kill = e-process > 20 OR the kill bound (all 12 cells); revert = e
against the parent > 20 on an independent null path OR the revert bound (6 champion cells). Ladder KILL_Z
{3.0, 3.25, 3.5}, pass rule CP upper ≤ 0.055 in every cell. **KILL_Z = 3.0 passes every cell.**

| cell | rate/day | kill union (z=3.0) | revert union (z=3.0) |
|---|---|---|---|
| shadow synthetic none | 5.00 | 0.0042 | |
| shadow synthetic icc0.075 | 5.00 | 0.0082 | |
| shadow synthetic icc0.03 | 22.00 | 0.0161 | |
| shadow t3 none | 5.00 | 0.0105 | |
| shadow t3 icc0.075 | 5.00 | 0.0162 | |
| shadow t3 icc0.03 | 22.00 | 0.0333 | |
| champion synthetic none | 3.60 | 0.0053 | 0.0087 |
| champion synthetic icc0.075 | 3.60 | 0.0086 | 0.0157 |
| champion synthetic icc0.03 | 15.84 | 0.0129 | 0.0296 |
| champion t3 none | 3.60 | 0.0128 | 0.0210 |
| champion t3 icc0.075 | 3.60 | 0.0140 | 0.0275 |
| champion t3 icc0.03 | 15.84 | 0.0246 | 0.0487 |

Log sha256 cf0fb2dd657020e498b1d007e8310fc0272f9edd14e36d7ca7d1d2c45182c721 (`LOOP.kill_sim_sha256`).

## Measured base-arm rate (Q3, label-blind) and the rate tripwire

Decision times only, from a local aux.db copy (`exploration_obs`, 2026-10-27..2026-11-13, 14 session days):
Z3D 25.0, Z10D 6.79, Z9D 5.43 (icm-demo) and Z5P 5.0 (icm-probe) candidates per session day; RBR15 had none in the
window. If every base candidate became a GEO candidate on one account, the rate would be about 42.2 a day, above the
grid's 22. An informational rerun at that rate (`--rate 42.2`, ICC 0.03; log sha256
e0172b4db40630363ab6aefd587ad83b64516bae3df61d4ceb7e8f43d5ba7800) **fails at every rung**: shadow t3 kill 0.0649 /
0.0639 / 0.0633, champion t3 revert 0.0843 / 0.0716 / 0.0632. This is why the card carries the rate tripwire
(section 10a): above 22 a day over the first 20 session days GEO serves G0 until a rerun at the measured rate passes.
The snapshot is a month old and mixes accounts, so it is not the tripwire's number; the tripwire reads the GEO
decisions themselves.

## S7 v3 run: the capped harm stream (quant S7 ruling on the 42-a-day rate)

**Why.** The S6 rerun at the measured 42.2 a day failed every rung, so the rate tripwire would have held GEO to G0 for
good. The ruling caps the stream the reads see instead of holding: kill and revert read at most HARM_CAP = 16
model-branch rows a session day, the ones with the lowest sha256(candidate_id) (`geo_demo._harm_stream`;
deterministic and blind to outcomes, so on null rows it is exactly min(rows that day, 16)), and clause 2 also needs
BOUND_MIN_DAYS = 20 distinct session days. Prequential reads and the shadow look stay uncapped. The tripwire is retired
as a hold (`geo_rate` reported only; aux 60 stays, nothing writes it).

**What was run.** `python scripts/research/geo_kill_sim.py --log ~/tmp/learn-1211/geo-kill-sim-10k-v3.txt`; seed
20261129, 10,000 replications a cell, horizon 1,500 model rows over 750 session days, the cap and the day floor on
every path. Raw rates 5 (none, and ICC 0.075), 22 (ICC 0.03), 42.2 (ICC 0.03), 100 (ICC 0.03, and ICC 0.075); shares
1.0 (shadow) and 0.72 (champion), applied before the cap; sources synthetic and t3: 24 cells, none dropped. Kill = the
e-process > KILL_E OR the kill bound; revert (champion cells) = e against the parent > REVERT_E = KILL_E on an
independent null path OR the revert bound. Pre-declared fallback: the first passing pair over KILL_E {20, 25, 30, 40}
(outer) x KILL_Z {3.0, 3.25, 3.5} (inner); pass rule CP upper ≤ 0.055 in every cell; none passing: GEO never sends
(SHADOW allowed). Every e threshold reads the same e-process path.

**Result: KILL_E = REVERT_E = 25, KILL_Z = 3.5** (pinned in `goldbot/research/geo_constants.py`). Every rung tried,
worst CP upper over the 24 cells (the worst cell is champion, t3, ICC 0.075 at 100 a day, revert union, for every
rung):

| KILL_E \ KILL_Z | 3.0 | 3.25 | 3.5 |
|---|---|---|---|
| 20 | 0.0766 fail | 0.0697 fail | 0.0646 fail |
| 25 | 0.0644 fail | 0.0575 fail | **0.0524 PASS** |
| 30 | 0.0558 fail | 0.0488 PASS | 0.0437 PASS |
| 40 | 0.0472 PASS | 0.0401 PASS | 0.0349 PASS |

Cells at the chosen pair (rate after share; the cap applies after it):

| cell | raw rate/day | rate/day | kill union | revert union |
|---|---|---|---|---|
| shadow synthetic none | 5 | 5 | 0.0016 |  |
| shadow synthetic icc0.075 | 5 | 5 | 0.0050 |  |
| shadow synthetic icc0.03 | 22 | 22 | 0.0059 |  |
| shadow synthetic icc0.03 | 42.2 | 42.2 | 0.0058 |  |
| shadow synthetic icc0.03 | 100 | 100 | 0.0077 |  |
| shadow synthetic icc0.075 | 100 | 100 | 0.0279 |  |
| shadow t3 none | 5 | 5 | 0.0027 |  |
| shadow t3 icc0.075 | 5 | 5 | 0.0100 |  |
| shadow t3 icc0.03 | 22 | 22 | 0.0141 |  |
| shadow t3 icc0.03 | 42.2 | 42.2 | 0.0132 |  |
| shadow t3 icc0.03 | 100 | 100 | 0.0121 |  |
| shadow t3 icc0.075 | 100 | 100 | 0.0441 |  |
| champion synthetic none | 5 | 3.6 | 0.0012 | 0.0025 |
| champion synthetic icc0.075 | 5 | 3.6 | 0.0039 | 0.0061 |
| champion synthetic icc0.03 | 22 | 15.84 | 0.0056 | 0.0089 |
| champion synthetic icc0.03 | 42.2 | 30.384 | 0.0058 | 0.0097 |
| champion synthetic icc0.03 | 100 | 72 | 0.0061 | 0.0095 |
| champion synthetic icc0.075 | 100 | 72 | 0.0245 | 0.0302 |
| champion t3 none | 5 | 3.6 | 0.0040 | 0.0056 |
| champion t3 icc0.075 | 5 | 3.6 | 0.0077 | 0.0104 |
| champion t3 icc0.03 | 22 | 15.84 | 0.0126 | 0.0193 |
| champion t3 icc0.03 | 42.2 | 30.384 | 0.0155 | 0.0206 |
| champion t3 icc0.03 | 100 | 72 | 0.0143 | 0.0241 |
| champion t3 icc0.075 | 100 | 72 | 0.0475 | 0.0524 |

Worst kill union 0.0475, worst revert union 0.0524 (both champion, t3, ICC 0.075 at 100 a day). The 0.0524 is
0.0026 under the bar: the 100-a-day ICC 0.075 cell is the binding one, and a dependence above ICC 0.075 at that
rate is outside what this pair was shown to hold. Log sha256
6a154ecf749739ae56200b8b79270d5c4a5f0a9ff8e9536d0e8831e1adb9e312 (`LOOP.kill_sim_sha256`); a second run gave the same
hash.

## Assumptions

- **Candidate rates.** S6: the rev 9 envelope, 5 and 22 a day; the measured base-arm rate was above it (Q3). S7: the
  grid adds 42.2 and 100 a day, and the cap bounds any higher rate (section below); the tripwire is retired.
- **Shadow and champion as separate cells.** A shadow followed by a champion under one K runs the kill rule over both
  sets of rows in decision order. Each cell's horizon covers that run.
