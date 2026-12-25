# Owner directive 2026-12-24: train the box break and close models in rounds

Status: recorded 2026-12-24. Carried out under `docs/research/ruling-2026-12-24-box-learn-rounds.md` and the amendment of ADR
0125. Research on history only: no spend, no live trading, no change to any risk limit.

## The owner's words
- "no, keep traiing the models on historical data until the models are optimized for winning trades"
- "for 15 min, 1hr , 4hr and daily"
- "use synthetic data to have enough data for traniing"
- "just use best judegmen and go ahead"

## How it is carried out
- Tuning goes on in rounds on data already used for tuning. The quant's ruling caps it at 3 rounds, 2 new configurations
  each, one nomination, none after 2027-03-31. The cap is the experts' reading, not the owner's words.
- "Optimized for winning trades" is read as net profit after costs. Win rate is reported beside it.
- Daily is trained and reported; it has too few breaks for a verdict.
- Synthetic rows are real breaks on shifted bar starts, for 4h and daily, in the training loss only.
