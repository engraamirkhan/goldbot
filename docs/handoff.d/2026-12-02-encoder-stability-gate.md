- 2026-12-02 encoder stability run gate and the `seq1-emb-v3` spec (outcome-free, 0 K; no fit run). seq1-emb-v2
  failed its stability bar (5-seed mean CKA 0.690 against 0.85), so: `goldbot/research/seq1_emb_v3.py` is v2 with 2
  dims per view (N_Z 6), everything else v2's (v2's spec kept for provenance), and holds the frozen bars as module
  constants under the amendment §5 names (CKA_MIN 0.85 for legs a, e gold-only and f stride, CKA_PAIR_MIN 0.80,
  CANCORR_MIN 0.85, PC_CORR_MIN 0.90, VAL_LOSS_MAX_V0 0.894, VAL_RATIO_MAX_FOLD 0.890, PCA_VIEWS 100k,
  STAB_SAMPLE_STRIDE 5, STAB_SAMPLE_V0). Leg (c) is the signed statistic, the mean over pairs of the per-pair mean
  canonical correlation of the seeds' own PC1-4 and PC1-2 spans (flat dimensions count as 0; min-of-min is a
  non-gating diagnostic); leg (d) is the worst pair; the information leg the worst seed
  (`loss_in_sample_validation_per_seed`; v0 <= 0.894 and below trailing range, a fold <= 0.890 x fit-mean and below
  trailing range); out-of-fold loss never gates; non-finite codes fail the gate. `scripts/research/train_seq1_emb_v2.py`
  now trains v3: seed counts checked before anything (v0 five, folds three: `run_manifest.CARD_FOLD_SEEDS`); a
  recorded run reads the 100k draw only and never takes --max-epochs; v0's regenerated views[:20_000] must hash to
  STAB_SAMPLE_V0 before any fit; `stability-sample.json` (both shas, the raw-bytes sha as a diagnostic) is written
  before the first seed and never rewritten with other shas; a reused encoder file must carry the run's spec; every
  bar is read before pca.json; a failure writes only `stability-failed.json` and is terminal (amendment §4 kill rule:
  any fold-*/stability-failed.json refuses every later run and `load_fold`; nothing removes it); v0 runs first and a
  fold is refused without a passing v0 record. `build_corpus` tags every pca view row with its cell (`views_cell`).
  `dp_v1_train` now names seq1-emb-v3 (`ENCODER_SPEC`, `DpHeadsArtifact.encoder_spec`); `load_fold` refuses a fold
  without a passing seq1-emb-v3 record at the frozen bars (re-checked from the values and per-seed losses), an
  encoder of another spec, or losses that disagree with the summary and the served artifact, so the recorded v2 v0 is
  refused (test fixture with its CKA numbers only). Serving: `dp_serve.SERVED_SPECS` accepts a v3 manifest (the
  committed one now names v3, still approving nothing) and keeps v2 readable. Frozen-sample check run on the Mac
  (build_corpus only, no fit, 225 s): the regenerated v0 corpus sha256 is v2's (f45bd4ac...), 99,475 views, 8,891 gold
  rows in views[:20_000], and the `.npy` sha256 of views[:20_000] equals STAB_SAMPLE_V0 (the raw-bytes sha
  5db3f615... does not). Open: `ops/dp_artifacts` install does not read the stability record yet.
