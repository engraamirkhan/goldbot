- geo-v1 shadow bootstrap. This fixes the promotion deadlock: a parentless refit never had a prequential read, and the
  fine-tune said no_champion. Sources: the quant ruling of 2026-12-11; card section 10a; aux 59 `geo_shadow`.

  When nothing is served, the first refit that passes the history gate enters SHADOW. A SHADOW:
  - scores every GEO candidate and sends nothing, even under PASS;
  - gets one look, at 20 session days and 200 decisions: it is promoted if strictly above G0 and the random template
    with coverage ≥ 0.80 and no kill latched, and otherwise writes shadow_failed.

  At most two shadows are allowed per K; after that the run reports "bootstrap NULL (underpowered)". Champion
  challengers now hold below 20 days or 200 rows (`prequential:thin`) and read the champion's lineage only.

  The loop constants are one record, `goldbot/research/geo_constants.py`, and are hashed into loop_sha. loop_sha now
  covers geo_loop, geo_store, geo_demo and geo_constants, and moved to 606677e8…bdf. The K row must carry the new
  value.

  The kill sim (`scripts/research/geo_kill_sim.py`, 0 K) gives KILL_E = REVERT_E = 20; log sha256 b03917f6…2e4e.
  Its second clause (−0.05 R after 500) false-alarms 23 % to 41 % under the null. That is open for a quant ruling.

  The learning contract reads `shadow_pointer` as gated ok until 2027-02-15 (the amended G3).
