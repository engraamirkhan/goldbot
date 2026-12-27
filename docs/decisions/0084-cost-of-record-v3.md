# 0084: Cost of record v3: fill-to-research-bar cost by broker, session and exit (amends 0064)

Status: accepted (microstructure researcher, 2026-11-15; research-director plan line 2). The quant reviewer
returned CHANGES on 89e69db3 and ruled on 0df6b07f; this text encodes that ruling.

## Context

ADR 0064 prices new pre-registrations with `cor-2026-10-31.2`. That table builds the round trip on the broker's own
quote: spread + max(0, entry slip) + max(0, exit slip) + commission, plus a stop-exit overshoot. Research P&L, however,
is measured on Dukascopy 1m **mid** bars.

The backtest-vs-demo parity study (`why-strategies-fail-2026-11-15.md` section 1) replayed 3,653 demo fills through the
research mechanics. ICM fills sit about $0.01 a side from the Dukascopy mid. On 993 ICM random-control fills whose
broker exit matched the replay's barrier, the cost actually taken (replay gross less broker net) is
$0.116/oz [0.093, 0.140]. The screens charge $0.30-0.32.

The quant review found that matched-only pricing selects on the outcome. Across all 1,048 control fills the cost is
**$0.199**, not $0.116.

## Decision

1. **A second table, `cor-2026-11-15.5`** (`config/cost_of_record_v3.yaml`, basis `fill_to_research_bar`). It is built
   by `python -m goldbot.research.cost_of_record fill-to-bar`. The definitions are in that module. `.3` (89e69db3,
   matched fills only) and `.4` (0df6b07f, session all-exit floor) were never pinned. They are superseded and are not
   rewritten.
   - **Population:** broker-reconciled demo fills, sent 2026-10-26 to 2026-11-06. These are closed gold exploration
     fills plus scheduled cost probes, the probes priced as time exits. Pyramid adds and `cost_cells` exclusions are
     dropped.
   - **Cost of one fill** = replay gross on the research bars less the broker's booked net. Swap is excluded because
     the screen charges it per rollover.
   - **Every replayed fill is priced** in the cell of its **research** barrier, whatever the broker did.
     `n_unmatched` counts the ones whose broker exit disagreed.
   - **The parity check is stated both ways** (`checks`): all fills, and matched only.
2. **What a v3 pin charges.**
   - For a v3 pin, the cell's charge **replaces** ADR 0064 point 2 (the 0.23 round-trip floor) and point 3 (the
     $0.12 ICM overshoot floor and the separate overshoot charge). The half-spread and the stop overshoot are inside the
     measurement, so they are not charged again.
   - A cell charges max(commission, the upper bound over all fills in its research barrier, the upper bound over the
     fills where the broker's exit agreed).
   - A disagreement in our favour (research stop, broker target or time: the stop-first convention and feed
     differences) is never credited. One against us (research target or time, broker stop) is always charged.
   - Both upper bounds are mean + t(G-1, 0.975) x the **wider of the CR1 and CR2 (Bell-McCaffrey)** standard errors,
     clustered by opportunity day (22:00 UTC).
   - There is no session all-exit floor (that was `.4`).
   - A cell with fewer than 30 fills or 5 days is `sparse`. It also charges at least its broker's pooled cell for that
     exit.
3. **Target-exit slippage is floored at 0, per fill**, wherever the broker exited at target. It is measured against
   the order's own level: requested price +/- target distance. Demo price improvement is not bankable for real money.
   The first real-money fills must re-check the target cell.
4. **Stops, stress and geometry.**
   - **Built-in stress.** A broker whose demo stops fill at the stop price is `stops_trusted: false` (95 % or more
     within $0.005; Vantage). Its stop charge includes the 0.70 stress (ADR 0043, 0064 point 3).
   - **Stress line.** For a v3 pin, the screen's stress line (`net_r_cor_stress`) is the cell **without** its built-in
     stress + 0.70. The 0.70 is added once, never twice.
   - **Geometry flag.** `ArmCosts.cost_dominates(broker, tf, stop)` flags a decision timeframe of 15m or faster whose
     stop pays more than 0.05 R at the dearest session. The screen reports `cost_dominated_share`.
5. **New pre-registrations only.**
   - **v2 stays as it is.** `cor-2026-10-31.2` and `config/cost_of_record.yaml` are unchanged, and so is every pin on
     them (catalogue, sprint3000, running lines).
   - **`arm_costs.yaml` is not edited.** It is in the sprint3000 engine content hash. `load_costs` finds v3 as its
     sibling.
   - **A malformed v3 table is logged and left unloaded.** v2 screens keep running, and `check_pin` refuses a v3 pin.
   - **The v2 reader refuses a v3 pin.** `require_version` raises.
   - **Closed trials are not re-read.**
6. **Refresh.** A rebuild gets a new version (`.N+1`) and never rewrites one that exists.
   - **Trigger:** any cell whose realised mean over a later 10-session-day window exceeds its charge forces `.N+1`
     (`cost_of_record.refresh_due`).
   - **Routine rebuild:** at 20 or more session days, to narrow the bounds.

## Consequences

`cor-2026-11-15.5` charges these amounts in USD/oz. The all-exit mean is in brackets.

| broker, session | stop | target | time | all exits |
|---|---|---|---|---|
| ICM, all sessions | 0.166 | 0.669 | 0.482 | 0.281 (0.214) |
| ICM Asia / London / New York | 0.180 / 0.250 / 0.278 | 0.791 / 0.637 / 0.900 | 0.605 / 0.741 / 0.295 | 0.353 / 0.296 / 0.350 |
| Vantage, all sessions | 0.072 + 0.70 stress | 1.689 | 0.410 | 0.341 (0.175) |

- **Realised cost.** At ICM the cost across all fills is $0.214 [0.147, 0.281]. v2 charges $0.30-0.32 on average, so
  v3 is about 1.5x lower, not 2.6x.
- **Stop exits get cheaper:** 0.18-0.28, against v2's 0.35-0.43.
- **Target and time exits get dearer than v2.** These cells carry the adverse disagreements: research target or time,
  broker stop.
- **What a typical arm pays.** A 50 / 40 / 10 stop / target / time mix in London charges about $0.45, against v2's
  $0.29. Target-heavy arms pay the most.
- **Acceptance.** ICM controls give $0.116 matched (993 fills, as `parity.py` gives) and $0.199 over all fills (1,048).
- **Limits.**
  - The sample is one regime of 10 session days.
  - Vantage target cells are thin, which is why the charges run to 1.69-3.89.
  - Vantage stops stay at stress until backlog 141.
- **Code:**
  - `goldbot/research/cost_of_record.py`: `fill_to_bar_rows`, `build_fill_to_bar`, `day_clustered_ci` (CR1/CR2),
    `refresh_due`;
  - `goldbot/research/arms.py`: `FillToBarTable`, `check_pin`, `fill_to_bar_charge_usd(with_stress=)`,
    `cost_dominates`, `screen_charges(exits=)`;
  - `scripts/run_arm_backtest.py`.

## Amendment 2026-12-02 (quant ruling on dd029008, point 6)

- **Minimum sample for the trigger.** A cell is judged only on at least FTB_MIN_FILLS fills over FTB_MIN_DAYS session
  days in the window, the table's sparse rule; a thinner cell is covered by its broker's pooled cell of the same exit
  (quant ruling 2026-12-02). `cost_of_record.refresh_review` lists such cells as thin, never due.
- **Where it runs.** The nightly job `cost_refresh_check` (goldbot/ops/cost_refresh.py) applies point 6 to a window that
  starts after the table's own measurement window ended, and health `costs:refresh_due` reports it (WARN only).
- **v3 half not applicable since 2026-12-26** (quant ruling 2026-12-18 A1, finding DUKASCOPY-S3-SOURCE). No kept consumer
  charges a v3 table and the research bars end 2026-12-01, so the job reads none unless `costs.refresh_bars_path` names
  them. Before a new screen charges a v3 table, set that path or sign a broker-bar basis (ruling B1-B9).
  Correction 2026-12-26 (`docs/research/ruling-2026-12-26-dukascopy-bars-back.md`): the feed has served again since 2026-12-19,
  and point 6 fired on the fills to 2026-12-16; `.7` is to be built.

## Amendment 2026-12-02 (b) (quant ruling on cor-2026-11-15.6, 6b335f88)

- **Pin rule.** Pin rule: from the merge of `cor-2026-11-15.6`, a new v3 pre-registration pins the latest published v3
  version. `.5` is priced only for registrations made before that merge. A review refuses a new registration that
  pins a superseded v3 version. The version-addressable loader (backlog: v3-pin-latest) enforces it in code and must
  land before the first `.6` screen is registered.
- **`.7` pre-registration.**
  - The window starts 2026-11-08T22:00 UTC.
  - It ends at the first 22:00 UTC at which ICM has 20 session days with fills.
  - It uses the option (b) stale decision-quote definition: a fill whose broker close was priced on a quote more than
    `risk.stale_tick_seconds` old at its close attempt is quarantined, as in `cost_of_record.read_frames`.
  - It is also reported without that rule.
- **Option (b) is adopted at `.7`, not `.6`.** `.6` keeps replaying a broker time exit to the ledger's exit minute
  (6 stale Vantage rows in its window, docs/research/history-replay/cost-of-record-v3-6.md).
- **Sparse and missing cells keep the pooled floor.** A sparse v3 cell (fewer than FTB_MIN_FILLS fills or
  FTB_MIN_DAYS days) charges at least its broker's pooled cell of the same exit. A session or exit the table does not
  split reads the pooled cell. This differs from the v1 rule (ruling 1), which cannot price such cells.

## Amendment 2026-12-27 (quant ruling 2026-12-26 section 4, findings COST-OF-RECORD-STALE and COST-TRIGGER-SELF-CLEARS)

- **A fired trigger stays fired.** The nightly job keeps a due cell of the newest table, with the window that fired it,
  until a newer version of its basis is loaded. Fills that age out, a skipped half and `not applicable` clear nothing.
- **The minimum sample holds for v1 too.** The round trip and the stop overshoot are each judged on FTB_MIN_FILLS of their
  own fills over FTB_MIN_DAYS session days; else that one is thin, not due.
- **`cor-2026-12-27.1` (v1)** covers 2026-11-27T22:00 to 2026-12-16T22:00 UTC with the definitions of `cor-2026-12-02.1`.
  Signed by quant 2026-12-27. From its merge a new v1 card may pin it by name; no default charges it before
  COST-DEFAULT-REPIN, which quant signs. Its ICM New York overshoot charge (0.764) includes one stop filled 20.05 USD
  past its level at the 2026-12-09 FOMC release, kept because the method has no outlier rule (upper bound without that
  fill: 0.385, sensitivity only). Vantage London is priced on 30 fills, 5 days and 1 exit leg; the 0.23 floor binds.
- **`.7` is not built yet.** Its window is 2026-11-08T22:00 to 2026-12-07T22:00 UTC: 2026-12-07 is ICM's 20th session day
  with fills. It reads December bars, and the ruling (3a, 3d) wants the bar check repeated on the final December file
  first, after the pull of 2027-01-02. `fill-to-bar --data-root <store>` applies option (b) and refuses a store with
  no exit leg of the fills or no decision row; the nightly check skips a v3 table built that way, since its own replay has
  no option (b), and keeps what had fired. Without `--data-root` the table is
  built as `.5` and `.6` were, which is the report "without that rule".
- **Clustering, from the next v1 window.** Every v1 version whose window starts at or after 2026-12-16T22:00 UTC
  charges max(minute-clustered, day-clustered) 95th percentile for the round trip and the overshoot (proposed
  2026-12-02 before this window's fills; decided 2026-12-27 after this build was read, so it is not applied to
  `cor-2026-12-27.1`). That version's day-clustered upper bounds, reported only, ICM Asia / London / New York / all:
  round trip 0.372 / 0.263 / 0.235 / 0.220, overshoot 0.223 / 0.113 / 0.848 / 0.448.
- **`.7` bar check and carry-over.** For 2026-12-01 to 12-08 22:00: at least 99.9% of minutes shared with ICM M1,
  one-minute return correlation at least 0.99 at lag 0 and at most 0.05 in size at lags +/-1, no bid above ask, no
  duplicate minute, value differences against the 12-26 copy listed. If no final file has arrived by 2027-01-09, the
  12-26 copy, named by sha256, is used under the same check. `.7` ends before the fills that fired `.6` (12-07 to
  12-18): its note runs `refresh_review` of `.7` on the fills sent 12-07 22:00 to 12-16 22:00 and names any due cell
  as an open trigger for `.8`.
- **The v1 stress line** charges max(0.70, the cell's overshoot charge) (quant M2), since ICM New York now charges
  0.764. No priceable cell of an earlier v1 table
  charges more than 0.70 (`cor-2026-12-02.1` has 1.366 for ICM USTEC New York, but it is sparse and refused), so no
  recorded stress line moves; a v3 pin is unchanged.
