# sr-v4 `--live-costs`: how the document is built

Card: `docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md` rev 5 §2 "Live cost(x)", quant rulings 1 and 8
on PR #555. Code: `goldbot/research/sr_v4_live.py`, `scripts/research/sr_v4_train.py`. Every output stays local
(ADR 0048). The slip export holds aggregates only (no trade row, account login or host).

## What goes in

| Column | Source |
|---|---|
| live candidates | each card arm's own rule on each broker's M1 store (`raw/broker_m1/icm-demo`, `vantage-demo`), 2026-10-01..11-06, first 3 days warm-up (candparity's path, `sr_v4_live.broker_candidates`) |
| `side`, `stop_dist` | the rule's side and stop at k = 1 |
| `spread_dec_usd`, `price_dec` | `sr_v4.decision_quotes` on the broker's own bars; a quote older than 5 min is excluded and counted |
| `dtb3_pct` | FRED DTB3 as of the session day's start (the history labels' dating); values dated and published from 2026-10-01 only (never the holdout) |
| `max_hold_s` | (max_bars + 1) bars (`engine_hold_s`): the rows build's own rule, the window v0's night_share was measured on (prereg rev 6) |
| `slip_ub95_usd` | the broker's r2 leg table (`exploration_data.replay_costs_v2`) of the fills before the decision's session day; per leg (entry + the dearest exit leg) / 2; `live_cost_x` applies max(0.15, ·) |
| night_share | v0's, through `arm_rows` + `v0_night_share`, the fit's own path |

Brokers (prereg rev 6): per arm, every broker where its final order passes parity (pooled), else icm-demo; the
document records which applied, and both the pooled and the icm-only median cost per arm (provenance only).

## Steps (after the evaluator has booked K)

1. **Brain, read-only** (reads aux.db through a `mode=ro` URI into a private temp copy, writes one JSON; a missing
   aux.db refuses and creates nothing):

   ```
   sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python scripts/research/sr_v4_train.py live-slip-export \
       --state-dir state --out /var/tmp/sr-v4-live-slip.json'
   ```

   If the brain cannot reach FRED, download `https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3&cosd=2026-10-01`
   on any host that can, copy it over and add `--fredgraph-csv <file>`. Copy the JSON to the Mac (`~/tmp/sr-v4/`).

2. **Mac, no outcome read:**

   ```
   uv run python scripts/research/sr_v4_train.py live-rows --bars raw --slip ~/tmp/sr-v4/sr-v4-live-slip.json \
       --out ~/tmp/sr-v4/live_rows.parquet
   ```

3. **Mac, K booked** (the same `--k-booked`, `--expected-sha`, `--rows-dir`, `--volmatch` and `--tiers` the fit will
   use; `--broker` must equal the fit's, default icm):

   ```
   uv run python scripts/research/sr_v4_train.py live-costs --k-booked <refs> --expected-sha <rows sha> \
       --rows-dir ~/tmp/hr-rows-1130 --volmatch ~/tmp/hr-rows-1130/volmatch.json --tiers <r11 tiers csv> \
       --live-rows ~/tmp/sr-v4/live_rows.parquet --out ~/tmp/sr-v4/live_costs.json
   ```

   It prints the document's sha256. Pass both to `fit` as `--live-costs ~/tmp/sr-v4/live_costs.json
   --live-costs-sha <sha>`. `fit` recomputes night_share and refuses any difference above 1e-12.

`live-costs` refuses (KNotBooked) before reading a row unless every arm has a booked registry trial row.
