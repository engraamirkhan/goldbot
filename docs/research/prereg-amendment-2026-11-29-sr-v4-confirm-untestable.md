# Amendment (0 K, text only): sr-v4 confirm route is not powered; H-104 S0-3 governs

Principal ML researcher, 2026-11-29. This applies quant ruling Q8 on PR #541 (comment 7254004519), verbatim in
substance: "H-104 S0-3 governs. The sr-v4 §7 sentence 'the only powered route ... n_eff thousands per arm' is wrong
... Gold confirm has 149 graded days, about 370 n_eff pooled under A. It needs a 0 K text amendment to sr-v4 on main:
any confirm entry is recorded UNTESTABLE unless D-1 grades more gold months."

**Amends:** `prereg-2026-11-29-sr-v4-history-replay-filters.md` §7. The sentence is struck in place, with a pointer to
this file.

**Rule.**
- A SCREEN-POSITIVE sr-v4 arm that meets the §7 confirm-entry rule (R7) is **recorded UNTESTABLE (confirm)** in the
  registry.
  - No confirm read happens, and no K is booked for it.
  - The v0 sha is still recorded, so a later read is possible.
- This holds until D-1 grades more gold months under r11-v2.1, through a second independent 1m source or a regrade.
- After that, the confirm n_eff is recomputed label-free under the dp-v1 charge A rule, ρ 0.268. An arm enters only
  if the ADR 0085 power test holds: n_eff ≥ 200, every gate power ≥ 0.5 at the batch's Holm z.
- Nothing else in sr-v4 changes. That covers K 9, the reading rule, serving, promotion (forward) and the kill rules.

**Why 0 K.** Nothing is read. The change removes a route; it adds none. It was written before any sr-v4 label was
read.

**The same rule binds dp-v1** (H-109, §6): E1 and S1 make no confirm entry while gold confirm is unpowered.
