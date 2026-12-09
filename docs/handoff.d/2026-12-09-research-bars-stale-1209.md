- **Research bars stale since 2026-12-01 (finding RESEARCH-BARS-STALE, ADR 0118 amendment 2026-12-09).** The 12-02
  pull lane (`fix/dukascopy-ops-pull`) was reviewed but never opened as a PR, so no timer ever ran on the brain. This
  branch carries it, and its backlog items are renumbered 301 and 302. New since then: the free datafeed now answers
  both the brain and the Mac with an instant HTTP 429 that points to Dukascopy's requester-pays S3 bucket. The pull
  therefore probes one file first. If the host refuses, it records `throttled`, builds nothing and exits 1, instead of
  spending 3 h on backoff. Health `bars:dukascopy` WARNs past 8.5 d plus closure days. The fallback, the
  requester-pays bucket (under $0.10 a month, needs an AWS account), waits on the owner's spend decision. Until then
  the bars stay at 12-01, and the cost of record `.7` build stays blocked.
