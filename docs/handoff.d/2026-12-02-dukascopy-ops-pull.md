- **Dukascopy research bars: the brain now runs the weekly pull itself (2026-12-02, ADR 0118).** The store's bars had
  ended 2026-11-06 and `research.discovery.bars_path` (`_raw/bars`) 2026-10-18. Cause: the weekly pull was
  `local_bars.sh weekly`, run by hand on the Mac. Its launchd job was never built, the Mac jobs were retired 11-23, and
  goldbot-ops does not exist. Fix: `scripts/dukascopy_pull.py` with `goldbot-dukascopy-pull.{service,timer}` (Saturday
  04:20 UTC on the brain). It reuses `dukascopy_year.py`, which now backs off on HTTP 429/503, and delivers to
  `_inbox/bars` and `_raw/bars` with sha256 sidecars and `MANIFEST.jsonl`. `load_into_store` now runs quality checks on
  new minutes (`bars_quarantine`, `dq_events`, an `ingest` info row). Health `bars:dukascopy` WARNs past 8 days.
  Install the units after the deploy that carries them (RUNBOOK "Weekly Dukascopy pull").
