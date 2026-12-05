#!/usr/bin/env python3
"""
flowbot-replay — an honest EMA-crossover BACKTEST tool with a replay dashboard.

This is a backtest on historical public market data. It is NOT live trading,
it places no orders, needs no API keys, and its results are hypothetical:
past performance does not guarantee future results.

Data: Binance public klines API (no key required). The script tries
api.binance.com first and falls back to data-api.binance.vision (Binance's
public market-data mirror, same API) when the main host is unreachable.
Fetched candles are cached to cache/<SYMBOL>_<INTERVAL>.json so later runs
work offline.

Strategy (deliberately simple and fully documented in strategy constants
below): long-only EMA 9/21 crossover with a hard stop-loss and take-profit.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

# --------------------------------------------------------------------------
# Strategy constants — change these to experiment. Everything is documented
# here so the backtest is fully reproducible.
# --------------------------------------------------------------------------
EMA_FAST = 9                # fast EMA period
EMA_SLOW = 21               # slow EMA period
POSITION_NOTIONAL_USD = 2500.0   # fixed notional per trade (USD)
STOP_LOSS_PCT = 0.02        # hard stop: exit if price falls 2% from entry
TAKE_PROFIT_PCT = 0.04      # take-profit: exit if price rises 4% from entry
FEE_PCT_PER_SIDE = 0.001    # 0.1% fee charged on entry AND on exit
STARTING_BALANCE_USD = 10000.0   # starting equity for the equity curve

BINANCE_HOSTS = [
    "https://api.binance.com",
    "https://data-api.binance.vision",
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "cache")


# --------------------------------------------------------------------------
# Data fetching + cache
# --------------------------------------------------------------------------
def cache_path(symbol, interval):
    return os.path.join(CACHE_DIR, f"{symbol}_{interval}.json")


def fetch_klines(symbol, interval, limit):
    """Fetch klines from Binance public API. Returns list of candle dicts.

    Raises RuntimeError if every host fails.
    """
    query = f"/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
    errors = []
    for host in BINANCE_HOSTS:
        url = host + query
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "flowbot-replay/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            if isinstance(raw, dict) and "code" in raw:
                errors.append(f"{host}: API error {raw.get('code')} {raw.get('msg', '')}")
                continue
            return parse_klines(raw)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            errors.append(f"{host}: {exc}")
    raise RuntimeError("Could not fetch klines from Binance. " + " | ".join(errors))


def parse_klines(raw):
    """Convert Binance kline arrays to candle dicts."""
    candles = []
    for row in raw:
        candles.append({
            "open_time": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "close_time": int(row[6]),
        })
    return candles


def load_candles(symbol, interval, limit, offline=False):
    """Load candles: fetch fresh (and cache) unless offline; fall back to cache."""
    path = cache_path(symbol, interval)
    if not offline:
        try:
            candles = fetch_klines(symbol, interval, limit)
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(candles, fh)
            return candles, "live fetch"
        except RuntimeError as exc:
            if os.path.exists(path):
                print(f"Fetch failed ({exc}); falling back to cache.", file=sys.stderr)
            else:
                raise
    if not os.path.exists(path):
        raise RuntimeError(
            f"No cached data at {path} and fetching is unavailable/offline. "
            "Run once with an internet connection to populate the cache."
        )
    with open(path, encoding="utf-8") as fh:
        return json.load(fh), "cache"


# --------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------
def ema_series(values, period):
    """Exponential moving average aligned with `values`.

    Seeded with the SMA of the first `period` values; entries before the
    seed point are None.
    """
    if period <= 0:
        raise ValueError("period must be positive")
    result = [None] * len(values)
    if len(values) < period:
        return result
    k = 2.0 / (period + 1)
    seed = sum(values[:period]) / period
    result[period - 1] = seed
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        result[i] = prev
    return result


def crossover_up(fast_prev, slow_prev, fast_now, slow_now):
    """True when fast crosses from at/below slow to above slow."""
    if None in (fast_prev, slow_prev, fast_now, slow_now):
        return False
    return fast_prev <= slow_prev and fast_now > slow_now


def crossover_down(fast_prev, slow_prev, fast_now, slow_now):
    """True when fast crosses from at/above slow to below slow."""
    if None in (fast_prev, slow_prev, fast_now, slow_now):
        return False
    return fast_prev >= slow_prev and fast_now < slow_now


# --------------------------------------------------------------------------
# Backtest engine
# --------------------------------------------------------------------------
def trade_pnl(entry_price, exit_price, notional=POSITION_NOTIONAL_USD,
              fee_pct=FEE_PCT_PER_SIDE):
    """P&L for one long trade, fees deducted on both sides.

    Returns (pnl_usd, pnl_pct_of_notional).
    """
    qty = notional / entry_price
    gross = qty * (exit_price - entry_price)
    fees = notional * fee_pct + (qty * exit_price) * fee_pct
    pnl = gross - fees
    return pnl, (pnl / notional) * 100.0


def run_backtest(candles):
    """Run the EMA-crossover long-only backtest over `candles`.

    Rules:
    - Signal on candle i (using closes up to i); entry fills at candle i+1 open.
    - While in a trade, each candle is checked for stop-loss (-2%) and
      take-profit (+4%) using its low/high. If both trigger in one candle,
      the stop is assumed to hit first (conservative).
    - A downward crossover exits at the next candle's open.
    - A trade still open at the end is closed at the last close ("end").
    Returns (trades, equity_curve, stats).
    """
    closes = [c["close"] for c in candles]
    ema_fast = ema_series(closes, EMA_FAST)
    ema_slow = ema_series(closes, EMA_SLOW)

    trades = []
    equity = STARTING_BALANCE_USD
    equity_curve = [{"time": candles[0]["open_time"], "equity": equity}] if candles else []

    in_trade = False
    entry_price = None
    entry_time = None
    entry_index = None
    pending_entry = False   # crossover seen; enter at next candle open
    pending_exit = False    # downward crossover seen; exit at next candle open

    def close_trade(exit_price, exit_time, reason):
        nonlocal equity, in_trade, entry_price, entry_time, entry_index
        pnl, pnl_pct = trade_pnl(entry_price, exit_price)
        equity += pnl
        trades.append({
            "entry_time": entry_time,
            "entry_price": entry_price,
            "exit_time": exit_time,
            "exit_price": exit_price,
            "reason": reason,
            "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 4),
            "equity_after": round(equity, 2),
        })
        equity_curve.append({"time": exit_time, "equity": round(equity, 2)})
        in_trade = False
        entry_price = entry_time = entry_index = None

    for i, candle in enumerate(candles):
        # Fill pending orders at this candle's open.
        if pending_entry and not in_trade:
            in_trade = True
            entry_price = candle["open"]
            entry_time = candle["open_time"]
            entry_index = i
            pending_entry = False
        elif pending_exit and in_trade:
            close_trade(candle["open"], candle["open_time"], "signal")
            pending_exit = False

        # Intrabar stop / target checks (not on the entry candle itself).
        if in_trade and entry_index is not None and i > entry_index:
            stop_price = entry_price * (1 - STOP_LOSS_PCT)
            target_price = entry_price * (1 + TAKE_PROFIT_PCT)
            if candle["low"] <= stop_price:
                close_trade(stop_price, candle["close_time"], "stop")
            elif candle["high"] >= target_price:
                close_trade(target_price, candle["close_time"], "target")

        # Signals from this candle's close.
        if i > 0:
            if not in_trade and not pending_entry:
                if crossover_up(ema_fast[i - 1], ema_slow[i - 1], ema_fast[i], ema_slow[i]):
                    pending_entry = True
            elif in_trade:
                if crossover_down(ema_fast[i - 1], ema_slow[i - 1], ema_fast[i], ema_slow[i]):
                    pending_exit = True

    # Close any open trade at the final close.
    if in_trade and candles:
        close_trade(candles[-1]["close"], candles[-1]["close_time"], "end")

    stats = compute_stats(trades, equity_curve)
    return trades, equity_curve, stats


def compute_stats(trades, equity_curve):
    """Aggregate stats: totals, win rate, max drawdown (USD and %)."""
    total = len(trades)
    wins = sum(1 for t in trades if t["pnl_usd"] > 0)
    losses = sum(1 for t in trades if t["pnl_usd"] <= 0)
    total_pnl = round(sum(t["pnl_usd"] for t in trades), 2)
    win_rate = round((wins / total) * 100.0, 2) if total else 0.0

    max_dd_usd = 0.0
    max_dd_pct = 0.0
    peak = None
    for point in equity_curve:
        value = point["equity"]
        if peak is None or value > peak:
            peak = value
        dd = peak - value
        if dd > max_dd_usd:
            max_dd_usd = dd
        if peak and (dd / peak) * 100.0 > max_dd_pct:
            max_dd_pct = (dd / peak) * 100.0

    return {
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate,
        "total_pnl_usd": total_pnl,
        "starting_balance_usd": STARTING_BALANCE_USD,
        "ending_equity_usd": round(equity_curve[-1]["equity"], 2) if equity_curve else STARTING_BALANCE_USD,
        "max_drawdown_usd": round(max_dd_usd, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
    }


# --------------------------------------------------------------------------
# Dashboard generation
# --------------------------------------------------------------------------
def fmt_time(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def build_dashboard(results):
    """Render the single-file dark dashboard with embedded results JSON."""
    data_json = json.dumps(results)
    return DASHBOARD_TEMPLATE.replace("__RESULTS_JSON__", data_json)


DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FLOWBOT REPLAY — Backtest Dashboard</title>
<style>
  :root { --bg:#0b0e14; --panel:#12161f; --line:#232a38; --text:#d6deeb; --muted:#7f8ba3;
          --green:#2ee6a8; --red:#ff5c7a; --amber:#ffb454; --accent:#5ac8fa; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font-family:ui-monospace,Menlo,Consolas,monospace; }
  header { padding:16px 20px; border-bottom:1px solid var(--line); display:flex; flex-wrap:wrap; gap:12px; align-items:center; }
  h1 { font-size:20px; margin:0; letter-spacing:2px; }
  .badge { background:var(--amber); color:#111; font-weight:700; padding:4px 10px; border-radius:4px; font-size:13px; }
  .sub { color:var(--muted); font-size:13px; }
  main { padding:20px; max-width:1200px; margin:0 auto; }
  .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; margin-bottom:16px; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:14px; }
  .card .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:1px; }
  .card .value { font-size:26px; margin-top:6px; }
  .pos { color:var(--green); } .neg { color:var(--red); }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:16px; margin-bottom:16px; }
  canvas { width:100%; height:320px; display:block; }
  button { background:var(--accent); color:#04121f; border:0; padding:10px 18px; border-radius:6px;
           font:inherit; font-weight:700; cursor:pointer; }
  button:disabled { opacity:.5; cursor:default; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:right; padding:6px 8px; border-bottom:1px solid var(--line); }
  th:first-child, td:first-child { text-align:left; }
  th { color:var(--muted); font-weight:600; }
  .scroll { max-height:420px; overflow:auto; }
  footer { padding:16px 20px; color:var(--muted); font-size:12px; border-top:1px solid var(--line); }
  #replayStatus { color:var(--muted); margin-left:12px; font-size:13px; }
</style>
</head>
<body>
<header>
  <h1>FLOWBOT // REPLAY</h1>
  <span class="badge">BACKTEST / REPLAY — hypothetical, not live trading</span>
  <span class="sub" id="metaLine"></span>
</header>
<main>
  <div class="cards" id="cards"></div>
  <div class="panel">
    <div style="display:flex;align-items:center;margin-bottom:10px;">
      <button id="replayBtn">&#9654; REPLAY</button>
      <span id="replayStatus">Equity curve — press REPLAY to animate trade by trade.</span>
    </div>
    <canvas id="chart" width="1160" height="320"></canvas>
  </div>
  <div class="panel">
    <div class="scroll">
      <table>
        <thead><tr><th>#</th><th>Entry (UTC)</th><th>Entry $</th><th>Exit (UTC)</th><th>Exit $</th><th>Reason</th><th>P&amp;L $</th><th>P&amp;L %</th><th>Equity $</th></tr></thead>
        <tbody id="tradesBody"></tbody>
      </table>
    </div>
  </div>
</main>
<footer>
  Disclaimer: This dashboard shows a BACKTEST on historical public data. Results are hypothetical,
  include modelled fees, and do not represent live trading. Past performance does not guarantee future
  results. Educational only — not financial advice.
</footer>
<script>
const R = __RESULTS_JSON__;
const fmt$ = v => (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const fmtT = ms => new Date(ms).toISOString().slice(0,16).replace("T"," ") + " UTC";
document.getElementById("metaLine").textContent =
  R.symbol + " · " + R.interval + " · " + R.candles + " candles · generated " + R.generated_at;

const s = R.stats;
const cards = [
  ["Total P&L", fmt$(s.total_pnl_usd), s.total_pnl_usd >= 0 ? "pos" : "neg"],
  ["Win rate", s.win_rate_pct + "%", ""],
  ["Trades", s.total_trades + " (" + s.wins + "W / " + s.losses + "L)", ""],
  ["Max drawdown", fmt$(s.max_drawdown_usd) + " (" + s.max_drawdown_pct + "%)", "neg"],
  ["Ending equity", fmt$(s.ending_equity_usd), s.ending_equity_usd >= s.starting_balance_usd ? "pos" : "neg"],
];
document.getElementById("cards").innerHTML = cards.map(c =>
  '<div class="card"><div class="label">' + c[0] + '</div><div class="value ' + c[2] + '">' + c[1] + '</div></div>').join("");

const tbody = document.getElementById("tradesBody");
tbody.innerHTML = R.trades.map((t,i) =>
  "<tr><td>" + (i+1) + "</td><td>" + fmtT(t.entry_time) + "</td><td>" + t.entry_price.toFixed(2) +
  "</td><td>" + fmtT(t.exit_time) + "</td><td>" + t.exit_price.toFixed(2) + "</td><td>" + t.reason +
  '</td><td class="' + (t.pnl_usd >= 0 ? "pos" : "neg") + '">' + fmt$(t.pnl_usd) +
  '</td><td class="' + (t.pnl_pct >= 0 ? "pos" : "neg") + '">' + t.pnl_pct.toFixed(2) + "%</td><td>" +
  fmt$(t.equity_after) + "</td></tr>").join("");

const canvas = document.getElementById("chart");
const ctx = canvas.getContext("2d");
function drawCurve(upto) {
  const pts = R.equity_curve.slice(0, upto + 1);
  const W = canvas.width, H = canvas.height, pad = 40;
  ctx.clearRect(0, 0, W, H);
  if (pts.length < 1) return;
  const vals = R.equity_curve.map(p => p.equity);
  let min = Math.min(...vals), max = Math.max(...vals);
  if (min === max) { min -= 1; max += 1; }
  const x = i => pad + (W - pad*2) * (R.equity_curve.length <= 1 ? 0 : i / (R.equity_curve.length - 1));
  const y = v => H - pad - (H - pad*2) * ((v - min) / (max - min));
  ctx.strokeStyle = "#232a38"; ctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++) {
    const gv = min + (max - min) * g / 4, gy = y(gv);
    ctx.beginPath(); ctx.moveTo(pad, gy); ctx.lineTo(W - pad, gy); ctx.stroke();
    ctx.fillStyle = "#7f8ba3"; ctx.font = "11px monospace";
    ctx.fillText(fmt$(gv), 2, gy + 3);
  }
  ctx.strokeStyle = "#5ac8fa"; ctx.lineWidth = 2; ctx.beginPath();
  pts.forEach((p, i) => { i === 0 ? ctx.moveTo(x(i), y(p.equity)) : ctx.lineTo(x(i), y(p.equity)); });
  ctx.stroke();
  const last = pts[pts.length - 1];
  ctx.fillStyle = "#5ac8fa";
  ctx.beginPath(); ctx.arc(x(pts.length - 1), y(last.equity), 4, 0, Math.PI * 2); ctx.fill();
}
drawCurve(R.equity_curve.length - 1);

const btn = document.getElementById("replayBtn");
const status = document.getElementById("replayStatus");
btn.addEventListener("click", () => {
  btn.disabled = true;
  let i = 0;
  const total = R.equity_curve.length;
  const step = () => {
    drawCurve(i);
    status.textContent = "Replay: point " + (i + 1) + " / " + total +
      " — equity " + fmt$(R.equity_curve[i].equity);
    i++;
    if (i < total) { setTimeout(step, 220); }
    else { status.textContent = "Replay complete — final equity " + fmt$(R.equity_curve[total-1].equity); btn.disabled = false; }
  };
  step();
});
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(description="flowbot-replay: honest EMA-crossover backtest with replay dashboard")
    parser.add_argument("--symbol", default="BTCUSDT", help="Binance symbol (default BTCUSDT)")
    parser.add_argument("--interval", default="1h", help="Candle interval (default 1h)")
    parser.add_argument("--limit", type=int, default=1000, help="Number of candles (default 1000, max 1000)")
    parser.add_argument("--offline", action="store_true", help="Use cached candles only; never fetch")
    args = parser.parse_args(argv)

    try:
        candles, source = load_candles(args.symbol, args.interval, args.limit, offline=args.offline)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    trades, equity_curve, stats = run_backtest(candles)

    results = {
        "symbol": args.symbol,
        "interval": args.interval,
        "candles": len(candles),
        "data_source": source,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "strategy": {
            "ema_fast": EMA_FAST,
            "ema_slow": EMA_SLOW,
            "position_notional_usd": POSITION_NOTIONAL_USD,
            "stop_loss_pct": STOP_LOSS_PCT * 100,
            "take_profit_pct": TAKE_PROFIT_PCT * 100,
            "fee_pct_per_side": FEE_PCT_PER_SIDE * 100,
            "starting_balance_usd": STARTING_BALANCE_USD,
        },
        "stats": stats,
        "trades": trades,
        "equity_curve": equity_curve,
    }

    results_path = os.path.join(BASE_DIR, "results.json")
    with open(results_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2)

    dashboard_path = os.path.join(BASE_DIR, "dashboard.html")
    with open(dashboard_path, "w", encoding="utf-8") as fh:
        fh.write(build_dashboard(results))

    print(f"Backtest complete ({args.symbol} {args.interval}, {len(candles)} candles, data: {source})")
    print(f"  Trades:        {stats['total_trades']}  (wins {stats['wins']}, losses {stats['losses']})")
    print(f"  Win rate:      {stats['win_rate_pct']}%")
    print(f"  Total P&L:     ${stats['total_pnl_usd']:,.2f}")
    print(f"  Ending equity: ${stats['ending_equity_usd']:,.2f} (start ${stats['starting_balance_usd']:,.2f})")
    print(f"  Max drawdown:  ${stats['max_drawdown_usd']:,.2f} ({stats['max_drawdown_pct']}%)")
    print(f"  Wrote: {results_path}")
    print(f"  Wrote: {dashboard_path}")
    print("  NOTE: hypothetical backtest results — not live trading, not financial advice.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
