- 2026-11-30 G3 read kit (card prereg-2026-11-26-g3-read.md, due 2026-12-06; red-team 11-30 action 1; 0 K):
  `scripts/research/g3_read.py` on a backup-API copy of aux.db (live file opened `mode=ro` only). `--counts` (the
  12-13 dry run, the 01-10 eligibility snapshot, pre-flights): per-arm counts against the route-A floors (100 arm
  candidates, 30 paired days) and the sr-v2 floors (200/100/10/50), with `--project` linear projections; prints only
  integers, flags, dates and ids (`assert_counts_only` refuses a float or an outcome key). `--verdict`: refused before
  2027-01-15 12:00 UTC; route A per the card (r2 net R clipped at +-10 R, day means, paired d_t, stationary bootstrap
  mean block 5, B 10,000, one default_rng(20270115) stream, Holm at 0.025, own mean > 0; insufficient from the 01-10
  snapshot, 0 K); route B re-derives the 01-10 sr-v2 run (the job's own inputs, `compute_broker` + `decide`) and
  counts a stored ACTIVE row only when it reproduces and every broker's run is ok with K rows written; any failure
  to produce evidence reads MAINTENANCE. Any demo row decided before 2026-10-01 raises `HoldoutSealed`. The route-A
  eligible set is an input YAML (closed 2026-12-06) the evaluator commits; signatures stay the evaluator's and
  quant's. Tests: `tests/research/test_g3_read.py`.
