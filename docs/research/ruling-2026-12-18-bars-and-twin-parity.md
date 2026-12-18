# Quant ruling 2026-12-18: research bars after 2026-12-01 (DUKASCOPY-S3-SOURCE) and twin parity for the BXL contrast (TWIN-PARITY)

Status: **signed by the quant-reviewer, 2026-12-18.** Read-only review of origin/main c96e22fd (#648). This ruling books
no K, changes no arm, cap, kill, gate, label hash, cost pin or hash, and takes no owner-only decision (no spend, no
sizing, no risk limit). It is recorded **before the first BXL/BXLC row exists** (rows start replay_only on icm-probe
from 2026-12-19, gold opens Sun 2026-12-20 22:00 UTC), so every check below is pre-data. The checks are outcome-blind:
none of them prints a BXL or BXLC label value.

Inputs: ADR 0118 and its 2026-12-09 amendment; ADR 0125 (sections 3, 4, 5, 7); card
`docs/research/prereg-2026-12-15-box-learn-v1.md` (sections A1, A2, A4, 12a; errata 5b items 20, 5c items 24-27,
5d items 29-33, 40-41); ruling `docs/research/ruling-2026-12-16-bxl-evidence.md`;
`docs/research/prereg-amendment-2026-12-07-rbr15-control-erratum.md` (the P1-P5 origin); `config/findings.yaml`;
`config/data/sufficiency.yaml` D-1; the code cited by file:line below.

---

## Ruling A: DUKASCOPY-S3-SOURCE (research bars end 2026-12-01)

### A1. Who actually needs research bars after 2026-12-01, before 2027-01-15

| Consumer | Bars it reads | Needs Dukascopy after 2026-12-01? | Evidence |
|---|---|---|---|
| box-learn-v1 Stage A labels and Stage B fits (learn_old 2003-05, learn 2010-17, test_old 2006-02..2009, confirm 2018-01..2025-09) | Dukascopy history, all windows ending 2025-09-30; holdout 2025-10..2026-09 refused | **No.** Every window ends before the gap; the 2026 rows are holdout | card lines 91-92, 27 |
| box-learn-v1 refits and serving paths | broker M1 (`engine/broker_bars.py`) | **No** | card section 12a, line 526 |
| BXL/BXLC decision bars (box, break, D_T = k x ATR14) | the engine's broker bars (`ctx.mid`) | **No** | `goldbot/research/arm_rules_box_level.py:109-121` |
| BXL/BXLC replay labels r1 and r2 (touch-anchor-1) | the account's own broker minutes (`account_bars_1m`: bars_1m_live / bars_1m_broker), never `bars_1m` alone | **No** | `goldbot/ops/jobs.py:643-652` |
| Binding cost of the BXL read and Stage 0 | v2 fill-basis `cor-2026-12-02.1` (fills and quotes, no research bars) and the label-hash constants cc164fad... | **No** | card errata 27, 31; `config/cost_of_record_cor-2026-12-02.1.yaml:6-8` |
| v2 cost refresh (health `costs:of_record`) | fills in `exploration_trades`, no bars | **No bars needed, but no fills either**: P9 cut entries 2026-12-14 and the BXL rows are replay_only, so a v2 refresh has no population until BXL orders (O4) | `config/cost_of_record.yaml:8`, ADR 0125 section 7 |
| v3 fill-to-research-bar refresh (health `costs:refresh_due`, job `cost_refresh_check`) | Dukascopy 1m mid over the fill window | Yes, and fills too. **Its consumers (`ArmCosts.screen_charges` for new screens; sprint3000, discovery) are deleted in W2 (F6, 12-22). box-learn-v1 does not pin a v3 version.** No consumer remains | `config/cost_of_record_v3.yaml:1-11`, `goldbot/research/cost_of_record.py:511-525`, ADR 0125 section 3 W2 |
| `limits_job` ATR15 and `cost_bars_15m` (ATR15-STORE-COLUMNS) | store `bars_15m` (Dukascopy) | Yes as coded, **but no trading effect**: every account probe_only, adaptive off, and ADR 0125 section 4a replaces risk-based sizing with the lot setting; the code that sizes by risk goes in W3/W4 | `goldbot/ops/limits_job.py:447-460`; findings ATR15-STORE-COLUMNS comment |
| D-1 sufficiency fallback (ii): Dukascopy graded monthly against icm-demo MT5 minutes from 2026-10-01 | both feeds, paired by month | Oct and Nov 2026 are complete on both feeds (Dukascopy ends 2026-12-01 23:59). December onward cannot be graded. See Unasked gap 1 | `config/data/sufficiency.yaml:150` |

**Ruling A1.** Under the box-learn-only focus, **no consumer needs Dukascopy bars after 2026-12-01 before
2027-01-15.** The two health WARNs (`bars:dukascopy`, `costs:refresh_due`) report a dependency whose consumers are
deleted in W2, and the third (`costs:of_record`) is blocked by the lack of fills, not of bars. ATR15 is a control with
no effect today, and its sizing role is being removed. No arm is promoted on a cost check over the stale window, as
the CFO fallback already says, and nothing in the focus promotes anything before Stage C (earliest 2027-02-01).

The row's premise ("research bars current again") therefore no longer holds. It is **re-scoped, not re-dated to wait
for bars**. The free weekly probe (ADR 0118 amendment, decision 1) costs nothing and stays: if the datafeed serves
again, the pull resumes with no other step and no broker version is needed.

### A2. Is a broker-M1 cost or bar version admissible? Yes, under conditions, and it is not built now

A broker-M1 version is admissible **as a new basis beside the Dukascopy ones, never as a quiet swap** (ADR 0118
amendment, decision 4). Conditions B1-B9 all hold, or it is not admissible:

- **B1. A separate basis and name.** `basis: fill_to_broker_bar`, version ids `cor-b-YYYY-MM-DD.N`, loaded by the
  multi-version loader beside the existing versions. It never overwrites, extends or re-labels a
  `fill_to_research_bar` (Dukascopy) version, and `research_bars` in the file names the broker, the account whose
  minutes were used and the feed (`bars_1m_broker` or `bars_1m_live`).
- **B2. Pins are untouched.** `cor-2026-12-02.1`, label hash cc164fad... and every `cor-2026-11-15.x` pin stay as
  they are. For box-learn-v1 a broker version can only ever be a sensitivity (erratum 27: "A version published after
  the first BXL fill is reported as a sensitivity only"). Pinning it anywhere else needs a pre-registration or a
  quant-signed erratum recorded before the version is built.
- **B3. Same price source, both sides of the subtraction.** It is charged only to labels replayed on the same
  account's broker minutes (BXL replay labels, demo fill-minus-replay gaps). It may **not** be charged to
  Dukascopy-replayed labels (Stage A/B history, test_old, confirm), differenced with a Dukascopy-basis table, plotted
  as one cost series across the basis change (no "costs fell" claim), or used as the D-1 grading reference and the
  cost reference for the same rows without a disclosure line.
  *Bias if B3 is broken:* fill-to-own-broker-bar measures slippage against the broker's own quotes, so the inter-feed
  basis drops out. The icm matched control parity in `cor-2026-11-15.5` checks is 0.116 $/oz [0.078, 0.155] per round
  trip. Charging a broker-basis table to Dukascopy-replayed labels would therefore understate cost by about 0.1 $/oz:
  about 0.005 R a trade at BXL15's $24 D_T, 0.0014 R at BXL4H, but about 0.03 R on a $4 stop. Optimistic, small for
  BXL, material for any tight-stop line.
- **B4. Spread columns.** MT5 rates carry one spread per bar in points and the ask is synthesised as
  bid + spread x point (`goldbot/engine/history.py:225-230`). `broker_bars` accepts a zero spread
  (`goldbot/engine/broker_bars.py:262`, `>= 0`). Required per account and calendar month: spread > 0 on at least
  99.5% of in-session minutes; minutes with spread <= 0 or null are quarantined (never imputed, never labelled, never
  costed); the per-session median bar spread is within +/-15% of the `tick_record` median quoted spread on the same
  days (tick_record has every weekday's gold ticks on all accounts, 2026-11-20..12-16 per the TICK-BUDGET-FAIRNESS
  evidence). A month that fails is not admissible.
- **B5. Timezone.** Broker minutes are server time converted to UTC with the broker's DST rule. Pass: on the weeks of
  2026-10-25 (EU DST end) and 2026-11-01 (US DST end), both inside the capture, the minute cross-correlation of the
  broker M1 bid close against `tick_record` bid ticks peaks at lag 0, and the first bar after each weekend open falls on
  the session table's open minute. A one-hour shift fails the version, not just the week.
- **B6. Quarantine and revisions.** Broker minutes pass the same `check_bars` QC as the Dukascopy ingest into
  `bars_quarantine` with `dq_events`; a quarantined minute is out of every feed (`account_bars_1m` already does this).
  Only frozen month copies (`broker_m1_copy`, sha256 per file, frozen at day 8) or a dated read with a recorded sha256
  are used; the version records each input's sha256. A back-fill after the freeze makes a new version, never a rewrite.
- **B7. No stitching.** One account's own feed per version, never Dukascopy up to 2026-12-01 joined to broker minutes
  after it, for any feature, label or cost (card erratum 20 already says "They are not stitched together").
- **B8. Population floors as v2/v3.** At least 30 fills and 5 session days per cell, else sparse and unpriceable; the
  window starts after the last version's window; the holdout is not involved (the capture starts 2026-10-01).
- **B9. Sign-off.** The quant-reviewer signs the first build, with B4-B6 evidence attached, before any consumer reads
  it.

**Not built now.** No consumer needs it before 2027-01-15 (A1), and there is no fill population to build it from
until BXL orders start (BXL-ORDERS-PRECONDITIONS O4, earliest after the O2 window, see Ruling B). Build trigger: a
named consumer needs a cost table for a window after 2026-12-01 **and** at least one cell has 30 fills over 5 session
days. Owner: data-engineer. Earliest realistic date: February 2027.

### A3. What replaces the row, and the dependent rows

The broker feed is the right source for a **live control** such as ATR15 (it is the price actually traded), so
re-pointing ATR15 to the account's broker minutes needs no B-condition beyond B4 (zero-spread minutes out) and the
PR 613 mid rule. It is a trading-safety path, so the implementer and trading-safety decide between re-pointing and
deleting it in W3.

Replacement text is in section C.

---

## Ruling B: TWIN-PARITY (P1-P5 against the BXL contrast)

### B1. What P1-P5 were, and why the old question is not answered

On 2026-12-07 the random twins of the retired arms read net positive (icm RBRC15 +0.21 R, LCZ3D +0.32 R, vantage
RBRC15 +0.42 R). That is implausible for a random entry after costs. The erratum named two suspects: the control
labelled on different legs, overshoot or cost model (**P1, label path**), and the seeded ladder choosing favourable
stop distances (RBRC15 median stop $4.61 against RBR15's $4.00; **P2, geometry**; **P3, ladder redraw**). The row
added **P4, truncation** (a label or candidate that depends on data after its decision, or on where the data window
starts) and **P5, null spread** (minutes with a zero or missing spread priced at no spread). twin_report is gone
(PR 644). **The cause of the +0.21..+0.42 R was never found.** Those rows stay non-evidence and are never cited; this
ruling does not claim they are explained.

### B2. Which checks still bind the BXL contrast

| Check | Answered by the #648 design? | What still binds | Bias if it fails (direction, size) |
|---|---|---|---|
| **P1 label path** | **Mostly.** Both legs carry `touch-anchor-1` on r1 and r2 (erratum 31; `exploration_data.LEVEL_LABEL_RULE`, `goldbot/research/exploration_data.py:164`), replay from the minute after the touch with the same `replay_label`/`replay_label_v2` (`:575`, `:778`), `no_retest`/`target_passed` 0 R at no cost on both, and the binding net uses one cost formula on mid_r (label hash cc164fad...). A row labelled under another rule reads unlabelled (`tests/test_level_touch_labels.py:122`). | No test drives both legs through the engine's touch rule and the labeller on a **null** price process. The 12-07 anomaly was a labeller-level surprise of unknown cause, so the same-function argument is necessary but not sufficient. **T1 and T2 below.** | A defect that favours the twin inflates the twin and biases the edge contrast (arm minus twin) **downward**, and it can fire the arm_lifecycle "worse than twin" kill (erratum 41) early, ending orders on a false reading. The 12-07 size was +0.2 to +0.4 R, larger than the 300-fill MDE of 0.27 R (erratum 26). |
| **P2 geometry** | **Stop: yes.** R = D_T = k x ATR14 of T at the decision bar on both legs (`arm_rules_box_level.py:85-87`; the twin row's `per_trade_bracket`, `disaster_atr` and `hold_bars` must equal its arm's, `tests/test_box_level_break.py:417`). The ladder cannot choose the stop, so the 12-07 stop-gap mechanism cannot arise. | **Target: no.** The target is the next edge of each leg's own ladder (`redbox.next_edge`); the random ladder permutes widths and gaps (`goldbot/research/arm_rules_redbox.py:191-211`), so the distance distribution should match but the NO_NEXT_BOX share and the tails may not. **D1 below.** | Under the null both legs' gross is about 0 whatever the target, and the binding cost depends on the stop and on stop exits only, so the contrast bias is second order. It is a composition risk if the target-distance mix differs a lot; sign unknown, expected under 0.02 R. |
| **P3 ladder redraw** | **Partly.** The twin is seeded on the box set rounded to cents, so history and live give the same ladder for the same set (`arm_rules_redbox.py:194-202`), and prefix truncation is tested for both rules (`tests/test_box_level_break.py:103-114`). | Any change in the box set re-draws **the whole** random ladder, so some twin breaks are a level dropped inside the bar's body rather than a standing level crossed. Under the null the two are the same in distribution, but redraws make the twin far more sensitive to the live window start: one box more or less in the engine's LOOKBACK window re-seeds every twin level. There is a live-window parity test for `redbox_break` (`tests/test_redbox_week.py:137-156`) and **none for `box_level_break` or `box_level_control`**. **T3 and D2 below.** | A live/history ladder mismatch would make the twin's recorded rows differ from the twin the read assumes. Direction unknown; size bounded by the share of mismatched breaks. |
| **P4 truncation** | **Yes for the prefix and for labels.** Prefix test for both rules (above); an unresolved label stays NULL and is never censored (`exploration_data.py:691`); `lost_on_restart` is kept, quarantined and in neither mean (erratum 29; `tests/test_level_touch_labels.py:283`); a no-retest row is not labelled before its window closes (`:106`). | Left-window (window start) invariance, as P3/T3. The Stage B truncation test on the feature rebuild (erratum 32) is already required before Stage B reads a demo row and is not repeated here. | Covered by T3. |
| **P5 null spread** | **For the binding cost, yes**: binding net = mid_r minus bp constants (erratum 31), so a zero-spread minute cannot zero the charge. | The touch rule (`goldbot/engine/level_touch.py:108-112`, ask_low/bid_high) and the r1/r2 bid/ask path depend on the bar spread. MT5-rate minutes synthesise the ask from one spread per bar and accept 0 (`history.py:225-230`, `broker_bars.py:262`); `account_bars_1m` mixes tick-built `bars_1m_live` and MT5-rate `bars_1m_broker` minutes. **D3 below.** | A zero-spread minute makes a long touch about one spread easier and moves mid by half a spread. Both legs read the same minutes, so the contrast bias is near 0; on each leg the r1/r2 net is optimistic by about 0.09 $/oz / D_T, about 0.004 R at 15m on the affected rows only. |

### B3. The checks that must pass before the first BXL edge read and before O4

**Code (implementer writes, quant signs; due Wed 2026-12-23, before the O2 window closes and before any O4 flip):**

- **T1. Null calibration through the real path.**
  `tests/test_bxl_twin_null.py::test_the_arm_and_its_twin_label_to_zero_gross_on_a_driftless_walk`. A seeded
  driftless random walk on 1m bid/ask with a constant positive spread and the session table, long enough for at least
  2,000 breaks per leg at 15m. Run `box_level_break` and `box_level_control` on it, then the engine's touch rule and
  `replay_label_v2` under touch-anchor-1, and compute the binding net by the erratum 31 formula. Pass: for each leg,
  the per-break mean of mid_r is within 3 Monte Carlo standard errors of 0; the arm-minus-twin per-break mean is within
  3 standard errors of 0; and, row by row, binding net minus mid_r equals minus the erratum 31 cost over D_T (cost
  charged once), with `no_retest` and `target_passed` rows exactly 0.
- **T2. One path, one stop, one cost.** `tests/test_bxl_twin_null.py::test_the_twin_shares_the_arms_stop_label_rule_and_cost`.
  On the same bars, every twin row's `risk_usd` equals the arm's k x ATR14 at the same bar index, both legs' labelled
  rows carry `label_rule == "touch-anchor-1"` and the same cost version and label hash, and both go through the same
  labeller function.
- **T3. Live window equals history, for both rules.**
  `tests/test_box_level_break.py::test_live_on_its_lookback_window_gives_the_history_candidate_for_the_arm_and_the_twin`,
  modelled on `tests/test_redbox_week.py:137-156`, parametrised over `box_level_break` and `box_level_control` and over
  15m/1h/4h. Pass: on `LOOKBACK_BARS` bars ending at the decision close, side, level, target_level and the box set equal
  the history run exactly, and risk_usd within 1e-6 relative (Wilder ATR is an EWM, `goldbot/features/technical.py:18`).

**Data (quant reads, outcome-blind, on the O2 window: the first 5 session days of replay rows on icm-probe, expected
session days 2026-12-21, 22, 23, 24 and 28, so readable from 2026-12-28 22:00 UTC; due Tue 2026-12-29).** The report
prints counts and geometry only, never a label value of either leg:

- **D0 (P1/P4).** 100% of BXL and BXLC labelled rows carry touch-anchor-1 and the same cost version and label hash;
  ARMED rows with no outcome at or below 2% per leg (the O2 bar).
- **D1 (P2).** Per T: median D_T twin/arm within [0.95, 1.05]; median finite target distance in R twin/arm within
  [0.80, 1.25]; NO_NEXT_BOX share difference at most 10 percentage points. Judged at 15m and pooled; 1h and 4h are
  reported with their counts (at about 1 and 0.3 breaks a day, five days are too few to judge them).
- **D2 (P3).** The share of twin breaks on a bar whose ladder re-drew since the previous bar, and the twin/arm break
  ratio at 15m within [0.75, 1.25] (TWIN-PARTIAL-RECORDING expects 0.89-0.98; the wider band reflects five days).
- **D3 (P5).** Per leg and feed (`bars_1m_live`, `bars_1m_broker`): the share of touch minutes and entry minutes with
  spread <= 0 or null is at most 1%, and the two legs' shares differ by at most 0.5 percentage points.

**Pass of TWIN-PARITY:** T1-T3 green on main, and D0-D3 recorded with every line inside its band. **If any line
fails:** the arms keep recording replay_only (nothing about data collection changes), O4 does not flip, the edge
contrast and the arm_lifecycle "worse than twin" kill are not read until the cause is found and a quant-signed
erratum fixes it before any outcome is read. A failure is never fixed by changing a band after the report.

**Declined.** A twin-only history calibration on Dukascopy 2010-17 was considered. It is not a gate: a random level in
gold can carry a real, non-zero "any level" breakout effect, which is exactly what the twin exists to absorb, so a
non-zero history mean would not show a defect. T1 tests for defects; the history number would add a fork without a
decision attached to it.

### B4. What this does not change
The read rule of errata 5c/5d (primary per-break contrast, joint day bootstrap 2,000 draws seed 20261215, the wider of
day and ISO-week bounds, matched on risk day x session x side, NOT_READY under 30, "NULL (underpowered)" expected) is
unchanged and was fixed before any row. K: 0 for everything here.

---

## C. Replacement text for the findings rows (config/findings.yaml)

Every field below replaces the row's field of the same name; fields not listed are unchanged. The edits are made by
the owner of each row through a reviewed commit (the quant-reviewer does not edit the register).

**DUKASCOPY-S3-SOURCE** (re-scoped; reason: ADR 0125 closed the requester-pays route and no focus consumer needs the
bars before 2027-01-15, ruling A1)
```yaml
    title: Every kept consumer of Dukascopy bars after 2026-12-01 is removed, re-pointed to the broker feed, or shown not to need them; a broker-bar cost version only under the 2026-12-18 conditions
    owner: data-engineer
    severity: medium
    due: 2026-12-30
    source: RESEARCH-BARS-STALE lane 2026-12-09 (datafeed 429 from brain and Mac), CFO ruling 2026-12-09, ADR 0118 amendment; re-scoped by docs/research/ruling-2026-12-18-bars-and-twin-parity.md (Ruling A)
    # 2026-12-18 quant ruling A: requester-pays closed by ADR 0125 section 5 (no spend); box-learn Stage A/B (windows end 2025-09),
    # BXL decision bars and r1/r2 labels (account broker minutes, jobs.py:643-652) and the pinned cost cor-2026-12-02.1 need no
    # Dukascopy bar after 2026-12-01. Re-scoped, not re-dated to wait for bars; the free weekly probe stays. Broker-M1 cost
    # version admissible only under B1-B9 of the ruling and built only when a consumer and >= 30 fills / 5 session days exist
    # (not before February 2027). Due = W3 deploy (ADR 0125 F9).
    check: {fn: manual, params: {pass: "all four, brain read after W3: (1) no kept job or health check judges a fill_to_research_bar (v3) table (cost_refresh_check's v3 half deleted with its W2 consumers or reporting not applicable); (2) limits_job reads no store bars_15m (ATR15-STORE-COLUMNS closed either way); (3) bars:dukascopy is OK or reads the weekly probe result citing this ruling, and no other health line WARNs on Dukascopy age; (4) no broker-bar cost version exists, or every one carries basis fill_to_broker_bar with the B4-B6 evidence and a quant signature"}}
```

**RESEARCH-BARS-STALE** (closed into the row above)
```yaml
    check: {fn: manual, params: {done_on: 2026-12-18, evidence: "superseded by the re-scoped DUKASCOPY-S3-SOURCE (docs/research/ruling-2026-12-18-bars-and-twin-parity.md Ruling A): under ADR 0125 no kept consumer needs research bars after 2026-12-01 before 2027-01-15; the v3 build and discovery's recent window named in the source are deleted in W2. The brain bars still end 2026-12-01; that fact is tracked there"}}
```

**ATR15-STORE-COLUMNS** (re-dated; reason: the bars it waits for are not coming and the control has no trading effect;
ADR 0125 section 4a removes sizing by risk in W3/W4)
```yaml
    due: 2026-12-30
    # 2026-12-18 quant ruling A3: no longer waits on Dukascopy. Closes either way in W3: limits_job's ATR15 re-pointed to the
    # account's own broker minutes (mid of bid/ask per PR 613, spread <= 0 minutes left out) or the ATR15/minimum-lot path deleted
    # with ADR 0031 parked (ADR0031-REPLAY option b). Implementer and trading-safety choose. No trading effect today.
    check: {fn: manual, params: {pass: "a brain limits_job record after the W3 deploy shows atr15 non-None computed from the broker feed, or a merged W3 commit removes the ATR15 read from limits_job and ADR 0031 reads Status: parked"}}
```

**COST-OF-RECORD-STALE** (recommendation to the data-engineer and program-director; re-date is theirs)
```yaml
    due: 2027-02-05
    # 2026-12-18 quant ruling A1: blocked by fills, not bars. A v2 refresh needs >= 30 fills / 5 session days in a cell and no arm
    # has sent since the P9 cut (2026-12-14); BXL orders start only after BXL-ORDERS-PRECONDITIONS O4. The v3 half has no consumer
    # after W2. Pins stay: box-learn binds cor-2026-12-02.1 and label hash cc164fad (erratum 27, 31); a newer version is a
    # sensitivity only. Date = O4 plus about five weeks of 15m/1h fills; re-plan on the O4 date.
    check: {fn: health_ok, params: {names: ["costs:of_record", "costs:refresh_due"]}}
```

**TWIN-PARITY** (re-scoped from twin_report to the BXL contrast; re-dated because the data part needs the first 5
session days of BXL/BXLC rows, which cannot exist before 2026-12-28)
```yaml
    title: The BXL edge contrast (BXL vs BXLC on one label path) passes parity before it or the worse-than-twin kill is read; code checks T1-T3 and the O2-window checks D0-D3
    owner: quant-reviewer
    severity: high
    due: 2026-12-29
    source: evaluator and quant 2026-12-07 (icm RBRC15 +0.21 R, LCZ3D +0.32 R, vantage RBRC15 +0.42 R; stop-size gap explains about 0.01 R; cause never found, those rows are never evidence); re-scoped by docs/research/ruling-2026-12-18-bars-and-twin-parity.md (Ruling B), recorded before the first BXL row
    # 2026-12-18 quant ruling B: P2 stop geometry answered by design (R = D_T = k x ATR14 on both legs); P1, P3, P4, P5 answered in
    # part (touch-anchor-1 on both legs, prefix truncation tested, binding cost on mid_r). Still binding: T1 null calibration
    # through the real path, T2 shared stop/label rule/cost, T3 live-window parity for box_level_break and box_level_control
    # (implementer, due 2026-12-23), and the outcome-blind O2-window report D0-D3 (quant, 2026-12-29). On a failure the rows keep
    # recording, O4 does not flip, and neither the edge contrast nor the arm_lifecycle worse-than-twin kill is read until a
    # quant-signed erratum fixes the cause.
    check: {fn: manual, params: {pass: "T1 tests/test_bxl_twin_null.py::test_the_arm_and_its_twin_label_to_zero_gross_on_a_driftless_walk, T2 tests/test_bxl_twin_null.py::test_the_twin_shares_the_arms_stop_label_rule_and_cost and T3 tests/test_box_level_break.py::test_live_on_its_lookback_window_gives_the_history_candidate_for_the_arm_and_the_twin green on main; and the O2-window report (icm-probe, first 5 session days) with D0 touch-anchor-1 and one cost hash on 100% of labelled rows and no-outcome ARMED rows <= 2% per leg, D1 15m median D_T twin/arm in [0.95, 1.05], median target R twin/arm in [0.80, 1.25], NO_NEXT_BOX gap <= 10 pp, D2 15m twin/arm break ratio in [0.75, 1.25] with the redraw share stated, D3 spread <= 0 or null touch and entry minutes <= 1% per leg and feed with a leg gap <= 0.5 pp; no label value of either leg printed"}}
```

quant-reviewer, 2026-12-18
