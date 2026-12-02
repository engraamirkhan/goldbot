# Cost of record v3: `cor-2026-11-15.6`

`cor-2026-11-15.6` is the next version after `cor-2026-11-15.5` on the v3 basis (fill to research bar, ADR 0084). Its
window is **2026-11-08T22:00 .. 2026-11-27T22:00 UTC**, the same window as `cor-2026-12-02.1`: 15 session days.
- ICM has fills on 14 of those days; there are none on 11-23.
- Vantage has fills on 11-09 .. 11-20 (10 days).

The table is a new file, `config/cost_of_record_cor-2026-11-15.6.yaml`. These are unchanged:
- `cor-2026-11-15.5` (`config/cost_of_record_v3.yaml`, the file `arms.load_costs` finds by default);
- `cor-2026-10-31.2`;
- `arm_costs.yaml`.

**F8: nothing is re-pinned.** A re-screen under `.6` is a new registry trial, counted in K.

Build:
- It ran on the brain as the service user under `ProtectSystem=strict`, with `aux.db` opened `mode=ro`.
- main's builder (`origin/main` 43729913) was sent over stdin with its sha256 checked; output went to stdout.
- The scripts are derived from the hash-checked `s3_v3.sh` and `s4_refresh.sh`. The changes are the window (from-day
  11-09, so it starts 11-08T22:00), the version, and main's module sent over stdin.
- The research bars are the restored Dukascopy 1m file. It runs to 2026-12-01 23:59, with no gaps beyond the daily
  break, weekends and the Thanksgiving close.
- A second in-memory build has the same sha256 as the committed file. The window is outside the holdout.

## Headline: `.5` vs `.6` (USD per oz, charged = max(commission, upper bounds); sparse cells charge at least their pooled cell)

| broker / session / exit | `.5` n, charge | `.6` n (days) | `.6` mean [95% CI] | matched mean | **`.6` charge** |
|---|---|---|---|---|---|
| ICM all / stop | 1568, 0.166 | 316 (14) | -0.095 [-0.288, 0.098] | 0.112 | **0.250** |
| ICM all / target | 1235, 0.669 | 235 (14) | 0.868 [0.399, 1.338] | 0.242 | **1.338** |
| ICM all / time | 781, 0.482 | 134 (14) | 0.606 [-0.116, 1.327] | 0.098 | **1.327** |
| ICM all / all | 3584, 0.281 | 685 (14) | 0.373 [0.152, 0.593] | 0.153 | **0.593** |
| ICM asia / all | 1149, 0.353 | 188 (13) | 0.362 [-0.069, 0.793] | 0.112 | **0.793** |
| ICM london / all | 1241, 0.296 | 260 (14) | 0.333 [-0.064, 0.729] | 0.213 | **0.729** |
| ICM newyork / all | 1194, 0.350 | 237 (14) | 0.425 [0.037, 0.812] | 0.121 | **0.812** |
| ICM newyork / time | 258, 0.295 | 53 (12) | 0.844 [-1.012, 2.701] | -0.047 | **2.701** |
| Vantage all / stop | 159, 0.072 | 72 (9) | -0.007 [-0.155, 0.140] | 0.035 | **0.190** (+0.70 stress) |
| Vantage all / target | 78, 1.689 | 25 (9), sparse | 1.478 [-1.992, 4.948] | 0.042 | **4.948** |
| Vantage all / time | 516, 0.410 | 119 (10) | 0.182 [-0.354, 0.718] | 0.026 | **0.718** |
| Vantage all / all | 753, 0.341 | 216 (10) | 0.269 [-0.273, 0.811] | 0.031 | **0.811** |
| Vantage london / target | 26, 1.689 | 13 (7), sparse | 2.869 [-4.544, 10.281] | 0.113 | **10.281** |

Every cell is in the file with its n, days, unmatched count, both intervals and the sparse flag. `stops_trusted` is
`{icm: true, vantage: false}`, so every Vantage stop exit still carries the 0.70 stress. The controls parity check
(all fills) gives ICM 0.248 [-0.063, 0.559] and Vantage 0.411 [-0.334, 1.157].

Reading:
- **`.6` charges about twice `.5` on ICM's pooled cell (0.593 vs 0.281).**
  - The means are similar to `.5`'s order of magnitude (0.37 vs 0.21). The charge rises because the intervals are
    wider: about a fifth of the fills, and fewer days. The interval is day-clustered, so fewer days widen it directly.
  - The fills whose broker exit disagreed with the research barrier are dear: ICM target 22 unmatched, time 14. The
    v3 rule always charges an adverse disagreement.
  - The matched-only means stay low: ICM all/all 0.153 and target 0.242.
- **The Vantage target cells rest on one or two disagreeing fills** (london target: 13 fills, 1 unmatched). They are
  sparse, so they also lift the pooled target cell to 4.948.
- I would not let a screen read the Vantage target cells as a cost estimate without quant's view.
- Exploration volume fell from about 3,600 ICM fills over 10 days (`.5`) to 685 over 14 days.

## refresh_due: latest 10 whole session days the bars cover (2026-11-18 .. 2026-12-01)

The rows in this window are 340 ICM and 81 Vantage. Vantage has only 3 days of exploration fills in the window: its
rows are mostly scheduled probes, and its exploration stopped after 11-20. `refresh_review` judges only cells with at
least 30 fills over 5 days (quant C1 amendment); thinner cells are covered by their pooled cell.

- **Against `.5`: due = icm/asia/all, icm/london/target, icm/all/target, icm/all/time, icm/all/all.**
  - Realised means: 0.498 vs 0.353 charged; 0.659 vs 0.637; 0.875 vs 0.669; 0.512 vs 0.482; 0.326 vs 0.281.
  - Any due cell forces a new version, so this is the trigger evidence for `.6`.
  - Thin, so not judged: every Vantage cell (3 days), and the thin ICM cells (asia stop / target / time, london
    time, newyork time).
- **Against `.6`: due = none.** The largest realised means sit under the `.6` charges: ICM all/all 0.326 vs 0.593,
  ICM all/target 0.875 vs 1.338, ICM all/time 0.512 vs 1.327.

## Consistency with the v1 rules now on main (reported, not forced into v3)

| v1 rule on main | in v3 | effect on `.6` |
|---|---|---|
| F1: initial-stop exit legs out of exit slip (`stop_legs=False`) | **Not applicable.** v3 reads no exit legs; a fill's cost is replay gross less broker net, so the stop overshoot is inside it exactly once | none |
| F4: non-positive spread at send quarantined | v3 does not read the spread (cost comes from fill prices and booked P&L) | 0 of the window's v3 fills carry a spread <= 0, so no effect |
| F2: < 30 fills or < 5 days is sparse | **Same threshold.** It differs in consequence: a sparse v3 cell charges at least its broker's pooled cell (ADR 0084) and stays priceable through `fill_to_bar_charge_usd`, while a sparse v1 cell cannot be priced | 8 sparse cells (Vantage asia ×3, london stop / target, newyork target, all / target; ICM asia time) |
| Ruling 1: a missing session cell cannot be priced | **Differs.** `fill_to_bar_charge_usd` reads the pooled cell for a session or exit the table does not split | Vantage has no asia target cell; it would read Vantage all/target |
| Option (b): stale decision quote (close attempt more than `risk.stale_tick_seconds` after the leg's quote stamp) | **Not in v3.** A broker time exit is replayed to the ledger's exit minute, so a close priced on a backlog quote (aa9a046f) is replayed to the stale stamp's minute | below |

**Stale decision quote, measured as a sensitivity.**
- The exit legs of v3's fills were joined to their close attempts with main's `_quote_ages`:
  - 120 legs had a close-attempt row; 655 did not. The 655 are broker-side stop and target exits, which have no engine
    close attempt.
  - Exactly 6 v3 rows are stale: the same six Vantage time exits quarantined in `cor-2026-12-02.1`, 3 sent on 11-12
    and 3 on 11-16.
  - v3 labels a fill's session at send, so they sit in Vantage **newyork** here (asia in v1, which labels a leg's
    session at exit).
- Their v3 costs are +1.19, +1.45, -2.69, +0.38, +1.32 and -0.15: much smaller than their v1 leg slips, because the
  replay ends at the stamped minute.
- Without them: Vantage newyork/time 0.981 -> 1.041, all/time 0.718 -> 0.752, all/all 0.811 -> 0.829. They rise
  because the six include two large favourable costs. ICM is unchanged.
- **Quant to rule:** whether v3 adopts option (b) (a definition change, so `.7`), or keeps replaying to the ledger
  exit time and accepts these six.

## Thanksgiving caveat

Dropping 11-26 and 11-27 (17 ICM fills, no Vantage) moves ICM all/all 0.593 -> 0.600, all/target 1.338 -> 1.363 and
all/time 1.327 -> 1.331. Vantage is unchanged. v3 is deterministic (no bootstrap), so these are data effects
only. The holiday days stay in, because the window includes them.
