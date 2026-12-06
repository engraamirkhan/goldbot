---
number: 300
rank: 115
title: Research trainers refuse --record off the ops VM unless --host-exception <reason> is given
stage: 'research process · 11-23 host rule'
size: S
status: proposed
---
- **300. Research trainers refuse --record off the ops VM unless --host-exception <reason> is given.** Value: the 11-23 rule puts research on the goldbot-ops VM and the seq1-emb-v3 amendment (§7) requires an off-VM run to be logged as an exception with its reason; on 2026-12-05 the v0 fit ran on the Mac and the reason was written only afterwards, in the kill note, because `scripts/research/train_seq1_emb_v2.py --record` does not ask. Acceptance: every `--record` research trainer detects whether it runs on the ops VM (host check from settings, no host names or identifiers in the repo); off the VM it refuses to start unless `--host-exception "<reason>"` is given, and writes the host class (ops-vm / other) and the reason into the run's summary and sample files before the first seed; a test proves the refusal and the recorded reason.
