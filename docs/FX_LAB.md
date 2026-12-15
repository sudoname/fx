# FX forward lab v1 · registered before scoring

Each instrument has a separate cohort starting with the first observed completed M1
decision. The first 14 calendar days are training, next 14 validation and next 28
sealed holdout. Reset positions at boundaries and record unresolved exposures.
No tuning, automatic promotion, broker-account sharing between strategies or live orders.
The optional practice comparator is the existing guarded breakout bot.

Pairs are EUR_USD GBP_USD AUD_USD NZD_USD USD_JPY USD_CAD USD_CHF.
Entries are breakout, two-sigma reversal, Williams, Triple RSI, their conjunction,
15-minute momentum and its inverse, logistic, MLP, histogram boosting, LightGBM,
trend pullback, session opening range, tick-volume VWAP reclaim and level reclaim.
Use the repository mean-reversion rules and 20-bar breakout/reversal.
Adapt pullback to a rising/falling 20 EMA in a 50/200 trend. Trade first-hour
crosses of the first 15 minutes at London 08:00 and New York 08:00 local.
Use rolling 60-minute tick-weighted mids and failed breaks of prior 20-bar extremes.
Train models on the first 1,500 complete training observations per pair, using
30-minute returns and spreads, next-open through 15-minute labels, seed 42.
Freeze thresholds at 0.55/0.45. Missing models abstain.

Each entry gets ten independent sleeves: 15/30/60 minutes, EMA20, SMA50,
2R/3R, Wilder ATR14 x3, trailing ten bars, native (indicator exit or contrary
signal). Cap duration at 240 minutes. Initial stop max(5 pips, 3 horizon sigma)
using the incumbent absolute-move dispersion. Stops precede ambiguous targets.
One position per sleeve, 1,000 base units, 10,000 starting quote currency units.
Use next M1 bid/ask open, 0.25 pip adverse cost per side, executable-side OHLC
for barriers. No fabricated rollover rates. Flatten before 17:00 New York.
Record unresolved gaps separately. Random-direction controls seed 20261214,
same opportunities and exits. Also track gated breakout and flat. Record every
rejected breakout independently with a 15-minute counterfactual even if occupied.

Primary comparison is net daily P&L versus matched random direction under
15-minute exits. Other exits are exploratory. Require 30 trades per arm, 20
paired days and no unresolved gaps for inference. One-sided paired day bootstrap,
10,000 draws, Bonferroni over 105 primary comparisons. No profitability claims
before holdout closes. Dashboard uses quote currency separately per instrument.
