# Security advisories with no fixed version

A dependency advisory that has no patched release gets a written reading here: whether our code reaches the flaw, what we
do meanwhile, and what ends the reading. The daily findings check (`github_update_prs_fresh`) sees only open update
PRs: a fixable advisory with no PR, or with a closed one, passes it, so read the Dependabot alerts page too. Remove a row once a fixed version is in `uv.lock` or `web/package-lock.json`.

| Advisory | Package | Read on | Do we reach it? | Until a fix exists |
|---|---|---|---|---|
| [GHSA-fhjh-xqqj-cjf5](https://github.com/advisories/GHSA-fhjh-xqqj-cjf5) (high) | lightgbm <= 4.7.0 | 2026-12-25 | No outside input reaches it. The flaw needs a crafted text model and LightGBM's own SHAP prediction (`pred_contrib`), which our code never calls. Offline research uses `shap`'s interaction values, computed in shap's own code, on models we fitted (same run, or our saved file checked by SHA-256). No endpoint or webhook accepts a model. | Never load a LightGBM model from outside the project. Take the fixed version when it is released. |
| [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) (medium) | pillow <= 13.0.0 | 2026-12-25 | No. The flaw is in `ImageMath` integer division and modulo on a crafted image. Our code never imports pillow; matplotlib uses it for local charts. | Don't use `ImageMath` on images from outside. Take the fixed version when it is released. |
