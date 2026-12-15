# Collecting FX forward evidence

The [registered protocol](FX_LAB.md) is separate from the running bot.
This process only reads OANDA practice candles. It never needs an account ID
or order permission. Run one writer per private evidence directory, outside
the checkout. Use Python 3.11+, the existing private OANDA_API_TOKEN and
a fresh environment. Keep dependency versions fixed for the entire cohort.
The lab-specific requirements select the LightGBM build used in local tests.

```sh
python -m pip install -r requirements-fx-lab.txt
python run_fx_lab.py /path/to/private/lab --mode watch
python run_fx_lab.py /path/to/private/lab --mode report
```

The default mode performs one poll. Use --pairs EUR_USD GBP_USD to restrict
the seven-pair default. Once mode returns nonzero on a failed pair. Watch
retries next minute. Stop with Ctrl+C. Resume with the same directory and
code. An altered protocol or engine requires a fresh directory. No automatic
restart into a new study after day 56. Never commit the directory or serve it
publicly. Back up lab.sqlite with SQLite's online backup API.

The first successful poll warms indicators from the recent eight-hour window
and scores only the last completed minute. Subsequent polls recover intervening
completed bars. Missing or revised candles never get silently interpolated.
Gaps archive affected positions as unresolved and require 240 contiguous bars
to warm up again. The ledger records normalized bid/ask candles, not tokens.
Signals use midpoint approximations from bid/ask extremes. VWAP uses tick
counts, not centralized traded volume. The model fit is rebuilt from the same
first 1,500 training observations on restart. Missing model probabilities
indicate abstention. Keep the software environment unchanged across restarts.

Open dashboard/index.html locally. Watch refreshes files every 15 minutes.
Refresh the browser to see updates. Select a row for costs, daily realized
P&L, regime and session attribution. The charts show daily closing realized
balances. Drawdown is realized peak-to-trough. Open P&L marks to executable
side before exit slippage. Spread costs are estimates based on minute opens,
already reflected in execution prices. Quote currency totals cannot be added
across pairs. Rejected signals can overlap. Their aggregate is a diagnostic,
not an investable portfolio. Rollover blackout and insufficient warmup prevent
simulated entries. An early stop can close either member of a matched pair.
Both must be flat before admitting their next shared opportunity.

The gated shadow approximates the incumbent EV using closed spreads and
pip-normalized costs. It cannot reproduce the bot's quote latency or risk checks.
Optionally add --practice-ledger /path/to/existing/bot/state to read the
incumbent's state.sqlite and ledger.sqlite in read-only mode. Fill statistics
cover all matched incumbent breakout entry records, separately from the
shadow cohort. This option cannot enable orders. Forward holdout results are
hidden from the dashboard until closure, but the private SQLite file contains
raw observations. Preserve the blind by keeping that file restricted.

Run both repository test suites from the root.

```sh
python -m unittest discover -s tests -v
python -m unittest test_mean_reversion_research test_mean_reversion_replay test_mean_reversion_ledger test_mean_reversion_integration -v
```
