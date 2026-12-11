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

## Reported, not gating: the second kill clause (HIGH, for the quant)

The second kill clause is the mean delta against G0 below −0.05 R once 500 rows are in. It was read on the same null
paths at every row from 500 to the horizon. **It fires on a model that does no harm 23 % to 41 % of the time**:
- shadow, 23 % to 41 %;
- champion, 23 % to 39 %.

The cause is the standard error. At sd about 1.2 R and n = 500, the SE of the mean is about 0.054 R. A threshold of
−0.05 R is therefore within one SE of zero.

The nightly check looks less often than every row, so its rate is somewhat lower, but it is still of this order. The
clause is the card's (section 8), and this note does not change it. It is raised for a ruling before the first send.
One candidate fix is a clause on the same e-process.

## Assumptions

- **Candidate rates.** The rates are the rev 9 envelope, 5 and 22 a day. The measured icm GEO candidate rate has not
  been measured yet.
- **Shadow and champion as separate cells.** A shadow followed by a champion under one K runs the kill rule over both
  sets of rows in decision order. Each cell's horizon covers that run.
