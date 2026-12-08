- **Cost of record refresh, 2026-12-08 (finding COST-OF-RECORD-STALE; data-engineer).**
  - The brain's WARNs ("v1 39 d, v3 32 d", "v3 not computed: ArrowInvalid") come from the 2026-12-02 code it still
    runs. PR 617 already loads every version by its pin and reads the per-year research bars folder year by year.
    That folder holds MANIFEST.jsonl and `.sha256` files, and its years use different ts units (2025 ms, 2026 us),
    which is what caused the ArrowInvalid. Both lines change once PR 617 is deployed.
  - `costs:refresh_due`: a table younger than the 10-session-day window is now reported as not judged yet, with the
    first window that will judge it (`cost_refresh.first_later_window`). It is no longer reported as "can't check".
    The newest tables (cor-2026-12-02.1, cor-2026-11-15.6, measured to 11-27T22:00) are first judged over
    11-30..12-11, at the 12-12 slot. The age of a table stays the job of `costs:of_record`.
  - No new version is published this cycle. The 12-07 read over 11-30..12-04 found no ICM cell of cor-2026-12-02.1
    above its charge. The v3 `.7` build waits for the brain's research bars, which end 12-01 (finding
    RESEARCH-BARS-STALE).
  - Nothing is re-pinned. No engine or qualification code reads a default table: qualification pins a version
    explicitly. The research defaults charge cor-2026-10-31.2 / .5 until COST-DEFAULT-REPIN, which quant signs.
    arm_costs.yaml is in the sprint3000 content hash (ADR 0084 point 5), so editing it would block running lines.
    That is the remaining WARN.
  - The COST-OF-RECORD-STALE check is now measured: `health_ok` on costs:of_record and costs:refresh_due. It is due
    2026-12-15, the day after COST-DEFAULT-REPIN.
