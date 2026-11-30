- 2026-11-30 sr-v4 prereg rev 7 (0 K, serving only, label-blind; quant ruling with trading-safety co-sign on the
  Phase B design): `docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md`. §6 premise corrected: RBR15 was
  back on `control_mode: broker` on icm-probe under ADR 0095, so Phase B gates RBR15 itself on icm-probe (no RBR15V4
  row); sr-v4 is the exclusive gate there (`SR_V4_GATED`, `GATE_SPECS = {sr-v2, sr-v4}`), fail closed incl. missing
  or stale cost inputs; cohort caps after the gate (`cap_refused` out of P4); icm-demo step lapses; keep-share
  ceiling for floor-exempt arms (K5); live cost inputs recorded per candidate; H-v0 operational spec writes a
  persisted `gate_suspended` row. Only v0 serves. No fit, keep rule, evidence population, family or reading rule
  changed; no trial, no registry write. Expected: RBR15 entries fall to the 10 % explore sample; K3 futility
  2027-06-30 is the likely end. Next: Phase B hook implementation lanes.
- 2026-11-30 sr-v4 prereg rev 8 (0 K, label-blind; quant ruling on #572): the rev 7 item (9) H-v0 spec failed its
  own power gate, so the harm watch steps per candidate row (X_s = d_s/10, predictable plug-in empirical-Bernstein
  e-process, α 0.05, fire at M_s ≥ 20, one persisted `gate_suspended` row). Acceptance sims add the measured RBR15
  OOF dependence (ICC 0.03 at 22/day, DEFF ≈ 1.63); any failure blocks Phase B. Rev 7 item (9) kept as history,
  marked superseded.
