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
  single-sha keys (`encoder_path`, `pca_path`, `encoder_sha256`, `pca_sha256`) are gone. Not done: the dp_serving
  health check still runs its own copy of these checks (the R2 author is switching it to this loader).
