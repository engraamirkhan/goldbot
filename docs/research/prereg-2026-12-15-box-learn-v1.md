# Pre-registration: `box-learn-v1`. Trade every box break+close from the level to the next box, collect the data, learn which trades pay and why (levels, stop, indicator combinations), backtest, then run on demo (H-114)

Principal ML researcher, 2026-12-15. Owner directives of 2026-12-15, in his words:
- "it can learn from break and close box strategy together with money flow indicator and as many as required"
- "the deep learning model should focus on the levels to enter and exit based on indicators"
- "for multiple time frames"
- "and learn which combination of indicators are profitable"
- "just trade every break and close from level to enter to the next box, and then form sufficient data, learn which
  trades were profitable and why, multiple indicators could be used to test various models, backtested and then run
  live"
- "you can leave the sl and not set and then learn which sl to use, but you can take almost all trades and close this
  way"
- "on 15 min, 1 hour, 4hour in particular"

Standing directives: no added spend, and "retrain and fine tune weights based on the output".

**Status: rev 5, FROZEN** (rev 4 quant SIGN WITH CHANGES, findings 1-8 applied in rev 5; RD signed at 8716ef94).
Frozen card sha: `4e7a32611b26ca7b575e5abe8dffd93b03d615b4` (the rev 5 freeze commit; this header line is the only change after it). Any other change is a new revision under §9's K rules.
- Rev 1 (2c115191) received quant-reviewer SIGN WITH CHANGES. Findings 1-8 were applied in rev 2 (62ba7680) and are
  kept here (§13).
- Rev 3 restructures the card into the owner's sequence: Stage A (data), Stage B (learn), Stage C (run). It adds the
  no-stop base label, the disaster stop and the 15m/1h/4h primacy.
- Rev 3 needs a fresh quant look at the items in §14 before any label is computed. Findings 1, 7 and 8 bind before
  any label.

**Status of evidence.** Nothing is counted, labelled, fitted or booked by this card. Demo only. **Real money is never
traded under this card** (Stage C). The holdout 2025-10-01..2026-09-30 stays sealed.

## 0. Evidence and honest prior

| Fact | Value | Source |
|---|---|---|
| 15m roster rule with the MFI gate | gross +0.030 R (t 1.61, n 5,684); **net −0.297 R**; 0 net-positive years | `hypotheses.md:284` (R-15), `:415` (H-50) |
| Take-all, own-TF box break to the next box, history (RB1H / RB4H) | net −0.159 / −0.162 R a candidate; vs a random ladder −0.008 / −0.054 R; 0 of 8 years net > 0 | `hypotheses.md:677` (H-99) |
| The same rule on demo for a week (RB15) | replay −0.077 R vs its random ladder −0.061 R; retired | `config/exploration_arms.yaml:419` |
| Box exits 15m-4h, 2018-25 | net −0.199 to −0.288 R; this family's confirm window is **CONFIRM-SEEN** | `hypotheses.md:466` (H-80 R2), `:672` |
| Meta-label over box breaks (ML-M2) | top decile net −0.513 R; "a cost problem, not a model problem" | `meta-label-screen-2026-11.md:12-17,54-57`; R-20 `hypotheses.md:290` |
| geo-v1 (exits + skip over 8 retired arms, incl. RBR15) | ABSTAIN: skip-all won (base −0.341 R/event) | `prereg-2026-12-11-geo-v1.md:459` |
| Replay-only recording of the take-all rule today | RBR15 / RBR1H / RBR4H + random controls run replay-only to 2027-06-30 | `config/exploration_arms.yaml:446-453` |
| ATR today ($/oz) | 15m 8.01, 1h 17.73, 4h 36.61 (1d 87.63) | `costs-binding-2026-10-18.md:149` |
| Realised vs charged round trip, icm 12-01..12-14 | all 0.38 vs 0.23; New York 0.578 vs 0.23; Asia 0.34 vs 0.272 $/oz | `docs/process/scorecards/2026-12-15.md:75` |

**Directive exception to R-20 (condition not met; RD and quant 2026-12-15, owner rule 11-26). Falsifiable claim: cost
in R drops at higher T or with wider stops while the gross edge per ATR survives. Stage 0 reports C_all gross per ATR
by T, label-blind. If the verdict is NULL, ABSTAIN or HARMFUL, every bar-derived box model on 5m-1w is closed with no
further directive exception.**

**No PASS on any primary T, NOT_READY included, closes the exception.** Stage 0's gross-per-ATR report is
descriptive; it decides nothing.

**Sizing (owner's decision, 2026-12-15; his words: "the system will use 0.01 per xauusd trade per account"; "can be
adjustable but later"; "in fact should be adjustable but default should be 0.01 at a given time").**
- Every XAUUSD trade uses the account's lot setting: **one config value per account, default 0.01 lot (about 1 oz)**.
- At any given time, every trade on an account uses that account's current setting. There is no per-trade,
  R-based, equity-based or adaptive sizing. No adaptive sizing is built in v1.
- **The model never sets the lot.** Changing the setting is an operator or owner config action within RiskGate
  limits. A change for box-learn-v1's served rows is the owner's decision, made after the demo forward pass.
- **The lot in effect is recorded on every candidate and every fill.** Labels are kept in $/oz, ATR_T and R, so a lot
  change never changes a label. Money figures are reported as net $ per trade at 0.01 lot ($/oz × 1 oz) and at the
  lot in effect.
- Real money uses the same setting and stays behind the owner's unlock.

This card re-tests the R-15/R-20 family (retired_id R-15/R-20). Every input is bar-derived, so it is not a new
information source in R-20's sense. What is new:
- the stop is learned, not fixed;
- entry is at the level;
- targets include a higher-timeframe box;
- multi-timeframe MFI, box and trend context is used.

**Honest prior.**
- The take-all arms on demo are **expected to lose demo money**: H-50 was −0.297 R net, and H-99 / RB15 were negative.
  They exist to collect fills and paths, not to make money. Higher timeframes may differ, which is why every read is
  per timeframe.
- P(learn PASS on at least one of 15m/1h/4h) is about 8 %. P(PASS through test_old and confirm) is about 3 %. 15m is
  the least likely to pass because cost in R is highest there; 4h is the most likely but the least powered.
- P(at least one combination rule is confirmed) is about 10-15 %.

## Stage A: data (take every break+close, level to next box, no stop in the base label)

### A1. History candidates

- **Event (one family; timeframe is a variant):** bar t of T has a candle **body close** through a live replica box
  edge: long when close[t−1] ≤ top < close[t], short mirrored.
  - This is `redbox_break`'s event (`goldbot/research/arm_rules_redbox.py` header and `events`).
  - Boxes are the replica's own-T `sr_channel` boxes in force at t. When several boxes are crossed, the broken box is
    the farthest one.
  - **No filter.** MFI, trend, golden zone and break depth are recorded as features, never gates.
  - Both sides.
- **Primary T: 15m, 1h, 4h.** Secondary (history only; descriptive tables, higher-timeframe context features and
  levels; not modelled, K 0): 5m, 2h, 1d, 1w.
- **Windows:** learn_old 2003-05 and learn 2010-17 (fit). test_old 2006-02..2009 and confirm 2018-01..2025-09 are read
  once each, after a learn PASS (§B6). The holdout is refused.
- **Entry at the level.**
  - The base entry is **E1**: a limit at the broken box edge (the retest). It lives for 4 bars of T.
  - It fills only when the **ask (long) or bid (short)** trades **at least 1 tick through** L on a 1m bar strictly
    after decision + send delay: mid low ≤ L − h − tick (long) or mid high ≥ L + h + tick (short), with h the frozen
    half spread.
  - The fill is at L. Gaps never improve the fill. This limit label (E1) is the level's own value, and it is
    **descriptive**.
  - **E1m, the servable and matching label:** a market order at the **close of the first 1m bar whose ask/bid touches
    L**, plus the send delay. This is what the demo engine does (§A4 item 1). The gap E1m − E1 is reported per T.
  - The candle closing through the edge means the price is already past L at decision, so a market order would not
    be "at the level". If there is no retest, the event is recorded NO_RETEST, labelled 0 R and charged no cost.
  - **E0** (the market at decision + send delay, the geo-v1 entry rule) is labelled on every event as the
    counterfactual, so the retest rate and its selection effect are measured.
  - **EK (owner 2026-12-15: "key levels are also good area of entry and exit"):** a limit at the **nearest key zone in
    the trade direction's pullback side**: the nearest support zone below the close for a long, resistance above for a
    short.
    - It uses the zone's price from `goldbot/features/key_levels.py`, the book in force at decision, joined asof
      `available_utc`.
    - The zone must lie within 2 ATR_T of the close, else EK is infeasible.
    - Same fill rule (ask/bid at least 1 tick through) and same 4-bar life. The EK limit label is descriptive;
      **EKm** (market at the close of the touching 1m bar + send delay) is the servable label.
  - R-RS (`hypotheses.md:289`) showed
    limit fills select adversely.
- **Base exit:** the **next box edge** beyond the entry in the trade direction, with the broken box excluded (the
  `redbox_break` `next_edge` rule), or a **time exit** at T's maximum hold: **15m 96 bars (24 h), 1h 48 (48 h), 4h 24
  (96 h)**. If there is no next box, the event is recorded NO_NEXT_BOX and only the hold applies.
- **No stop in the base label** (S_none). Each event runs from entry to the next box or the time exit.
- **The ordered 1m path from fill to time exit is the record.** It is stored as an index range into the sha-pinned 1m
  rows file, not as a copy. Every stop on the menu (§B2) is applied **offline from that path**, never from MAE/MFE
  summaries (quant finding 8a).

### A2. Labels and costs (frozen; quant findings 2, 5, 8)

- **Label rules:**
  - Net R is computed on mid prices: entry mid L − h (long), round trip charged once.
  - Stop levels for 1m bar j use bars before j only.
  - A bar that touches both stop and target counts as the stop. A fill bar that also touches the stop counts as a
    stop.
  - The time exit is at the last bar's close.
  - X_next and X_htf come from boxes in force at decision_utc on **closed** bars only.
  - Labels are clipped at ±10 R.
- **Costs, realised or higher:**
  - Round trip: W2 bps × session factor, where the factor is max of max(1, realised/charged) on the scorecard (New
    York 2.5, London 1.65 (all-session), Asia 1.25) and COST-DEFAULT-REPIN's factor if it is published before the
    first label.
  - **The factors are frozen into the label hash** and never revised.
  - Swap is charged per actual rollover crossed, with Wednesday ×3.
  - Spread, slippage and commission sit in the label only; there is no second hurdle.
  - Stress test: 1.5× cost.
- **Feasibility at the fixed lot (label-free; replaces the minimum-lot masks after the owner's sizing decision).**
  - Every template trades the account's lot, default 0.01. Its risk is the stop distance in $/oz × lot × 100 oz,
    which is **the stop distance in $ at 0.01 lot**.
  - A template is feasible when that risk, converted at the GBPUSD frozen at signing, is ≤ the arm's frozen per-trade
    `max_loss` (the gate's cap, `goldbot/risk/gate.py:864-866`) **and** ≤ the account's daily loss limit
    (`daily_loss_limit_abs`, frozen at signing).
  - No equity-percentage rule applies, so the £1,000 1 %-of-equity mask (rev 2-3) is withdrawn.
  - **Reported per template and T:** the $ risk at 0.01 lot, and the share of events feasible under (a) the demo
    accounts' frozen limits (**binding for this card's verdict**) and (b) a £1,000 account with a £50 daily loss
    limit (binding for any real-money card). For (b), BXL4H's D_T of about $73 ≈ £58 exceeds the £50 day on its own,
    so 4h disaster-stop trades would be infeasible on a £1,000 real account at 0.01 lot.

### A3. Stage A descriptive reads (learn 2010-17 only; K 0; menu, features and reading rule frozen before them)

Per T (primary and secondary):
- counts per year and side;
- retest (E1 fill) rate;
- **share of S_none trades that reach the next box before the time exit**;
- **MAE distribution** (q10/25/50/75/90/99, in ATR_T and in box heights), ordered on the path;
- median decision-time cost in R per stop;
- **C_all gross mean per ATR_T** (the R-20 test quantity);
- share of events feasible under each limit set (a) and (b), and the $ risk at 0.01 lot per stop.

These describe; they select nothing. Any change to the menu, features or rule after they are seen is a new spec
(K +1).

### A4. Demo take-all arms (learning class; demo only, never real money)

**Does an existing rule already do "enter at the level, target the next box"?** Partly. `redbox_break` (RBR15 /
RBR1H / RBR4H) has the same event, no filters, the next-box target and the roster holds. It is missing four things:

| # | Missing | Needed |
|---|---|---|
| 1 | Entry at the level. It enters at the next open, a market order (`arm_rules_redbox.py` header). | `entry_mode: level_touch`: the engine has no pending orders, so a market order is sent at the first 1m touch of L by the ask/bid rule, within `entry_ttl_bars` 4. The label uses the same rule. |
| 2 | A no-tight-stop bracket. `per_trade_bracket: redbox` puts the stop just beyond the broken box. | `per_trade_bracket: bxl`: disaster stop D_T (below) + next-box target + hold. |
| 3 | The full indicator snapshot. The rule records 11 review FEATURES. | The nightly snapshot of the 97-column pool (§B1) per candidate, `available_utc`-stamped, every rung. |
| 4 | Path labels. r2 replays one bracket. | `box_learn_label`: every menu template from the stored 1m path, from broker M1 bars (`engine/broker_bars.py`). |

**Arms** (new ids; none exist in `config/exploration_arms.yaml`). The arms run after the W1 arm retirement, on two
demo accounts, each at that account's lot setting (default 0.01):
- **icm-probe (primary).**
- **vantage-demo**, which has no enterable arm today. It adds a second broker's fills, which is new information for
  the fill-vs-label gap. It depends on the CTO's G5-VANTAGE-STOP ruling (due 12-19).
- **Not icm-demo.** It is the same broker as icm-probe, so its fills would be duplicates; icm rows are de-duplicated
  across accounts (`hypotheses.md:684`).
- **Per account:** each account carries the three arms and their replay twins, recorded on that account's broker
  bars. Evidence is keyed (broker, arm). **icm-probe is binding, declared in advance**; vantage-demo and the pooled
  read are reported only (§9).
- **K:** the learning K row is the arm's config hash, the same on both accounts. K therefore stays at 6 rows for the
  arms; quant to confirm, §14 Q-F. Each has `role: learning`, its own K row and a dedicated replay-only random-ladder control (the
`redbox_control` mechanism). The control mode is replay_only, which is allowed on 15m/1h/4h and refused on 1d/1w
(`arms.py:1217`).

| Arm | Control | T | Hold | Disaster stop D_T | $/oz today | max_open |
|---|---|---|---|---|---|---|
| BXL15 | BXLC15 | 15m | 96 | 3.0 × ATR14(15m) | about 24 | 2 |
| BXL1H | BXLC1H | 1h | 48 | 2.5 × ATR14(1h) | about 44 | 2 |
| BXL4H | BXLC4H | 4h | 24 | 2.0 × ATR14(4h) | about 73 | 1 |

- **Rule** (new, `box_level_break`). It reuses `arm_rules_redbox.events`, `next_edge` and the replica boxes. Params:
  - `entry_mode: level_touch`, `entry_ttl_bars: 4`
  - `per_trade_bracket: bxl`, `disaster_atr: {15m: 3.0, 1h: 2.5, 4h: 2.0}`
  - `target: next_box`, `hold_bars` as above
  - `min_stop_usd: 1.0`, no max_stop band (that band would act as a filter)
  - `end_utc`: since + 45 days
  - `prereg`: this card
- **Disaster stop.** D_T is set at k × ATR14 of T at decision. Its only job is account survival; it is not a trading
  stop.
  - RiskGate stays the only order path and is not loosened. It sends the account's lot setting (default 0.01) and
    refuses when D_T × lot exceeds the arm's `max_loss` or would breach the daily loss limit. The arm records such a
    refusal as DISASTER_TOO_WIDE or DAY_LIMIT and still labels it by replay.
  - **Engine change (implementer + trading-safety review):** a per-account XAUUSD lot setting, default 0.01, used in
    place of equity-based sizing on these rows. RiskGate's loss limits are unchanged.
  - The disaster stop satisfies the engine's stop-at-send requirement. With the stop set, open risk is known, so
    `open_risk_unknown` never fires.
- **Frozen into the spec hash at signing (quant finding 6, adapted to the owner's sizing decision):**
  - per account: the lot setting (0.01), `daily_loss_limit_abs`, and equity and `min_lot_risk_cap` (recorded; no
    longer used by the mask);
  - GBPUSD for the £ conversion;
  - each arm's per-trade `max_loss`: **BXL15 £25, BXL1H £40, BXL4H £65**. `gate.py:864-866` caps the widest stop
    at max_loss, so BXL4H's must be ≥ about £58 (D_T $73).

  Feasibility (§A2) is computed from these frozen values, never from live equity.
- **Risk at 0.01 lot.** D_T × 1 oz is about **$24 / $44 / $73 (£19 / £35 / £58) a trade**. Under the fixed lot, the
  only limits are the per-trade `max_loss` above and the account's daily loss limit (icm-probe 220).
  - On a £1,000 real account with a £50 day: one BXL15 or BXL1H disaster loss fits. **One BXL4H disaster loss (about
    £58) does not**, so BXL4H would be refused there. This is stated plainly. Any change is the owner's.
- **Caps and kill (learning class, `learning-2026-11-02.md`):**
  - the account's lot setting (default 0.01), one unit, no adds;
  - at most 6 learning positions open on the account;
  - `loss_cap_gbp` 150 per arm (≤ 20 × the per-trade disaster risk);
  - end at since + 45 days;
  - read due at 300 admissible fills.
  - Kill early on any of: the loss cap is hit; 3 disaster-stop exits within 5 session days; a mean fill-minus-replay
    gap below −0.3 R over ≥ 50 fills (broken execution, not edge); the control stops recording.
  - **Never real money:** `role: learning` on a demo account, with `real_money()` refused at check time.
- **Expected volume (estimates; Stage A counts them):** 15m about 4-6 candidates a day, 1h about 1-1.5, 4h about 0.3.
  Fills are fewer because of the retest and max_open. Every candidate is still replay-labelled, so **the data is "every
  signal"** even when the fills are not.
- **Expected demo P&L: negative**, roughly the cost per trade (about £0.3-1 a trade at 0.01 lot), with variance up
  to the loss caps. They are data arms, and their fills are never promotion evidence.

## Stage B: learn which trades pay and why

### B1. Feature pool (97 columns, point in time, multi-TF) and selection to ≤ 40

Each candidate on T gets features from its own rung and the next three rungs up the ladder {15m, 1h, 4h, 1d, 1w}
(15m: 15m/1h/4h/1d; 1h: 1h/4h/1d/1w; 4h: 4h/1d/1w, then a constant). Columns are named k0..k3. Every higher-rung
value comes from that rung's last **closed** bar, joined with `asof_join` on `available_utc`.

| Group | Columns (n) | Source |
|---|---|---|
| A. Break geometry (k0) | box_height_atr, break_depth_h, body_frac, box_age_bars, box_touches, n_boxes_crossed, struct_stop_atr, room_next_box_atr, room_opp_box_atr, room_htf_box_atr (10) | `smc_replica` boxes |
| B. Money flow k0-k3 | mfi, mfi turning, min/max mfi t-4..t (k0-k3), roster mfi_ok (k0) (13) | `smc_replica` mfi; `box_break_close.py:69-82` |
| B'. MFI signals k0, k1 | the six `mfi_signals.COLUMNS` (12) | `goldbot/features/mfi_signals.py:29` |
| C. Structure k0-k3 | trend_swing signed with side, position and distance vs that rung's box, atr ratio (12) | `smc_replica.COLUMNS` (`:586`) |
| C'. Roster gates as flags | golden zone, trend not against, roster full rule (3) | `box_break_close.py:63-85` |
| D. Market base | the 37 frozen `self_retrain.FEATURES` | `goldbot/research/self_retrain.py:80-96` |
| E. Event | tier-1 calendar within ±2 h (1) | `calendar-v1` |
| F. Key zones (multi-TF by construction: 15m-1w swings, previous day/week/month high-low, $50/$100) | `key_levels.FEATURE_COLUMNS` re-signed to the side (distance in ATR and strength_pct of the nearest zone with and against the trade) (4); of the nearest zone ahead: TF span (top rank), touches (2); box edge within 0.25 ATR(1d) of a zone (confluence flag) (1); room to the next zone minus room to the next box, in ATR (1); the break candle crossed a zone with strength_pct ≥ 80 (1) (9) | `goldbot/features/key_levels.py:22,53-73`; asof `available_utc` |

- **Key-zone maturity:** zones are complete only after `MATURE_DAYS` 540 of history (`key_levels.py:68`), and
  strength_pct after 20 days, so group F is NaN before 2004-07. Learn_old rows before then train with F missing.
- **Exclusions:** COT and GLD (R-19, R-20).
- **Parity:** a column that fails Dukascopy-vs-broker parity at any T is NaN everywhere (`history_rows` C5).
- **Stability selection, inside each training fold only.** Draw 50 ISO-week-blocked half-subsamples. Keep a column
  that reaches the LightGBM-gain top 37 in ≥ 60 % of them, then fill to 37 by frequency. Drop the less frequent column
  of any pair with |ρ| > 0.9.
- **Inputs:** NN 37 + side + tf = 39; LightGBM 37 + side + tf + template id = 40. `check_feature_cap` raises above 40.

### B2. Level menu (finite; the stop is a learned output)

| Axis | Options |
|---|---|
| Entry | E1m market at the touch of the broken edge (base; the matching label for E1, §A1); EKm market at the touch of the nearest pullback key zone (§A1); E0 market at decision. The E1 and EK limit labels are descriptive only |
| Stop | S_box (broken box far side ± 0.1 ATR); S_swing (last confirmed swing pivot of T beyond the entry ± 0.1 ATR, closed bars only); S_atr k ∈ {1, 1.5, 2, 3}; S_bh k ∈ {1, 1.5} box heights beyond the broken edge; S_kz (beyond the nearest key zone behind the entry: that zone's far edge ± 0.1 ATR); S_D (the disaster stop D_T). Also S_none (no stop), history-only and descriptive, never served |
| Exit | X_next (next box of T, base); X_htf (next box of the next rung up); X_kz (nearest opposing key zone beyond the entry); X_kz80 (first zone in the trade direction with strength_pct ≥ 80, pre-registered X = 80; infeasible while strength_pct is None); X_2R (2 × the stop distance); X_run (break-even at +1 R, then trail one stop distance) |

- **180 servable templates** (3 entries × 10 stops × 6 exits) plus skip. This is up from 72 in rev 3 because of the
  key-zone options. The size is stated for K in §9 and §14 Q-G.
- **Feasibility** (label-free, masked): a stop must lie beyond the entry; X_next and X_htf need ≥ 1 R of room;
  decision-time cost must be ≤ 0.25 R; the binding feasibility at the fixed lot (§A2, limit set a) applies.
  - **Any template whose stop lies beyond D_T is infeasible for serving** (masked in training, decision and
    comparison).
  - The demo replay-vs-fill comparison replays the served template with D_T in force.
- **Unit: ATR_T.** The level-value head predicts net in ATR_T units, and the template argmax is taken in ATR_T. Own R
  (the template's stop distance from the fill) is reported next to it.

### B3. Models

- **Multi-task NN (primary), torch on the Mac CPU (`uv.lock:1589`):**
  - MLP 39→64→64 (GELU, dropout 0.2, weight decay 1e-3), about 12k parameters.
  - Heads:
    - **level-value head** v(e, s, x) = a_e + b_s + c_x + d_esx (L2 on d). These are the owner's entry, stop and
      target heads. Loss: masked Huber (δ 2 R) on the clipped labels.
    - **fill head** P(retest).
    - auxiliary **MAE/MFE** in ATR.
  - Adam lr 1e-3, batch 256, early stopping on a purged inner last-year block.
  - Decision: argmax over the feasible templates **in ATR_T units**; take iff the predicted net is > 0.
  - Serving: the mean of 5 seeds, exported as `.npz`, numpy inference.
- **LightGBM control:** geo-v1's form (300 trees, lr 0.03, 15 leaves, min_data_in_leaf 50) with the same decision
  rule. The NN must match it (P5).
- **Rule lists:** come from the combination read (§B7).
- **Seed-stability gate** (label-free, before any OOF outcome). Across 5 seeds, all three must hold:
  - Spearman of the best value ≥ 0.80;
  - chosen-template agreement ≥ 0.60;
  - kept-set Jaccard ≥ 0.50.

  On a failure the NN is UNSTABLE: its K stays booked, LightGBM is read alone, and the rules come from LightGBM.

### B4. Folds and leak suite

- **Folds:** expanding yearly OOF folds 2014, 2015, 2016, 2017, read once.
  - Training uses 2003-05 + 2010 up to the fold year, with label horizons before 2018 (`assert_sealed`).
  - Purge any training row whose entry window + hold crosses the fold start.
  - Embargo: 5 days (the 4h hold of 4 days plus 1).
- **Leak suite, binding before any OOF statistic:**
  - shuffle leg (labels permuted within T × feasibility; ±4 SE);
  - planted leg;
  - fold truncation (decisions bit-identical);
  - higher-rung `available_utc` shifted one bar;
  - fill leg: no fill at or before decision + delay, and none when the mid reaches L but the ask/bid does not;
  - **per-event prefix truncation:** for 500 seeded events per T, cut every 1m bar after decision_utc; features,
    higher-rung boxes, **key-zone levels**, S_swing, S_kz and the X_next / X_htf / X_kz / X_kz80 levels must be
    bit-identical;
  - upstream PIT tests as in geo-v1 (card :177-184), plus `tests/test_key_levels.py` (zone prefix stability).
  - **Key-zone prefix-truncation test, written failing first (quant rev 4 finding 5).** `tests/test_key_levels.py`
    has no per-decision test. For seeded decisions, truncate the bar history at decision_utc and rebuild the zone
    book. Every zone's price, edges, role, strength and strength_pct at decision must be bit-identical to the
    full-history book's. The test lands, failing, before the labeller is written.

### B5. Reading rule (fixed before any data)

Per candidate, at f = 1. V_model = the chosen template's **net in ATR_T**, or 0 if skipped. Every Δ is in ATR_T. Events are averaged per key.
**Clustering is by ISO week** (both sides), with a stationary bootstrap of 2,000 draws, a mean block of 20 sessions and
seed 20261215. The day-cluster bound is also computed, and **the wider of the two is used**.

**Verdict cells.** The verdict is per (learner, primary T): 2 × 3 = 6 cells, each read at a one-sided bound of
1 − 0.05/6 (Bonferroni). **The pooled 15m+1h+4h read is reported next to them and decides nothing.**

**Controls:**
- **C_best:** the best fixed template chosen on the training rows.
- **C_all:** E1m / S_D / X_next, the owner's take-all rule; reported.
- **C_rand:** random take at the model's keep share per T × year. C_rand draws the template from the model's own OOF
  chosen-template distribution per T × year.
- **C_perm:** the model's decisions permuted within T × side × feasibility class.
- **C_gbm.**

**Verdict per cell, in this order:**
1. **NOT_READY**: fewer than 400 OOF candidates, any OOF year below 60, coverage below 0.80, or the seed gate failed.
2. **HARMFUL**: keep share ≥ 0.05 and ub(kept net) < 0.
3. **ABSTAIN**: keep share < 0.05. This means "skip these breaks at this T"; it is not an edge.
4. **PASS**: every condition holds.
   - P1: lo(kept net per **filled** kept trade, own R) > 0. It stays a gate (quant ruling, rev 4).
   - P1b: **lo(kept net per filled kept trade, in ATR_T) > 0** (now a lower bound; quant finding 3).
   - P2: lo(Δ vs C_best), lo(Δ vs C_rand) and lo(Δ vs C_perm) are all > 0.
   - P3: **filled** kept n ≥ 150, and filled kept net > 0 in ≥ 3 of the 4 OOF years.

   Kept n, P1, P3 and the DSR use filled trades only. The per-candidate value (no-fill = 0) is reported alongside
   them. P2 stays per candidate.
   - P4: kept net at 1.5× cost > 0.
   - P5: NN − C_gbm ≥ −0.02 ATR_T per candidate.

   If the NN fails only P5 and LightGBM passes P1-P4, LightGBM is the winner for that T.
5. **NULL** otherwise.

**Also reported:**
- per T: n, keep share, the chosen entry/stop/exit mix (which stop the model learned), kept net in ATR_T, own R and
  **net $ per trade at 0.01 lot** (the money figure), and cost in R;
- DSR at the registry's K_eff, on filled kept trades. **No 1,500-event, 60-event or DSR promotion gate is claimed.**

**Power, stated now.** With a per-trade SD of about 1.2 R at a bound of 1 − 0.05/6, a +0.10 R kept edge needs about
1,000 kept trades. 15m can reach that; 1h is borderline; **4h is expected NOT_READY or "NULL (underpowered)"**
(about 100 candidates a year).

### B6. test_old and confirm (winner cells only; read-once keys `box_learn_v1/model` then `box_learn_v1/rules`)

- **test_old 2006-02..2009-12, binding:**
  - one-sided p ≤ 0.05 on kept net > 0 **and** on Δ vs C_rand > 0, ISO-week clustered;
  - kept n ≥ 150, else NOT_READY, with no second look.
- **confirm 2018-01..2025-09, a veto only:**
  - kept net > 0, Δ vs C_rand > 0, and kept net > 0 over 2021-22;
  - CONFIRM-SEEN, so it can veto but not prove.

### B7. Indicator-combination read ("which combination of indicators are profitable")

- **Discovery (learn only, inside training folds), per primary T:**
  - SHAP interaction values (LightGBM, `shap` TreeExplainer, free);
  - Friedman H on 2,000 sampled rows (NN);
  - a depth-≤ 3 surrogate tree on the NN's chosen action (LightGBM's if the NN is UNSTABLE), with thresholds snapped
    to training deciles.
  - A rule is (≤ 3 conditions, T, template). Example: "k1 MFI turned up from ≤ 20 AND k2 trend with side AND box
    height 1-2 ATR → E1, S_swing, X_htf".
- **Cap: 40 rules in total**, kept only if they appear in ≥ 2 of 4 folds and ≥ 3 of 5 seeds, ranked by training net R.
- **Confirmation:**
  - test_old: once, per T, net of §A2 costs, against a random take at the rule's matched rate (same T and template),
    with BH-FDR q 0.10 across the ≤ 40 rules;
  - then confirm: once, with BH-FDR q 0.10, needing ISO-week lo95 > 0 on net and on Δ vs random.
- **Labels:** a rule that passes both is **"confirmed (confirm-seen)"**. Everything else is **descriptive, not an
  edge**.
- **Owner table:** rule, T, template, n, net R, lo95, Δ vs random, stability (folds, seeds), status.
- A confirmed rule becomes a candidate arm only through its own card.

## Stage C: run

- **After a PASS (learn + test_old + confirm) for a T**, the model's take/skip and levels serve on demo for that T as
  `BXL<T>M` learning rows on icm-probe.
  - A shadow bootstrap comes first, then champion serving.
  - Split: 0.72 model, 0.20 C_best, 0.08 random template, with propensities logged.
  - Fail closed, RiskGate only, stops only ratchet, exits never gated.
  - The machinery is geo-v1 §10/§10a, but with its own jobs.
- **Learning loop:**
  - **Fine-tune and refit rows are `box_learn_label` path labels on every candidate, taken or not. Fills are used
    only for the fill-vs-label gap.**
  - a **nightly fine-tune** of the heads only (trunk frozen; ≥ 30 new closed rows; ≤ 20 epochs at lr 1e-4;
    demo:history 1:1 with a 30-day half-life; L2 move ≤ 20 %; PSI > 0.25 skips the night);
  - a **weekly refit** (Sunday, 5 seeds, frozen column set), promoted on the forward prequential read only;
  - kill and revert by the harm e-process plus clause 2, with thresholds from label-blind sims before the first send;
  - the fill-vs-label gap stated with every read;
  - the **weekly combination table** recomputed from demo outcomes, flagging any confirmed rule whose live net R falls
    below its confirm lo95;
  - the BXL take-all arms keep feeding paths.
  - **Futility:** no CHAMPION by 2027-03-31 closes the card.
- **"Then run live" with real money stays an owner decision.** It needs a demo forward PASS on fills first, then a
  separate real-money card at real K, the sealed holdout untouched, and **the owner's `unlock_live` and typed phrase**.
  It uses the same per-account lot setting (default 0.01). On a £1,000 account with a £50 day, BXL4H's disaster stop
  does not fit (§A4).

## 9. K, budget, spend and compute

| Item | Registry rows | Program K_eff |
|---|---|---|
| Stage A history build, A3 descriptive reads, seed gate, leak suite | 0 | 0 |
| Demo learning arms BXL15/1H/4H + controls BXLC15/1H/4H (learning class: one K row each) | 6 | +6 |
| Stage B models: 2 learners × 3 primary T (per-T verdict; pooled reported only) | 6 | +6 |
| Combination read | 1 | +40 (rules, BH-FDR) |
| Loop as a fixed procedure; any manual step or constant change +1 | 0 | 0 |
| **Total** | **13** | **+52** |

- **Budget:**
  - **All 13 rows are booked in 2026Q4 by 2026-12-31** under ADR 0073, by the evaluator after `check_budget` (RD
    condition 1: 60 of 3,500 left at 12-15, 47 after). A row not booked by then needs a new RD ruling.
  - 2026Q4 runs under the owner override of 3,500 (`config/settings.yaml:279`), with about 3,437 used as of the mirror
    to 11-30 (`prereg-amendment-2026-12-02-dp-v1-encoder-v3.md:280`).
  - The demo arm K rows are booked before their first fill.
- **retired_id R-15/R-20** goes on every row.
- **Menu (quant Q-G ruling):** K stays at 6 model cells. The 180-template menu is frozen; any menu change after a
  label is K +1.
- **Lot and brokers (quant Q-F ruling):**
  - The per-account lot replaces the masks. A lot change on served rows is a new spec (K +1).
  - The same arm ids on vantage-demo add 0 K because there is one config hash per arm and **icm-probe is declared
    binding in advance**. vantage-demo and the pooled read are reported only.
  - **Reading whichever broker passed is best-of-N and costs +1 K per broker.**
- **Retired-family exploration cap: note for RD and quant (2026-12-15).** This card exceeds RETIRED_EXPLORATION = 1
  (`goldbot/research/director.py:143`): 2026Q4's slot is used, and 2027Q1's belongs to H-53. It runs only as the
  owner-directive exception in §0. Running it under the new family name `box_learn_v1` must not bypass that cap.
  - **Correction (RD condition 2):** the guard does **not** read retired_id. `retired_quarter_trials`
    (`director.py:402`) matches the family name only, so `box_learn_v1` rows would pass it silently.
  - Therefore the evaluator books each row against a pending pre-registration of its exact config, with retired_id
    R-15/R-20 and this note on the row.
  - The 13 rows are reported as **over-cap retired trials** in the Friday report.
  - RD: research-director 2026-12-15 — SIGNED WITH CONDITIONS. Budget re-derived from the brain's registry of record (state/research_registry.jsonl, 7,024 rows, read-only, `quarter_trials` at 2026-12-15): 2026Q4 used 3,440 of 3,500, 60 left; the 13 rows fit (47 left after). 2026Q4 retired-family trials already 40 (pre-registered routes), so the Q4 slot is long spent and booking in Q4 does not touch 2027Q1: H-53 keeps its 2027Q1 slot, and no change to RETIRED_EXPLORATION is needed; this is a one-off, reasoned exception (owner directive 2026-12-15, owner rule 11-26), not a cap amendment. Conditions: (1) all 13 rows book in 2026Q4, by 2026-12-31; 2027Q1 cannot take them (20 - 8 reserved = 12 open, E-5 pre-registered-only), so any row not booked by then needs a new RD ruling; (2) correction: the guard does NOT read retired_id; `retired_quarter_trials` (director.py:402) matches the family name only, so `box_learn_v1` rows would bypass the cap silently. The evaluator books each row with a pending pre-registration of its exact config and records retired_id R-15/R-20 and this note on it, and the 13 are reported as over-cap retired trials in the Friday report; (3) the §0 closure clause binds: NULL/ABSTAIN/HARMFUL closes every bar-derived box model, no re-run (NOT_READY included, §10).
  - quant (§9 over-cap note), 2026-12-15: accepted as a one-time owner-directive exception to RETIRED_EXPLORATION = 1 for box-learn-v1 only. The code guard does not see these rows (director.py:402 matches the family name, not retired_id). They are booked by the evaluator against a pending pre-registration of their exact config, carry retired_id R-15/R-20, and are reported as over-cap retired trials. The constant is not raised. The exception closes by §10, NOT_READY included. No further bar-derived box-family exception.
  - Follow-up: backlog item "retired-family guard reads retired_id" (`docs/backlog.d/`).
- **Compute (Mac CPU, 0 spend; primary 15m/1h/4h plus context rungs):**

  | Step | Estimate |
  |---|---|
  | Replica and features | about 1 h |
  | Candidates: about 1,750 a year × about 19 years ≈ 33k | — |
  | Path labels for 180 templates + S_none (running-extreme first-hit, numba trail) | 30-45 min |
  | Stability selection (4 folds × 50 fits, 8 workers) | 20-30 min |
  | NN fits (25) | about 15 min |
  | SHAP / H | about 20 min |

  Total **about 2.5-3.5 h wall**. Secondary-T descriptive tables add about 1 h. Nightly fine-tunes on the brain take
  seconds.

## 10. Verdict consequences

| Verdict | Then |
|---|---|
| PASS for a T (learn + test_old + confirm) | Stage C serving for that T on demo; real money is owner-only |
| PASS on learn, fail later | NULL for that T; recorded as overfit to 2010-17 |
| No PASS on any primary T (NULL, ABSTAIN, HARMFUL or NOT_READY, in any mix) | **No PASS on any primary T, NOT_READY included, closes the exception.** Every bar-derived box model on 5m-1w is closed, with no further directive exception. The BXL arms stop at their end date and are not renewed |
| NOT_READY on a T (another T passed) | a data problem (data-engineer) for that T, not a verdict; no refit under this K |
| NN UNSTABLE | LightGBM is read alone; the rules come from LightGBM; an NN retry is a new spec (K +1) |

## 11. Known failed (not re-tested)

Never re-run as a filter on fixed geometry:
- R-15 (15m roster);
- H-80 R2 (box exits 15m-4h);
- H-99 (RB1H/RB4H vs random ladder);
- RB15 week;
- ML-M2 / R-20;
- geo-v1 (ABSTAIN);
- zoo-v1 and the sr-v4 filters;
- dp-v1 encoders (stability FAIL).

COT and GLD are excluded.

## 12. Owner-only decisions (flagged, none assumed)

- Real money: a demo forward PASS, a real-money card, `unlock_live` and the typed phrase.
- Changing the per-account lot setting (default 0.01) for box-learn-v1's served rows: the owner decides, after the
  demo forward pass. Any per-trade or adaptive sizing needs a new card.
- A budget raise, if `check_budget` refuses any of the 13 rows in 2026Q4.
- Raising RETIRED_EXPLORATION, if RD and quant do not sign the §9 note.
- Native pending orders in the engine are an architect decision, not the owner's.

## 12a. Reuse set (CTO removal plan)

| Piece | Reuse or new |
|---|---|
| Spec id | new `box-learn-v1`, family `box_learn_v1` (keys `/model`, `/rules`); its own spec_sha over a `BoxLearnSpec` dump + module bytes |
| Candidates | reuse `arm_rules_redbox.events` / `next_edge`, `smc_replica`; new `research/box_learn_candidates.py` (E1 entry, NO_RETEST) |
| Key levels | **KEEP** `goldbot/features/key_levels.py` (zones, strength_pct, role; PIT) and **KEEP** `goldbot/engine/key_zones.py` (live publisher). The removal waves must keep both; box-learn-v1 is now a consumer (entry EK, stop S_kz, exits X_kz/X_kz80, group F) |
| Features | reuse `self_retrain.FEATURES`, `mfi_signals`, `smc_replica` columns, `key_levels`; new `research/box_learn_features.py` (groups A-C', F, rung ladder). The 97 pool names are frozen in the spec; the 37 selected names go into every artifact |
| Rows | reuse `history_rows.py` (`assert_sealed`, parity C5) and `scripts/research/geo_history_rows.py` as the template; new `scripts/research/box_learn_rows.py` |
| Labeller | reuse the `rl_exits.fixed_template` conventions; new `research/box_learn_labels.py` (path index, stop menu, ask/bid fills, rollover swap) |
| Models | new `research/box_learn_nn.py`, `research/box_learn_v1.py` (gate, controls, ISO-week bounds, leak suite) |
| Loop and jobs | geo_loop/geo_store **patterns** only; `goldbot/ops/geo_jobs.py` is hard-wired to closed geo-v1 and is not reused. New `goldbot/ops/box_learn_jobs.py`: `box_learn_label` (daily, after the nightly labeller), `box_learn_finetune` (daily), `box_learn_refit` (Sunday), `box_learn_rules` (Sunday) |
| Demo rule and serve | new rule `box_level_break` (level_touch, bracket `bxl`) and `engine/box_learn_serve.py` on the geo_serve pattern |
| Bar source for refits and paths | broker M1 bars (`engine/broker_bars.py`). Dukascopy history is pinned in the booked rows file; the Dukascopy pull is failing on 503s, so no refit depends on a fresh pull |

## 13. Quant findings applied (rev 2, kept in rev 3)

| # | Finding | Where |
|---|---|---|
| 1 HIGH | R-20 exception verbatim; note on the R-20 row | §0, §10; `hypotheses.md` R-20 |
| 2 MED | minimum-lot mask; P1 own R + P1b ATR; clip ±10 R | §A2, §B5 |
| 3 LOW | combination read 1 row with K_eff +40; keys `/model` then `/rules`; rules from LightGBM if the NN is UNSTABLE | §B3, §B6, §9 |
| 4 MED | test_old p ≤ 0.05 on both, with an n floor; confirm veto incl. 2021-22; "confirmed (confirm-seen)" | §B6, §B7 |
| 5 MED | cost factors max(current, repin), frozen in the label hash; swap per rollover, Wednesday ×3; no second hurdle | §A2 |
| 6 MED | ISO-week clustering, mean block 20 sessions, the wider bound used | §B5 |
| 7 HIGH | budget text, retired_id, over-cap note (RD/quant pending) | §9 |
| 8 HIGH | path-only labels; per-event prefix truncation; ask/bid fills; DSR reported, no gate claimed | §A1, §A2, §B4, §B5 |

## 14. Rev 3 questions and the quant rulings (2026-12-15)

**Rulings:**
- **Q-A accepted** on condition of finding 6: the verdict binds on the frozen demo mask; the £1,000 mask is reported
  per cell and binds any real-money card. **Superseded in rev 4 by the owner's sizing decision:** the masks become
  feasibility at the fixed lot (per-arm `max_loss` and daily loss limit, §A2), with (a) demo binding and (b) £1,000
  reported. Quant to re-verify (Q-F).
- **Q-B and Q-C accepted.**
- **Q-D accepted**, with finding 7.
- **Q-E accepted at K 0**, provided §B1, §B2 and §B5 are frozen by commit sha before A3 runs, and A3 reads only
  2010-17.

**The rev 3 questions, as asked:**

- **Q-A, which minimum-lot mask binds:**
  - The £1,000 mask (finding 2) leaves at most 0.35 ATR at 4h, so nearly every 4h template and most 1h ones are
    masked. That contradicts the owner's no-tight-stop direction.
  - **Recommendation:** the verdict binds on the icm-probe demo mask, because this card serves demo only. The £1,000
    mask is reported per cell and binds any later real-money card.
- **Q-B, verdict cells:** K for the models moved from 2 pooled to 6 per (learner, T), at Bonferroni 0.05/6, because
  the owner wants each of 15m/1h/4h read separately and serving is per T.
- **Q-C, demo learning K:** the 6 BXL/BXLC rows are booked as learning-class K rows, so K_eff is +52 in total.
- **Q-D, the E1 base entry:** no-retest events are labelled 0 R. E0 is labelled on every event, so the retest
  selection effect is measured, not assumed.
- **Q-E, the A3 descriptive reads:** next-box hit rate and MAE on learn 2010-17 are read before the fit, at K 0, on
  condition that the menu and rule stay frozen.

**New in rev 4, for the quant (Q-G):** the menu grows from 72 to 180 templates. The model K stays at 6 cells: the
template choice is learned in-fold and judged out of fold against C_best (chosen from all 180 on training rows),
C_rand and C_perm. The combination-rule cap stays at 40. Is that honest, or should the menu size enter K_eff?

**New in rev 4, for the quant (Q-F):**
- Does the owner's fixed per-account lot correctly replace the minimum-lot masks with per-trade `max_loss` plus the
  daily loss limit?
- Does running the same arm ids on vantage-demo add no K (one config hash), with evidence keyed (broker, arm)?

## 16. Rev 5 change list (quant rev 4 findings; freeze)

| # | Finding | Applied |
|---|---|---|
| 1 | V_model and every Δ in ATR_T; P5 margin −0.02 ATR_T; P1 (own R) stays a gate | §B5 |
| 2 | §9 quant signature replaced verbatim; backlog item "retired-family guard reads retired_id" | §9; `docs/backlog.d/` |
| 3 | "(NOT_READY included, §10)" appended to RD condition 3 | §9 |
| 4 | C_rand template from the model's OOF chosen-template distribution per T × year | §B5 |
| 5 | failing-first key-zone prefix-truncation test | §B4 |
| 6 | C_all = E1m / S_D / X_next | §B5 |
| 7 | Q-G: K 6 model cells; menu frozen; menu change after a label K +1 | §9 |
| 8 | Q-F: the lot replaces the masks; lot change on served rows K +1; icm-probe binding, pool reported; best-of-N broker +1 K per broker | §9, §A4 |

## 15. Rev 4 change list (quant rev 3 findings)

| # | Finding | Applied |
|---|---|---|
| 1 HIGH | no PASS on any primary T, NOT_READY included, closes the exception | §0, §10 |
| 2 HIGH | fine-tune and refit rows are path labels on every candidate; fills only for the gap | Stage C |
| 3 MED | argmax in ATR_T; P1b a lower bound; own R reported | §B2, §B3, §B5 |
| 4 MED | 1 tick through L; E1m touch-market label; E1m − E1 gap | §A1, §B2 |
| 5 MED | stop beyond D_T infeasible for serving; replay-vs-fill with D_T | §B2 |
| 6 MED | equity, min_lot_risk_cap, max_loss frozen in the spec hash; BXL4H £65 ≥ £58 | §A2, §A4 |
| 7 LOW | kept n, P1, P3, DSR on fills; per-candidate value alongside | §B5 |
| 8 LOW | embargo 5 days | §B4 |
| 9 LOW | Stage 0 descriptive, decides nothing | §0 |
| Owner key levels | entry EK/EKm, stop S_kz, exits X_kz and X_kz80 (X = 80); group F (9 columns, pool 97); maturity rule; prefix leg covers zone levels; key_levels.py and key_zones.py KEEP; menu 180 | §A1, §B1, §B2, §B4, §9, §12a, §14 Q-G |
| Owner sizing | per-account lot setting, default 0.01, no adaptive sizing; lot recorded on every candidate and fill; labels in $/oz, ATR and R; feasibility = max_loss + daily limit; net $ at 0.01 lot reported; arms on icm-probe and vantage-demo | §0, §A2, §A4, §B5, Stage C, §12, §14 |
| RD 2 | guard matches the family name only; evaluator books against a pending prereg; over-cap report; all 13 in 2026Q4 by 12-31 | §9 |

## References

- In-house: the cards and reads cited inline.
- Waudby-Smith and Ramdas (2024), *JRSS-B* 86(1): method only (the kill e-process).
- No external literature is cited for a box-break edge in gold net of costs. None is known to the team. The SoA
  survey (R-09) found no peer-reviewed support for chart-level rules net of costs.

## Signatures

- quant-reviewer:
  - rev 1: SIGN WITH CHANGES (findings 1-8, applied in rev 2 and kept);
  - rev 3: SIGN WITH CHANGES (findings 1-9, applied in rev 4);
  - rev 4: SIGN WITH CHANGES (findings 1-8, applied in rev 5);
  - rev 5: frozen.
- RD (§9 over-cap note): signed with conditions at 8716ef94 (§9).
- quant (§9 over-cap note): signed 2026-12-15 (§9).

## Card errata rev 5a (2026-12-15, quant-ruled, label-blind, K-neutral)

Errata only. The frozen body (rev 5, `4e7a32611b26ca7b575e5abe8dffd93b03d615b4`) is unchanged. These rulings were
made before any label exists; they change no menu, gate, control, floor or K.

1. **Group D.** "Group D = `self_retrain.FEATURES` less `history_rows.STRUCTURAL_NAN` (d1_atr_ratio_14_100, d1_rv_ratio): the 37 columns of `history_rows.INPUTS_38`, signed as `self_retrain.design`, names listed in POOL."
   - Count note (checked 2026-12-15): `len(self_retrain.FEATURES)` is 39 and `len(history_rows.INPUTS_38)` is 38
     (37 features + side).
   - So the body's "the 37 frozen `self_retrain.FEATURES`" (§B1) means 39 less the 2 structural-NaN columns.
   - The pool stays at 97.
2. **Missing rungs.** "A missing rung is NaN. LightGBM uses native NaN handling. The NN imputes the training-fold mean, and tf is the missing flag (missingness is fully determined by tf). |ρ| is computed on rows where both columns are non-missing."
   - This replaces the body's "imputed with a constant" (§B1).
3. **Group E.** "Group E is NaN before 2010. The test_old read binds on the model as fitted, with E missing. This is stated next to the verdict."
4. **Parity.** "C5 is run on the box-learn pool per T. Structural NaN is not a parity failure."
   - The body's parity rule stands: a D column failing at any T is NaN everywhere.
5. **Zero-height boxes.** "break_depth_h is NaN when the box height is 0. S_box and S_bh are infeasible on those rows."
6. **Serving.** "Serving computes k0 from minutes as known at decision_utc."
   - A **planted-correction test** must land before Stage C. A minute revised after decision_utc (a broker M1 correction
     planted in the store) must leave the served k0 features and the decision bit-identical to those computed from
     the minutes as known at decision_utc.
7. **Accepted feature readings** (as implemented in `goldbot/research/box_learn_features.py` at 9814a35a, branch
   `research/box-learn-features`):
   - body_frac signed by side;
   - box_age and box_touches over closed bars to t;
   - room_opp excludes the broken box;
   - mfi_turn unsigned;
   - mfi_minmax5: min for a long, max for a short;
   - box_pos: one signed column;
   - atr_ratio = ATR14 / ATR100;
   - group F: the with/against mapping and the confluence rule as in that file.
8. **Candidate volume.**
   - The feature lane measured about 836 candidates a month (March 2012) against the card's estimate (§A4, §9).
   - This is pending reconciliation against `arm_rules_redbox.events`. If it matches, the gap is an estimate error
     only, and the floors, DSR, embargo and gates are unchanged.
   - Any other outcome returns to the quant before the first label.
9. **Pool frozen definition: to be pinned before the first label.**
   - Module: `goldbot/research/box_learn_features.py`, object `POOL`.
   - **Pinned 2026-12-15:** `goldbot/research/box_learn_features.py` object `POOL`, commit **31347226** (branch
     `research/box-learn-features`), file sha256
     **e44f3187904023833c9be844d63335be505e1e4c07dae64b999c7086bf9483ab**. Re-verified with
     `git show 31347226:goldbot/research/box_learn_features.py | shasum -a 256`.
   - The first label refuses to run unless the file it imports hashes to this value.

### Rev 5a label errata (2026-12-15, quant-ruled, label-blind, K-neutral)

10. **Half spread and tick.** "h = half the quoted-spread component of the W2 cost of record, frozen in the label hash and scaled by the session factor of the fill minute. The tick is 0.01. Slippage stays in the round trip."
11. **Secondary timeframes.** "5m, 2h, 1d and 1w give candidates and context only. They have no labels. 1w gives 0 candidates (its boxes need 313 weekly bars), stated as a fact."
12. **Session costs.** "Half the round trip is charged at the entry session's factor and half at the exit session's factor. h follows item 1."
    - "Item 1" here means item 10 above, the half-spread rule.
13. **Hold, purge and embargo.**
    - The hold is counted from the fill bar.
    - Purge = entry window + hold.
    - The 5-day embargo covers the longest case: a 16 h entry window (4 × 4h) plus the 96 h 4h hold.
14. **Levels.**
    - X_kz and X_kz80 target the zone's near edge.
    - S_swing pivots are confirmed on closed bars before the decision; the per-event prefix test covers them.
    - A missing level is NA, and the template is infeasible.
    - A target touched on the fill bar is ignored.
15. **Loss.** "The level-value head is trained on unclipped ATR_T labels with Huber δ = 1.0 ATR_T."
    - This replaces the body's "masked Huber (δ 2 R) on the clipped labels" (§B3).
    - Scope (quant, confirmed): "The level head trains on unclipped ATR_T labels with Huber δ = 1.0 ATR_T (Huber bounds outlier influence), so the rev-2 finding 2 clip no longer applies to the level head; the ±10 R clip applies only to own-R quantities (P1, own-R reporting, the kill e-process), and every ATR_T read (P1b, P2, the argmax) uses unclipped ATR_T."
16. **test_old boundary.**
    - 2008-09 bars are allowed as warm-up state.
    - "test_old events whose label horizon crosses 2010-01-01 are dropped."
17. **GBPUSD.** "GBPUSD = the broker's GBPUSD daily close of 2026-12-14, the last before signing. Its value and source are written into the spec hash."
18. **Candidate volume (amends item 8): the reconciliation binds before the freeze.**
    - The labels lane measured 2012 at 15m 7,816 (about 30 a day), 1h 1,939 and 4h 499. That puts the fit windows at
      about 110k events, against the card's estimate of about 33k (§9).
    - The freeze of the label spec waits on the reconciliation against `arm_rules_redbox.events`.
    - If the counts match, the card's volume figures and its compute estimate (§9) are an estimate error only, and the
      floors, DSR, embargo and gates are unchanged.
19. **Item 18 reconciled (2026-12-15).**
    - **Finding.** The feature lane's March 2012 count matches `arm_rules_redbox.events` exactly: 836 = 637 at 15m,
      159 at 1h and 40 at 4h. This is an estimate error in the card, not a candidate bug.
    - **Why the RBR arm path shows 278 / 115 / 40.** It adds filters that the card's event does not have: it drops
      structural stops under $1 (329 at 15m), events with no next box (26) and the common filters.
    - **Unchanged:** the floors, DSR, embargo and gates.
    - **The card's figures, restated (they replace §A4's expected volume, §9's compute and §B5's power note; the
      frozen body is not edited):**
      - **Volume.** 2012: 15m 7,816 (about 30 a day), 1h 1,939 (about 7.5), 4h 499 (about 2). The fit windows
        (2003-05 + 2010-17) hold about 110k events, not about 33k. Demo fills are still bounded by max_open, the retest
        and the loss caps. Every candidate is replay-labelled.
      - **Compute.** About 5-7 h of Mac wall time for the history build, labels for 180 templates, stability selection,
        25 NN fits and SHAP. Zero spend.
      - **Power.** At a bound of 1 − 0.05/6 with a per-trade SD of about 1.2, a +0.10 kept edge needs about 1,000
        filled kept trades. The OOF years 2014-17 hold about 30k (15m), 7.5k (1h) and 2k (4h) candidates. All three
        clear the 400-candidate and 60-per-year floors. 4h reaches 1,000 kept only at a keep-times-fill share of
        about 0.5 or more, so a 4h NULL is still read as "NULL (underpowered)" when it falls short.

## Card errata rev 5b (2026-12-15, quant-ruled, label-blind, K-neutral)

20. **C5 outcome: all 37 group D columns are NaN at every T.** D is masked because 4h parity was untestable at
    n < 30, not because disagreement was shown. The ruling:
    - **No row floor waiver.** `history_rows.parity_stats` fails closed at the n floor ("anything not shown to agree
      fails"). Body line 266 applies a failure at any T to every T, and erratum 4 judges per T.
    - **No warm-up from the holdout.** Warming up from holdout bars is refused (lines 27 and 92). The 2008-09
      allowance covers test_old only.
    - **The sources.** The ruled feeds are one continuous source per broker: icm-demo and vantage-demo, from the Mac
      broker_m1 captures of 2026-10-01 to 2026-11-25. They are not stitched together.
    - **What the models get.** Their inputs are chosen from the remaining 60 pool columns: groups A, B, C, E, F and
      the rest. The ≤40 cap and fold-internal selection are unchanged.
    - **Putting D back.** Restoring D needs a new card revision under §9's K rules, once broker history is long
      enough.
21. **Infeasible stops.** Where S_box or S_bh is infeasible on a row (box height 0, which is 50-57% of events and
    stated with the verdict), the stop is left out for that row. It is never chosen there and never scored as a loss
    or as zero.
22. **`tsmom_score` at 4h is structural NaN.** It stays a pooled column; no column is dropped for its NaN share.

## Card errata rev 5c (2026-12-16, outcome-blind: no BXL/BXLC fill or twin row exists; K-neutral)

The first demo read of the take-all arms (§A4). The body and `learning-2026-11-02.md` §Stops already fix the read at
300 admissible fills, the end at since + 45 days, the dedicated control, the net-R comparison "on the same risk day x
session x side" and the kills. This erratum adds what they leave open. It changes no arm, cap, kill, gate or K.

23. **Metric, per T, icm-probe binding (vantage-demo and pooled reported only):**
    - **£ net**: broker-reconciled GBP P&L of admissible fills at the account lot (0.01), per fill and in total, with
      its 95 % interval; and net R in own R (R = D_T at decision);
    - censored fills counted apart, never in the mean; an unreadable fill counts as a loss at D_T plus its round trip.
24. **Comparison with the twin (BXL<T> vs BXLC<T>), three contrasts, each with its 95 % interval:**
    - **Edge (primary):** the arm's own replay label minus the twin's replay label, matched on risk day x session x
      side, in R and £ at 0.01 lot. Like is compared with like (replay vs replay, one cost function).
    - **£ vs twin (reported):** arm broker £ net minus twin replay £ net per matched cell.
    - **Execution:** arm fill minus its own replay label (the §A4 kill quantity).
    - **Interval:** arm and twin resampled **jointly by day** (one draw takes both legs of a day), 2,000 draws, seed
      20261215; the ISO-week bound is also computed and **the wider is used** (as §B5).
25. **Read date and n.** The read is due at the earlier of 300 admissible fills and the arm's `until` (since + 45
    days; 2027-02-04 if since is 2026-12-21). Interim reads (the daily gap, ADR 0125 §7) are descriptive and decide
    only the existing kills. A T with < 30 admissible fills at the due date is reported "NOT_READY".
26. **MDE, stated before the first fill.** No icm-probe box-break fills are available read-only in local data (local
    aux.db snapshots end before RB15/RBR15 traded), so the read uses an **assumed** per-trade sd of 1.2 R (§B5,
    erratum 19) and a day sd of 1.25 R (2026-12-16 scorecard, GD-1 twin). MDE (two-sided 0.05, power 0.80) =
    2.80 x sd / sqrt(n), sd of the paired contrast = sqrt(2) x 1.2 = 1.70 R:

    | n admissible fills | arm net vs 0 | arm vs twin | £ vs twin at 15m / 1h / 4h (R = £19 / £35 / £58) |
    |---|---|---|---|
    | 30 | 0.61 R | 0.87 R | £16 / £30 / £50 |
    | 100 | 0.34 R | 0.48 R | £9 / £17 / £28 |
    | 300 | 0.19 R | 0.27 R | £5.2 / £9.6 / £16 |

    The day-cluster MDE at 32 trading days is about 0.62 R; the wider applies. The read **recomputes the MDE with the
    realised sd** and states both. A +0.10 R edge needs about 2,260 matched fills, so every edge contrast here is
    expected **"NULL (underpowered)"**; that is never read as no edge, and a positive point estimate is never edge
    evidence (fills are never promotion evidence, §A4).
27. **Cost of record, pinned.** Arm £ is broker-realised (no model). Every replay leg (arm label, twin) is costed by
    the label spec's frozen cost (§A2, erratum 10: W2 cost of record x session factor, Asia 1.25 / London 1.65 /
    New York 2.5, or COST-DEFAULT-REPIN's if published before the first label). The read names that label hash and
    its cor version id with sha256; the latest at this erratum is `cor-2026-12-02.1`
    (`config/cost_of_record_cor-2026-12-02.1.yaml`, sha256
    63a13157090185674ae3eece6fb6bb9460ee5ed511ff0007a8ac3b7e3cc02c19). A version published after the first BXL fill
    is reported as a sensitivity only, with the 1.5x stress; it never decides the read.
28. **Kills: unchanged** (§A4 and ADR 0125 §7): £150 loss cap; 3 disaster-stop exits in 5 session days; fill-minus-
    replay mean below -0.3 R over >= 50 fills; the control stops recording. The read adds none.

## Card errata rev 5e (2026-12-17, quant-ruled, outcome-blind, K-neutral)

34. **The learn read of 2026-12-16 stopped at the leak suite.** The read key 6fc9a51d… was booked at 08:54 UTC. The
    per-event prefix leg (§B4) failed in all 6 window x T cells, so no model was fitted and no OOF outcome, model
    statistic or verdict was computed or seen. The log shows only the fill leg's counts of filled entries.
35. **Cause: the test harness, not the data.** When a break bar's last minute has no quote, no minute is visible at
    the bar's close, so the rebuild from cut minutes could not tell that the bar was over and returned no row. This is
    32-35 % of learn_old candidates and 1-3 % of learn candidates. The rebuild now receives decision_utc as its clock
    (`as_of`). The clock decides only whether the decision bar is complete; every compared value still comes from
    minutes visible at or before decision_utc. The engine also closes bars by clock.
36. **The prefix leg covers the features too.** On the same 500 seeded events per T (seed 20261215), the pool columns
    not masked by item 20 are rebuilt from the cut minutes and must be bit-identical to the stored feature rows, with
    every decision-time candidate column. Pass = every event and column in all 6 cells. Any miss stops the read.
37. **One resume, same key.** The read resumes once under key 6fc9a51d…, with the spec, code files, events, labels and
    C5 mask unchanged. The data legs run before the resume is booked; a failure there does not spend it. The sha256 of
    every input file is written in the ledger row. After the resume is booked there is no further run: a crash with
    no saved verdict, or a failed model leak leg, is NOT_READY for every T and §10 applies.
38. **Bars with missing final minutes stay in.** A missing final minute may be a quiet market or a feed hole; the
    history cannot tell them apart. No row is dropped. The read reports, per T, the share of OOF candidates with no
    minute at the close and with >= 15 minutes missing; this is descriptive and decides nothing.
39. **Unchanged:** menu, folds, controls, gates, floors, reading rule (§B5), K. The read's artifact still names errata
    45c77e76, because that constant is inside the hashed code. Harness commit: 0ee55345.

## Card errata rev 5d (2026-12-17, outcome-blind and label-blind: no BXL/BXLC row exists; K-neutral)

Quant review of the DR carrier, F1, F4, F6, F7 and F9. It fixes the population, dates, label rule and reporting of the
first demo read before the first row. It changes no arm, cap, kill, gate, K or hash. Amended in place 2026-12-17 after
the quant re-review (M3: items 29, 31, 40 and 41), still before any row. Numbers 34-39 are used by erratum 5e on the
branch research/box-learn-model, so the two new items are 40 and 41.

29. **Population of the edge contrast (item 24).** All **touched** candidates of both legs, whether taken or refused by
    a cap, `max_open`, the per-trade `max_loss` or any other entry refusal (02:00-07:00 UTC, HAR, news, calendar,
    spread, gate). The twin passes none of these: it never reaches the send step, so its touches are never filtered
    there, and comparing the arm's fills with all twin touches would be a filtered sample against an unfiltered one. The
    02:00-07:00 window alone covers 18% / 17% / 14% of breaks (15m / 1h / 4h). State each refusal's share per T. Those
    windows stay judged at the break's close, as pre-registered. Judging at the touch would change 0.9% / 1.9% / 8.7% of
    cases (15m / 1h / 4h).
    - **Primary: the per-break mean.** Every armed break counts once: a touched one at its replay label, one with no
      retest (`no_retest`) at 0 R, and one whose quote was already at or past the next box (`target_passed`) at 0 R.
      A level armed when the engine stopped (`lost_on_restart`) has an unknown outcome: it is kept, quarantined, never
      labelled and in neither mean.
    - **Secondary: the per-fill mean**, over touched candidates that became a trade in the replay. The `no_retest` and
      `target_passed` counts are stated per leg and T beside both means.
30. **Dates (replaces item 25's "2027-02-04 if since is 2026-12-21").** The end is the hashed `end_utc`,
    2027-02-02T22:00Z, whatever the start. `since` is the day of the first recorded row. A window shorter than 45 days is
    accepted; `end_utc` is never moved to restore it, because that would change the hash and need a new K row.
31. **Label rule.** The demo rows carry the label rule **`touch-anchor-1`** (`label_rule`, aux migration 61;
    `exploration_data.LEVEL_LABEL_RULE`) on both replays, r1 and r2. A candidate is decided at its break's close and
    replayed from the open of the minute after its touch bar's close. The hold counts from that touch, the target is the
    next box's edge as a price, and `no_retest` and `target_passed` are 0 R at no cost. Any change to the entry, the hold
    or these two rules is a new label rule name, never a rewrite. The read names this rule beside item 27's label hash
    and cost version. Binding net R = mid_r - [0.575 bp x P x (f_entry + f_exit)/2 + 1.75 bp x P if the barrier is stop +
    paid swap per rollover] / stop_dist. P is the r2 entry price, f the session factor of the entry and exit minute, and
    0 for a no-entry row. Constants are label hash
    cc164fad3cbfa8d3569233c361f6b091a0fc46cd1866712a3a694eec4745e39c. r2's own cost, cor-2026-12-02.1 and 1.5x stress are
    sensitivities.
32. **`snapshot_ref`.** The nightly snapshot of the 97-column pool (§A4 table, row 3) is **deferred**. `snapshot_ref` is
    a key (the T, the break's close, the level, the target and D_T), not a stored snapshot. Stage B rebuilds every feature
    as-of `available_utc` <= `decision_utc`. A truncation test on that rebuild (appending later bars changes no past row)
    must pass **before Stage B reads any demo row**.
33. **Reported with every read, interim ones included:**
    - the DISASTER_TOO_WIDE share per T (the engine's `arm_cap` refusal: D_T x lot above the arm's `max_loss`), because
      these refusals leave volatile days out of the fills;
    - ARMED breaks with no outcome (`lost_on_restart` rows, and any with no row at all), per leg and T.
      Above 2 % is investigated before the read is used.

40. **Stage A and `target_passed`.** Stage A X_next re-picks the next edge from the entry, so it has no target_passed.
    Shares are 0.8 / 0.2 / 0.1% of filled E1m (2010-17). Any history-vs-demo comparison states this. The labels are not
    rebuilt. A fill whose replay is target_passed is left out of the Execution mean and counted.
41. **Lifecycle retirement.** The arm_lifecycle 'worse than twin' retirement is an existing kill-only rule and applies;
    it is not this read.

## Card errata rev 5f (2026-12-21, research-director, quant condition of 2026-12-18; outcome-blind: 0 BXL/BXLC rows labelled, no Stage B outcome computed; K-neutral)

Numbers 34-39 are used by erratum 5e on the branch research/box-learn-model and 40-41 by 5d above, so this item is 42.
It changes no arm, cap, kill, gate, K or hash.

42. **The SwapSpec of record, pinned beside label hash cc164fad.** §A2's "swap per actual rollover crossed, with
    Wednesday x3" and item 31's "paid swap per rollover" are charged with these values, written here by value. They are
    never read from a settings default at run time:
    - (a) **History labels (Stage A/B, `box_learn_labels`):** `SwapSpec(long_usd_per_lot=-60.0, short_usd_per_lot=0.0,
      triple_weekday=2, server_tz="Europe/Athens", contract_oz=100.0, ref_price_usd=3900.0, seven_night=False)`, equal
      to `SwapSpec.research_shipped()` at main 6e7ff729 and harness 0ee55345. The rate scales with the trade's own price.
    - (b) **Demo replay legs, arm and twin alike (item 24 Edge and £-vs-twin, `box_learn_net.binding_net_r`):** the same
      values with `ref_price_usd=None` (fixed dollars, priced today), equal to `SwapSpec.shipped()`. One spec serves both
      legs. `None` (no swap) is never binding. The broker-measured rate in force at decision_utc is reported as a
      sensitivity. If its paid side exceeds (b) on either side, the stricter of the two decides any PASS.
    - (c) The engine's fill-minus-replay kill (`data_arm_kills`) keeps the engine's spec, flagged `swap_unknown`. That
      is a kill, not this read.
    - (d) Before the read is booked, the Stage B read checks that the effective spec equals (a)/(b) field by field. It
      refuses on any difference. Any change is a new label hash and a quant signature, never a rewrite.

Items 43 and 44 were added the same day after the quant-reviewer signed item 42 (quant ruling 2026-12-21, outcome-blind:
the official read ledger holds one `started` row for key 6fc9a51d and no `done`). Item 42 (d) is implemented only in
`scripts/research/box_learn_stage_b.py` before `record_read_once` (never in a CODE_FILES file, which would change the
read key): `LabelSpec().label_hash()` equals both Stage A manifests' label hash and the literal cc164fad, and
`LabelSpec().swap` equals (a) field by field, or the read refuses; failing-first test in `tests/test_box_learn_stage_b.py`.

43. **Swap-fragile check (report-only, decides nothing).** Known bias of (a): it is price-scaled only, so longs in
    2010-17 are charged about twice the real carry (conservative, up to about 0.1 R on 4h held to the time exit) and
    shorts are charged 0 (anti-conservative, about 0.005 R a night, up to about 0.03 R on 4h). Before the read is
    booked, the evaluator fixes this check: for every PASS cell it recomputes the kept-set mean with shorts paying
    -20 USD/lot at ref 3900, using `nights` from labels.parquet. A PASS that fails it is labelled "swap-fragile" in the
    report. The verdict, K and the pass rule are unchanged.
44. **Prefix-leg evidence from the legs ledger (G0 `--legs-from`).** The prefix-leg evidence of item 36 may come from
    the legs ledger of commit 06f43e1b under L1-L7 of the quant ruling of 2026-12-21; read key, K, §B5 and §10
    unchanged. In short: the diff from 06f43e1b touches only the Stage B script, its test and docs, CODE_FILES are
    byte-identical and the read recomputes key 6fc9a51d (L1); the ledger's commit is an ancestor of the read commit and
    the prefix functions are AST-identical at both (L2); the ledger's run matches commit, n 500 and seed 20261215, and
    its inputs hash is recomputed, else the read refuses before booking with no fallback (L3); missing events are
    computed at the read and completeness is judged under the read-time C5 mask (L4); the hashes of the C5 result, every
    bars file, the calendar and legs-passed.json go into the booking ref (L5); the fill leg and upstream PIT tests
    still run inside the read (L6); no legs process runs at the read (L7). It applies only once the quant re-signs the
    built change as harness-only before the booking (tests first, L8); otherwise the remaining legs rerun in full.

45. **Stage B stopped before any read (2026-12-24, quant-ruled, outcome-blind).** The resume booked 2026-12-24 07:18
    UTC under key 6fc9a51d stopped in the shuffle leg (torch missing from the environment) before any fit or statistic
    on unpermuted labels. By item 37 the verdict is **NOT_READY for 15m, 1h and 4h: execution failure, not read**.
    There is no further run under this card, for `/model` or `/rules`. Trials 3474-3480 stay counted. test_old and
    confirm were not opened. The closure in §0, §9 and §10 ("closes every bar-derived box model, no further directive
    exception") is superseded, from this date forward only, by the owner's directive of 2026-12-24 and
    `ruling-2026-12-24-box-learn-rounds.md`. Continuation is only under the new card box-learn-v2 with its own K.
