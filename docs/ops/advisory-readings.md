# Security advisories with no fixed version

A dependency advisory that has no patched release gets a written reading here: whether our code reaches the flaw, what we
do meanwhile, and what ends the reading. The daily findings check (`github_update_prs_fresh`) covers advisories that do have a
fix, through the age of the open update PRs. Remove a row once a fixed version is in `uv.lock` or `web/package-lock.json`.

| Advisory | Package | Read on | Do we reach it? | Until a fix exists |
|---|---|---|---|---|
| [GHSA-fhjh-xqqj-cjf5](https://github.com/advisories/GHSA-fhjh-xqqj-cjf5) (high) | lightgbm <= 4.7.0 | 2026-12-25 | No outside input reaches it. The flaw needs a crafted text model file and a SHAP prediction. Every model text we load was trained and stored by our own jobs; no endpoint, webhook or download accepts a model. SHAP runs only in offline research (`goldbot/research/box_learn_model.py`), on models fitted in the same run. | Never load a LightGBM model from outside the project. Take the fixed version when it is released. |
| [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) (medium) | pillow <= 13.0.0 | 2026-12-25 | No. The flaw is in `ImageMath` integer division on a crafted image. Our code never imports `ImageMath`; pillow is used for our own charts and through matplotlib. | Don't use `ImageMath` on images from outside. Take the fixed version when it is released. |
