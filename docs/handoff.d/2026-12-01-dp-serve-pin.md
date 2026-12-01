- 2026-12-01 dp-v1 serving: `dp_serve.load` now follows the approve / pin / PRC gate (security review F1, Medium;
  TRACEABILITY R200). It serves a pair only when all three of these hold:
  - `config/models/dp_v1_served.yaml` lists it under `approved` (encoder + PCA sha pairs, reviewed in git; empty
    now, so DP is off);
  - `models/dp-v1/pin.json` pins it (`dp_artifacts.current_pin`; set by `dp_artifacts pin` / `rollback`);
  - its PRC passed on this host's machine and numpy (`dp_artifacts.prc_status`).
  Files load from `models/dp-v1/<sha>/` through `seq1_np.load_or_off`. Anything else is DP off with `DpServe.reason`
  naming the first failing check: no approved sha, no pin, pin unreadable, not approved, PRC (unmeasured, failed,
  other machine, numpy or encoder), or files missing or mismatched. Each load re-reads all three, so a restart after
  `dp_artifacts rollback` serves the previous pin if it is still approved and its PRC still passes, and removing a
  pair from the yaml turns it off at the next start. The `pcs(arm_id, s)` contract is unchanged. The yaml's old
  single-sha keys (`encoder_path`, `pca_path`, `encoder_sha256`, `pca_sha256`) are gone.
  - One chain: after the yaml check, `dp_serve.load` calls `dp_artifacts.load_pinned(models_dir, approved)`. That
    covers pin, approval, install, PRC on this machine and numpy, the prc.json bound to the pin's `prc_sha256`
    (security F5) and `load_or_off`. The `dp_serving` health check runs the same `load`, so health and the engine
    always agree. A prc.json rewritten after the pin is DP off until the sha is pinned again. `load` lost its unused
    `machine` / `numpy_version` test parameters (nothing called them; `load_pinned` reads this host's).
