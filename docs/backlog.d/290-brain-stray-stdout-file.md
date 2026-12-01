---
number: 290
rank: 108
title: Inspect and remove the stray 2.9 MB /opt/goldbot/<stdout> file on the brain
stage: 'Ops (hygiene) · SRE'
size: S
status: proposed
---
- **290. Inspect and remove the stray 2.9 MB /opt/goldbot/<stdout> file on the brain.** Owner: SRE. Value: an
  untracked file named `<stdout>` (about 2.9 MB, dated 2026-11-26) sits in the brain checkout. It was seen during
  incident 2026-12-01 (docs/incidents/2026-12-01-foreign-scratchpad-script-on-brain.md) but is older than that
  incident and outside it. A file written to a literal `<stdout>` path is usually a tool that was given the string
  in place of a stream. It could hold job output, state, or something worse, and nothing watches untracked files in
  the checkout. Acceptance: (1) read it as the service user (`file`, `head`, size, owner, mtime), never as root, and
  record what it is in this item without copying any secret or account id into the repo; (2) find the writer (grep
  the code and scripts for `<stdout>`, the journal for 2026-11-26) and fix it if it is ours; (3) remove the file as
  the service user once (1) and (2) are recorded; (4) if a writer is found, add a test so the class does not recur. Also inspect and remove stale ad-hoc scripts left in the brain's /tmp by earlier sessions (e.g. arms_mi*.py from 2026-11-03); read as the service user first, never copy contents into the repo.
