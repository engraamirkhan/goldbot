# Evaluator's note 2026-12-24: the basis of the icm-probe cohort read, and its place in G3

Status: signed by the evaluator, 2026-12-24. K 0. Owed since 2026-12-21 under EVIDENCE-AT-LOAD, so three days late.
Amended 2026-12-24 after quant review (four text edits; ruling, population, dates and exclusions unchanged).
It fixes a basis before the read. It computes nothing and changes no signed rule.

**Ruling.** The register asks me to record that "the G3 read of the icm-probe cohort is decided on replay data". I decline: the
signed texts do not allow it. Two different reads share the date 2027-01-15:
1. **G3 (kill or continue)** has no cohort read. The cohort cannot count for or against it, on fills or on replay.
2. **The cohort's own execution read** is decided on its **frozen broker fills**, each paired with the replay label of the
   same candidate. Replay is the comparator, never a substitute for a missing fill.

## Why
- **G3 card** (`prereg-2026-11-26-g3-read.md`). G3-A lists the ten cohort arms as "not eligible", because a raw re-read against a twin is
  a re-test. G3-C says cohort fill P&L is "reported next to" the verdict and never counts. G3-D bars any new route after 2026-11-27.
- **Replay's only way into G3 was route B:** an sr-v2 model ACTIVE after the 2027-01-10 run, or an sr-v3 model under its
  own dated conditions. The 2026-12-15 focus ruling stopped both, so the 01-03 and 01-10 runs will not happen. Refitting
  now on stored replay rows would be a new route, not a late run.
- **Cohort card** (`prereg-amendment-2026-11-24-demo-learning-cohort.md`). Its metrics are cost per fill, slippage per leg, stop overshoot
  and mean(label_fill_r - label_sim_r). Each needs a broker fill, and a replay-only row has none. The card also says: "Any edge read
  is a new card with its own K."
- **The stop and the reclaim change the count, not the basis.** The fills ended a week before the boxes went on 2026-12-21.

## The cohort read: population and dates
- **Reader and date:** the research-director, once, by **2027-01-08** (focus ruling section 2). This meets the card, which says
  before 2027-01-15. The evaluator checks it. If it is not done by 2027-01-15 it is recorded as "not read", with no extension.
- **Rows:** account icm-probe; arms RBR15, Z3D, Z1P, Z9D, Z10D, S1A, S1B, F1A, Z2P, Z5P; `taken = 1`; closed.
- **Registered window:** since **2026-11-24**, until **2027-01-15**. The last fill was on **2026-12-14** (20:01 UTC, focus ruling
  section 5), so the sample is final. It is not topped up from replay, another account or a rebuilt box.
- **Epochs, never pooled** (`prereg-amendment-2026-11-26-cohort-unlimited.md`): *capped*, from 2026-11-24 to the flip; *unlimited*,
  after it. Each row's `limits_epoch` tag decides, not a calendar date. The flip was committed on 2026-11-25, so expect few capped fills.
- **Cells:** session x order type x timeframe, within one epoch, at least 30 fills each.
  Definitions, fixed here before any query because the card names the cells but does not define them. **Session** is the
  cost table's own label (`DEFAULT_SESSIONS`: asia, london, newyork; the thin hours around the daily break count as
  asia), taken at the entry send for entry slippage, cost per fill and the gap, and at the exit for exit slippage and
  stop overshoot. A leg stamped while the market is closed is left out and counted. **Order type** is "market" for every
  entry, so it does not split entry slippage, cost per fill or the gap: the adapter sends exploration entries at market
  only (`mt5_adapter.py`), and `cost_of_record.py` defines its population as filled exploration market orders. The
  store's `order_type` column is never written for exploration arms (`order_send.record_fill`), so its absence is not a
  missing value. Exit legs store no order type either, so exit slippage is split by the leg's stored `kind`; an exit leg
  without one is counted as "unread", never inferred. Stop overshoot is one kind, the initial stop. **Timeframe** is the
  arm's own. **Exit slippage and stop overshoot** follow `cost_of_record.py` with `stop_legs=False`: overshoot covers
  stop exits at the initial stop only, and exit slippage covers the other exits except target fills, so no stop is
  counted twice. **Cost per fill** is, in USD per oz, the spread at send plus entry slippage plus the exit's slippage or
  overshoot (a target fill adds none) plus commission plus paid swap. Spread, slippage and overshoot are as measured,
  with adverse positive and favourable negative, with no floor and no prior. Commission is the amount charged. Swap
  counts only when paid; a swap credit is ignored, as in `label_fill_r`. A fill with any of these parts missing is left
  out of this metric and counted; a missing part is never read as zero. Each metric's 30-fill floor counts its own legs,
  not all fills. If that file's test marks the broker's stop exits as filled at the stop price (`trusted` false),
  overshoot is reported as a demo artefact, not as a measurement.
- **Replay label:** r2, because the card's Purpose defines the labels as "the r2 replay of every candidate". The stored column
  `label_sim_r` holds r1 (a flat slippage prior), so r1 is shown beside r2 and decides nothing. The fill label is `label_fill_r` (v1).
- **Reported with each cell:** fills, days and a day-clustered 95 % interval (descriptive; the card sets no pass threshold), and the
  tier-1 in/out-of-window column of the 2026-12-11 disclosure.

## Excluded rows (each group counted in the read)
- Replay-only rows of the ten arms, including all recorded after an arm stopped sending; and every LC*, F1C, RBRC15 and S0 control row.
- Every vantage-demo row (its cohort ended 2026-12-06), and on icm-probe GD1P, RBR15RL, BXL*/BXLC*, cost probes and any other arm.
- Unlimited-epoch fills where `evidence_exclusions.unlimited_market_state` is true (this includes unread market state), and rows
  already void or quarantined under the standing rules. No row is dropped by hand.
- **Kept:** the pre-change tier-1 window fills (2026-12-11 disclosure), and the fills sent while EVIDENCE-ONLY-ORDERS was breached. The
  breach is a compliance cost. Removing those fills now would be selection after the fact.
  *Correction added 2026-12-30, signed text unchanged: these fills were allowed, not a breach
  (`ruling-2026-12-30-breach-scope.md`). They are kept either way.*

## Not readable
- A cell with fewer than 30 fills after exclusions. It is not rescued by pooling epochs, sessions, order types, timeframes or brokers.
- For the gap metric, a fill without both labels is left out and counted. The 30-fill floor applies to the pairs that remain.
- `label_fill_r` (v1) reads a missing commission or swap as zero, and charges neither when the account-currency rate
  (`fx_acct_per_usd`) is missing. The gap metric therefore reports how many of its fills have any of the three missing; each
  such fill can only look better than it was. (Final wording of this bullet: quant-reviewer.)
- An epoch or metric with no readable cell is reported "not readable". That is neither a pass nor a fail, nor evidence of low cost.
- **Limits on what is readable:** the fills are a selected subset, and arms left the sample at different dates because
  of their results. r2 is charged from the broker's own earlier fills: each label uses only fills from before its own
  session day, so never its own fill, but earlier cohort fills can be among them. A leg with enough fills is charged the
  upper 95 % bound of its mean slippage, floored at zero; a thinner leg, and every time exit, is charged a flat prior.
  Favourable slippage is never credited. A small gap is therefore partly built in, and a gap in the fills' favour is
  partly expected. Demo fills do not prove real-money fills.

## Consequence
- **For G3: none.** It is read as signed on 2027-01-15 12:00 UTC (data cutoff 2027-01-08 21:00 UTC). Route A closed empty and route B's
  runs are missing, so G3-D gives **MAINTENANCE** from 2027-01-16 00:00 UTC. ADR 0125 (Consequences; section 8 leaves G3 unchanged) and the
  CTO and research-director rulings of 2026-12-21 agree. No cohort result can move it, and box-learn runs only under the owner's override.
- **For the cohort: it ends**, whatever the read shows. Renewal is stopped by G3-E, and no arm passed the self-retrain to fold into.
- **Use of the read:** descriptive execution cost only. It never supports an edge, promotion or real-money claim. The focus ruling meant it
  for box-learn-v1, now closed NOT_READY. It can reach box-learn-v2 only if that card names it before its freeze.
- **For EVIDENCE-AT-LOAD:** this note discharges the evaluator's item in corrected form. The row's other items stay open.

## What I had already seen
I ran no query. The documents I read before signing quote cohort results: P&L (including an average per fill), mean R
and twin comparisons for several arms, a replay (r2) interval for Z3D, and weekly loss totals. They also quote a pooled
replay cost per candidate, and fill and replay means for GD-1, which is not in the cohort. I saw no cohort figure for
slippage per leg, stop overshoot or the fill-minus-replay gap, on r1 or r2, and no figure by the cells of this read. I
did not search for one, so I do not claim that none is published. The quant-reviewer reports that scorecards 2026-12-10,
2026-12-12 and 2026-12-14 publish per-arm comparisons of fill R with the arm's own r2 label R for some cohort arms. I
have not opened them, but this read is therefore not blind to that gap at arm level, and I do not claim it is. After
signing, while checking the quant-reviewer's edits, I also read a code comment (`exploration_data.py`) giving an r1
fill-versus-replay bias for fills made before this cohort and attributing most of it to r1's flat slippage prior. The
r2-over-r1 choice was made before that and does not rest on blindness: the card defines the labels as the r2 replay, and
`replay_parity.py` already defined the gap as fill minus r2. Both are shown, and r2 is the figure of record whichever is
smaller.

## Signatures
- Evaluator: signed 2026-12-24, as amended.
- Quant-reviewer: SIGNED 2026-12-24 on the amended text, including the order-type correction, the cost-per-fill definition and the
  `label_fill_r` missing-cost limit (commission, swap or currency rate). The refusal of "decided on replay data", r2 as the comparator,
  the window, exclusions, 30-fill rule and cell definitions follow the signed cards and the code they cite. K 0. Not blind: I had seen
  per-arm fill-versus-label text in a published scorecard, and no figure by cell.
