# 0124: Ops may clear only a halt it set itself (demo only)

Status: accepted (program-director + sre, trading-safety-reviewer GO with conditions, 2026-12-14)

## Context
The three paid MT5 bridge hosts may be reclaimed by the cloud provider around 2026-12-15 07:00 UTC (P9-PROMO-GRACE;
the plan upgrade is owner-only and has not happened). P9-GRACE-FALLBACK needs a no-new-entries cut-off so no new
position opens on a box that may vanish. The only no-code, per-tick entry stop today is the owner halt in
`state/control.json` (`ApprovalBus.set_halt`, RiskGate `owner_halt`; exits, stops, trails and reconcile never call the
gate). Design A9 makes `/halt` single-factor and `/rearm` TOTP-gated, and no production code clears a halt without a
re-arm. A cycle must be able to lift the cut-off without the owner (owner out of the loop, 2026-11-20).

## Decision
An ops script on the brain (outside the repo, `/var/lib/goldbot/cutoff/p9_cutoff.py`, goldbot user, directory 700) may:
- `arm`: set the halt with channel `sre-cycle` and a fixed reason, only when no halt stands, and write a marker
  (halt timestamp, channel, reason);
- `lift`: clear the halt only when it is still exactly the one it set (channel, reason and timestamp equal the marker),
  re-read immediately before the write; it calls `set_halt(False)` and never `owner_rearm`, so it never issues a
  rearm_id and never clears a drawdown halt.
- `lift` refuses (rc 3) when any enabled account is live in `config/accounts.yaml` or the `paper_to_tiny_live` gate is
  recorded in `state/phase_state.json`: the halt is global, so on real money only the owner re-arms (TOTP).
An owner halt, a drawdown halt or any other halt is never touched. This is the only ops clear allowed.

## Consequences
- The 2026-12-14 cut-off (timer `gb-p9-cutoff-arm`, 23:30 UTC) can be lifted by a cycle once the provider plan is
  upgraded or the boxes are confirmed kept; if reclaimed, it stays until a rebuilt box passes rule 4 (RUNBOOK 0.3f).
- Known Low: arm and lift share the unlocked read-modify-write of every `control.json` writer (dashboard and Telegram
  too); a flock shared by all writers is backlog.
- Superseded by a per-account `paused_accounts` field in `control.json` that agents set and clear (never an owner halt),
  which removes the global halt from ops use; until then this ADR bounds it.
