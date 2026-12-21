- Reclaim rulings 2026-12-21 (cto, research-director, cfo, quant; incident
  docs/incidents/2026-12-21-all-mt5-hosts-reclaimed.md). Decision (PD + CTO + CFO): no MT5 box rebuild now; a free
  one-account rebuild happens only under the CFO standing condition (a box-learn-v1 Stage B PASS or a G3 "continue",
  and the next gate needs forward demo execution). G3 on 2027-01-15 reads MAINTENANCE as ADR 0125 records; the quant
  declined the G3-F(3) new-mechanism signature, so a Stage B PASS is a history candidate only. ADR 0031 is parked
  (ADR0031-REPLAY option b). box-learn-v1 card errata rev 5f: item 42 pins the SwapSpec of record beside label hash
  cc164fad (quant-signed; check (d) lives only in the Stage B script before `record_read_once`), item 43 a
  report-only "swap-fragile" check, item 44 the `--legs-from` prefix evidence under the quant's L1-L7. Register:
  rows that cannot pass without a box re-dated to 2027-01-15 with that reason; actionable rows (postmortems from
  brain journals, backups on the ops VM, SEC items, code findings) re-dated to 2026-12-23..2027-01-08; G5-VANTAGE-STOP
  closed as superseded; new BOXLEARN-BOOK-BY-1231 (booking target 2026-12-28, hard deadline 2026-12-31; any non-PASS
  or no booking closes the line per the card's section 10).
