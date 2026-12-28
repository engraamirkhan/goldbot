- Gold only (ADR 0125 section 2, finding TIER1-NON-USD-BOOKS): icm-probe's 14 non-gold instruments are off its list, so no account
  configures a non-gold book. `tests/test_gold_only_books.py` refuses one on any account, enabled or not. The multi-book engine code,
  `config/instruments.yaml` and the history stay.
- `instrument_magic_index` stays on icm-probe and vantage-demo: a position still open in a former book's magic range gets its
  wind-down book (entries refused, exits run) by it at engine start. Do not remove it with the list.
- Known gap: a former book's stored trade that the broker closed while the engine was off gets no book, so its close is never recorded
  (`state/books/<account>/orders_<store symbol>.json` is not read again). No exit is missed: no position is open.
