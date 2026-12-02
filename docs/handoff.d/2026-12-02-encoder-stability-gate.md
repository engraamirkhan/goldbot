- 2026-12-02 encoder stability run gate and the `seq1-emb-v3` spec (outcome-free, 0 K; no fit run). seq1-emb-v2
  failed its stability bar (5-seed mean CKA 0.690 against 0.85), so: `goldbot/research/seq1_emb_v3.py` is v2 with 2
  dims per view (N_Z 6), everything else v2's (v2's spec kept for provenance), and holds the frozen bars as module
  constants (CKA_MIN 0.85, CKA_PAIR_MIN 0.80, PC_SPAN_CC_MIN 0.85 for PC1-4 and PC1-2, PC_MATCH_CORR_MIN 0.90 for PC1
  and PC2, GOLD_SUBSET_CKA_MIN 0.85, VAL_LOSS_MAX_V0 0.894, VAL_RATIO_MAX_FOLD 0.890, STAB_SAMPLE_STRIDE 5,
  STAB_SAMPLE_V0). Pair legs are the worst pair and the information leg the worst seed (each seed's validation loss,
  `loss_in_sample_validation_per_seed`; v0 also below trailing range, a fold below 0.890 x its fit-mean baseline and
  below trailing range); out-of-fold loss never gates. `scripts/research/train_seq1_emb_v2.py` now trains v3: seed
  counts checked before anything (v0 five, folds three: `run_manifest.CARD_FOLD_SEEDS`), v0's regenerated
  views[:20_000] must hash to STAB_SAMPLE_V0 before any fit, both sample shas written to `stability-sample.json`
  before the first seed, every bar read before pca.json; a failure writes only `stability-failed.json` and exits; v0
  runs first and a fold is refused without a passing v0 record. `build_corpus` tags every pca view row with its cell
  (`views_cell`). `dp_v1_train.load_fold` refuses a fold without a passing record at the frozen bars (re-checked from
  the values and per-seed losses), so the recorded v2 v0 is refused (test fixture with its CKA numbers only).
  Frozen-sample check run on the Mac (build_corpus only, no fit, 225 s): the regenerated v0 corpus sha256 is v2's
  (f45bd4ac...), 99,475 views, 8,891 gold rows in views[:20_000], and the `.npy` sha256 of views[:20_000] equals
  STAB_SAMPLE_V0 (the raw-bytes sha does not: the constant was taken as an `np.save` file). Open for the amendment: dp-v1's
  `ENCODER_SPEC` / `DpHeadsArtifact.encoder_spec` still name seq1-emb-v2, and `ops/dp_artifacts` install does not
  read the stability record yet.
