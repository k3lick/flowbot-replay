"""Unit tests for flowbot.py — run: python3 -m unittest discover -s tests -v"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import flowbot


def make_candle(open_time, o, h, l, c):
    return {
        "open_time": open_time,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": 1.0,
        "close_time": open_time + 3599999,
    }


def flat_candles(n, price=100.0):
    return [make_candle(i * 3600000, price, price, price, price) for i in range(n)]


class TestEMA(unittest.TestCase):
    def test_ema_seed_is_sma(self):
        values = [1, 2, 3, 4, 5]
        ema = flowbot.ema_series(values, 3)
        self.assertIsNone(ema[0])
        self.assertIsNone(ema[1])
        self.assertAlmostEqual(ema[2], 2.0)  # SMA of 1,2,3

    def test_ema_recurrence(self):
        values = [1, 2, 3, 4, 5]
        ema = flowbot.ema_series(values, 3)
        k = 2.0 / 4
        expected_3 = 4 * k + 2.0 * (1 - k)
        self.assertAlmostEqual(ema[3], expected_3)

    def test_ema_too_short(self):
        ema = flowbot.ema_series([1, 2], 5)
        self.assertEqual(ema, [None, None])

    def test_ema_bad_period(self):
        with self.assertRaises(ValueError):
            flowbot.ema_series([1, 2, 3], 0)


class TestCrossover(unittest.TestCase):
    def test_cross_up(self):
        self.assertTrue(flowbot.crossover_up(9.0, 10.0, 11.0, 10.0))

    def test_no_cross_up_when_already_above(self):
        self.assertFalse(flowbot.crossover_up(11.0, 10.0, 12.0, 10.0))

    def test_cross_down(self):
        self.assertTrue(flowbot.crossover_down(11.0, 10.0, 9.0, 10.0))

    def test_none_safe(self):
        self.assertFalse(flowbot.crossover_up(None, 10.0, 11.0, 10.0))
        self.assertFalse(flowbot.crossover_down(11.0, None, 9.0, 10.0))


class TestPnl(unittest.TestCase):
    def test_pnl_with_fees(self):
        # $2500 at 100 -> 25 units. Exit at 110: gross = 250.
        # Fees: entry 2.50 + exit 2750*0.001 = 2.75 -> total 5.25. Net 244.75.
        pnl, pct = flowbot.trade_pnl(100.0, 110.0)
        self.assertAlmostEqual(pnl, 244.75, places=2)
        self.assertAlmostEqual(pct, 9.79, places=2)

    def test_pnl_loss(self):
        pnl, pct = flowbot.trade_pnl(100.0, 98.0)
        # gross = -50; fees = 2.50 + 2450*0.001 = 4.95 -> -54.95
        self.assertAlmostEqual(pnl, -54.95, places=2)
        self.assertLess(pct, 0)

    def test_pnl_flat_price_still_pays_fees(self):
        pnl, _ = flowbot.trade_pnl(100.0, 100.0)
        self.assertAlmostEqual(pnl, -5.0, places=2)


class TestBacktestExits(unittest.TestCase):
    def _rising_then(self, tail, step=0.2):
        """30 flat candles then a gentle rise (forces a fast>slow cross without
        hitting the +4% target), then `tail`."""
        candles = flat_candles(30, 100.0)
        price = 100.0
        for i in range(30, 45):
            price += step
            candles.append(make_candle(i * 3600000, price - step, price, price - step, price))
        base = len(candles)
        for j, c in enumerate(tail):
            c["open_time"] = (base + j) * 3600000
            c["close_time"] = c["open_time"] + 3599999
            candles.append(c)
        return candles

    def test_take_profit_exit(self):
        # After entry (~101), spike high enough to hit +4% target.
        tail = [make_candle(0, 103.0, 130.0, 102.0, 120.0)]
        trades, _, _ = flowbot.run_backtest(self._rising_then(tail))
        self.assertTrue(any(t["reason"] == "target" for t in trades))

    def test_stop_loss_exit(self):
        # After entry (~101), drop low enough to hit -2% stop.
        tail = [make_candle(0, 103.0, 104.0, 90.0, 91.0)]
        trades, _, _ = flowbot.run_backtest(self._rising_then(tail))
        self.assertTrue(any(t["reason"] == "stop" for t in trades))

    def test_no_trades_on_flat_market(self):
        trades, curve, stats = flowbot.run_backtest(flat_candles(60, 100.0))
        self.assertEqual(trades, [])
        self.assertEqual(stats["total_trades"], 0)
        self.assertEqual(stats["total_pnl_usd"], 0.0)

    def test_open_trade_closed_at_end(self):
        trades, _, _ = flowbot.run_backtest(self._rising_then([]))
        # Rising series should produce at least one trade, closed by signal or end.
        self.assertGreaterEqual(len(trades), 1)
        self.assertIn(trades[-1]["reason"], ("signal", "end", "target", "stop"))


class TestStats(unittest.TestCase):
    def test_stats_aggregation(self):
        trades = [
            {"pnl_usd": 100.0},
            {"pnl_usd": -50.0},
            {"pnl_usd": 25.0},
            {"pnl_usd": -10.0},
        ]
        curve = [
            {"time": 0, "equity": 10000.0},
            {"time": 1, "equity": 10100.0},
            {"time": 2, "equity": 10050.0},
            {"time": 3, "equity": 10075.0},
            {"time": 4, "equity": 10065.0},
        ]
        stats = flowbot.compute_stats(trades, curve)
        self.assertEqual(stats["total_trades"], 4)
        self.assertEqual(stats["wins"], 2)
        self.assertEqual(stats["losses"], 2)
        self.assertEqual(stats["win_rate_pct"], 50.0)
        self.assertEqual(stats["total_pnl_usd"], 65.0)
        self.assertEqual(stats["ending_equity_usd"], 10065.0)
        self.assertEqual(stats["max_drawdown_usd"], 50.0)

    def test_stats_empty(self):
        stats = flowbot.compute_stats([], [])
        self.assertEqual(stats["total_trades"], 0)
        self.assertEqual(stats["win_rate_pct"], 0.0)
        self.assertEqual(stats["max_drawdown_usd"], 0.0)


class TestParseKlines(unittest.TestCase):
    def test_parse(self):
        raw = [[1700000000000, "100.0", "110.0", "90.0", "105.0", "12.5", 1700003599999]]
        candles = flowbot.parse_klines(raw)
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0]["open"], 100.0)
        self.assertEqual(candles[0]["close"], 105.0)
        self.assertEqual(candles[0]["open_time"], 1700000000000)


if __name__ == "__main__":
    unittest.main()
