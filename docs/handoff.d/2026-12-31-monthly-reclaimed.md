- Monthly review, accounts whose broker box is gone (docs/finance/ruling-2026-12-31-reclaimed-accounts.md, finding
  MONTHLY-RECLAIMED-ACCOUNTS; goldbot/ops/monthly_reclaim.py): the month of the loss stays unreconciled and flagged, and names the
  record. A later full month reads "not tied out: broker box gone ..., last balance read ..., not verified since" and raises no flag, but
  only for a demo account and only when all nine conditions hold; the first that fails is named and flags.
- Behaviour change: with such an account the title says "ok, 0 of 3 accounts tied out", never a bare "ok". The March, June, September and
  December reviews raise one flag for all of them together. A rebuilt box ties from the last read before the loss, and the verdict says so.
- Register: 21 rows due 2027-01-08 to 01-15 that need a rebuilt box, a live engine or a later wave moved to 2027-02-26 or 2027-03-31, each
  with what stays exposed. Nine more rows now block a live unlock.
