# 0113: Deep models: training host, torch-free serving on the brain, and demo scope of ADR 0106 s3

Status: proposed (CTO, 2026-11-29). Rulings C1-C5 on the dp-v1 card (H-109, PR #541).

## Context
The deep-policy card `dp-v1` needs about 12-16 h of CPU for one-off encoder fits (9 fits of a 58k-parameter TCN, peak
RAM about 2 GB, under 1 GB of new disk) and then serves small linear heads on the brain. The owner's 2026-11-23 rule is
"nothing should depend on the laptop", and the owner's 2026-11-29 directive is that everything is deep learned and
served on demo fast, with real money unchanged.

Measured on 2026-11-29 (OCI control plane and OCI monitoring, `oci_computeagent`, 7 days of hourly points):

| Host | Shape | CPU, hourly mean | CPU, hourly max | Memory, hourly mean (max) |
|---|---|---|---|---|
| brain | A1.Flex, 2 OCPU (2 ARM cores), 12 GB | mean 21 %, p95 27 % | p95 98.7 %, max 100 % | 34 % (53 %) |
| goldbot-ops | does not exist (`~/tmp/create_ops_vm.sh` was never run; 2 OCPU / 12 GB if created) | - | - | - |
| Mac | M2 Pro, 12 cores, 16 GB, 28 GiB free disk (97 % used) | - | - | - |

The brain's own work already reaches 100 % of its two cores within most hours. The card's own estimate is about
2.5x the Mac wall time on a 4-core ARM VM. On two cores that is about 5x, so roughly 60-80 h of saturated CPU.

## Decision
1. **C1, training host.** The one-off dp-v1 encoder fits run on the Mac as a batch job. They never run on the brain.
   This does not breach the 11-23 rule, because trading does not wait on the fit: if the Mac stops, dp-v1 is late and
   the `<ARM>V4` control keeps trading. The conditions are:
   - Each fit checkpoints per fold and resumes after a sleep or restart. It runs under `caffeinate`, uses at most 8
     threads, and never runs at the same time as a full `ci_local`.
   - Serving reads only artifacts that were copied to the brain and sha-verified against the run manifest (ADR 0109).
     No service reads the Mac.
   - All recurring work stays off the Mac: the weekly head refits and the ADR 0106 s7 monthly encoder refit. Weekly
     head refits (closed-form ridge) run on the brain outside London and New York sessions, under a systemd CPU quota
     of 50 % with `nice 19`. They start only after a brain measurement shows that engine pass time p95 does not move
     by more than 10 % while the refit runs.
   - The monthly encoder refit, first due by 2027-01-04, needs `goldbot-ops`. Until that VM exists, the refit is a
     tracked gap with an owner and a date. It is never moved silently onto the Mac schedule or the brain.
2. **C2, serving.** Inference on the brain is a torch-free numpy forward pass of the TCN, PCA and heads, and no
   service imports torch. This is an engine change, so it ships only with a PRC (CTO standing rule 2) in the PR,
   with numbers measured on the brain:
   - parity against torch at atol 2e-6 on golden windows, run on aarch64 on the brain and not only on the Mac;
   - per-candidate latency p50 and p95; the card's "about 1 ms" counts only when measured on the brain;
   - added RSS, and the artifact load time at engine start, measured as engine restart to first completed pass,
     before and after the change;
   - a missing or sha-mismatched artifact disables the DP arms and falls back to V4. It never crashes or blocks the
     engine (a test covers it);
   - the rollback (DP arms off by config, V4 continues) is run on the brain and timed, and persisted state survives it.
3. **C3, disk.** The 2026-11-29 SRE cleanup (`disk-cleanup-1129.sh`: tiers A and B, 114 GiB, superseded dl-v1 and fs-v1
   generations that the current loaders refuse, rebuildable from raw/) is approved by the CTO. It needs the
   data-engineer's co-sign that sr-v4 and the history-replay lane read no tier B partition. The run order is: dry run,
   co-sign, `--apply` inside its 48 h window, then a fresh plan. dp-v1 does not depend on it (under 1 GB, raw read in
   place), so it does not block step 3. The 97 % full Mac disk is a risk to every lane, so the SRE also produces a
   census of the space outside the two stores. Today `~/.cache` holds 45 GB and `~/Downloads` 32 GB, and
   `~/myproject` and `~/Library` were not sized in 60 s.
4. **C4, the scope of ADR 0106 s3.** "Deployed" in s3 means promoted: the model replaces a live model (s6), or it
   feeds any path to real money, or it backs an edge claim. The two demo phases are not promotion:
   - **Phase A (shadow)** and **Phase B (gating on demo)** are learning-class serving. That serving is K-counted, has
     V4 as control and fallback, follows the kill rule, logs propensity, has an anytime-valid rollback, and real money
     is excluded in code. It may start before the GBT comparator has passed.
   - **Promotion still requires the beats-GBT read (card P6).**
   - The history-screen GBT comparison is reported in the training report. It does not gate demo.
   - Whether that comparator costs 0 K is the quant's call (Q6), and this ruling does not decide it.
5. **C5, the 2h timeframe.** 2h stays out of the encoder until TF-2h has a bar rule of record. Adding it later makes a
   new encoder spec (card s.9), not a refit.

## Consequences
- dp-v1 step 3 can run on the Mac now. No serving step depends on the Mac.
- Creating `goldbot-ops` becomes a dated dependency (2027-01-04) for the monthly refit. Creating the VM costs £0
  (Always Free A1) but needs a run that the auto-mode classifier blocks.
- **Reversal.** Any of the following reverses this ADR:
  - brain measurements show the weekly refit moves engine pass p95 by more than 10 %: the refits move to
    `goldbot-ops`;
  - numpy parity fails on aarch64: no DP serving until it passes;
  - the Mac disk falls under 15 GiB free during a fit: fits pause.
