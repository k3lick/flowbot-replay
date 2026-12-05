# flowbot-replay

An honest trading-bot **backtest** tool with a replay dashboard, inspired by the
"FLOW BOT" replay dashboards circulating on social media — but built to be
transparent about what it is: a backtest on real historical data, clearly
labelled hypothetical, with no live trading and no performance claims.

## What it does

- Fetches historical candles from the **Binance public klines API** (no API key
  needed). Tries `api.binance.com` first, falls back to
  `data-api.binance.vision` (Binance's public market-data mirror). Candles are
  cached locally (`cache/`) so the tool works offline after the first fetch.
- Runs a simple, fully documented strategy: **long-only EMA 9/21 crossover**
  with a fixed $2,500 position, a hard **-2% stop-loss** and **+4%
  take-profit**, and **0.1% fees per side** deducted honestly. All constants
  sit at the top of `flowbot.py` so you can change them and re-run.
- Writes `results.json` and a single-file dark terminal-style
  `dashboard.html`: equity curve, stats cards (total P&L, win rate, trades,
  max drawdown), a trade-by-trade table, and a **REPLAY** button that animates
  the equity curve trade by trade. The dashboard carries a big
  "BACKTEST / REPLAY — hypothetical, not live trading" badge and a disclaimer.

## Honest limitations — read this

- **A backtest is not live trading.** Results are hypothetical: they use
  historical prices with modelled fees, assume fills at candle opens/stop/target
  prices, and ignore slippage, liquidity, latency, and partial fills.
- Past performance — real or backtested — **does not guarantee future results**.
- The strategy is intentionally simple. It is an educational starting point for
  learning how backtests work, not a money-making system and not financial advice.
- If the numbers look great, be suspicious — that is exactly what this tool is
  for: checking claims against real data with the assumptions in plain sight.

## Requirements

- Python 3.8+ (standard library only — nothing to pip install)
- Internet access for the first data fetch (then the cache is used)

## Install and run

### Linux (bash)

```bash
git clone https://github.com/k3lick/flowbot-replay.git
cd flowbot-replay
python3 flowbot.py
```

Then open `dashboard.html` in your browser.

### macOS

```bash
git clone https://github.com/k3lick/flowbot-replay.git
cd flowbot-replay
python3 flowbot.py
```

Then open `dashboard.html` in your browser.

### Windows (PowerShell)

```powershell
git clone https://github.com/k3lick/flowbot-replay.git
cd flowbot-replay
python flowbot.py
```

Then open `dashboard.html` in your browser.

## Options

```bash
python3 flowbot.py --symbol ETHUSDT --interval 4h --limit 1000
python3 flowbot.py --offline          # use cached candles only
```

| Flag | Default | Meaning |
|------|---------|---------|
| `--symbol` | `BTCUSDT` | Binance trading pair |
| `--interval` | `1h` | Candle interval (e.g. `15m`, `1h`, `4h`, `1d`) |
| `--limit` | `1000` | Number of candles to fetch (Binance max: 1000) |
| `--offline` | off | Skip fetching; use the local cache only |

## Run the tests

### Linux (bash)

```bash
python3 -m unittest discover -s tests -v
```

### macOS

```bash
python3 -m unittest discover -s tests -v
```

### Windows (PowerShell)

```powershell
python -m unittest discover -s tests -v
```

## How the strategy works

1. Compute EMA(9) and EMA(21) on candle closes.
2. When EMA(9) crosses **above** EMA(21), enter long at the next candle's open
   with a fixed $2,500 notional.
3. While in a trade: exit at **-2%** (stop-loss) or **+4%** (take-profit) if the
   candle's low/high reaches those levels (stop wins if both trigger in one
   candle — the conservative assumption), or exit at the next open when EMA(9)
   crosses **below** EMA(21).
4. Fees of 0.1% are charged on entry and exit. Any trade still open at the end
   of the data is closed at the final close.

## Licence

MIT — see `LICENSE` if present, otherwise treat as MIT.
