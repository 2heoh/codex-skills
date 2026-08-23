import unittest

from pump_finder import metrics as metrics_module

from pump_finder.metrics import (
    green_volume_share,
    higher_low_ratio,
    impulse_retention,
    median_true_range_pct,
    relative_volume,
    return_pct,
    upper_wick_ratio,
)
from pump_finder.models import Candle


def candle(
    open_time: int,
    open_: float,
    high: float,
    low: float,
    close: float,
    volume: float,
    trades: int | None = None,
    taker_buy_volume: float | None = None,
) -> Candle:
    return Candle(
        open_time,
        open_,
        high,
        low,
        close,
        volume,
        trade_count=trades,
        taker_buy_quote_volume=taker_buy_volume,
    )


class MetricsTests(unittest.TestCase):
    def test_relative_trade_count_compares_each_coin_with_its_own_baseline(self):
        metric = getattr(metrics_module, "relative_trade_count", None)
        self.assertIsNotNone(metric)
        values = [
            candle(index, 100, 101, 99, 100, 1_000, trades=100)
            for index in range(6)
        ]
        values.extend(
            candle(index, 100, 101, 99, 100, 1_000, trades=300)
            for index in range(6, 8)
        )

        self.assertEqual(3.0, metric(values, recent=2, baseline_window=6))

    def test_relative_volatility_compares_recent_range_with_previous_range(self):
        metric = getattr(metrics_module, "relative_volatility", None)
        self.assertIsNotNone(metric)
        values = [candle(index, 100, 101, 99, 100, 1_000) for index in range(6)]
        values.extend(candle(index, 100, 102, 98, 100, 1_000) for index in range(6, 8))

        self.assertEqual(2.0, metric(values, recent=2, baseline_window=6))

    def test_taker_buy_share_uses_actual_aggressive_buy_quote_volume(self):
        metric = getattr(metrics_module, "taker_buy_share", None)
        self.assertIsNotNone(metric)
        values = [
            candle(index, 100, 101, 99, 100, 100, trades=10, taker_buy_volume=60)
            for index in range(2)
        ]

        self.assertEqual(0.6, metric(values, recent=2))

    def test_post_impulse_balance_requires_contraction_and_upper_half_hold(self):
        metric = getattr(metrics_module, "holds_post_impulse_balance", None)
        self.assertIsNotNone(metric)
        values = [candle(index, 100, 101, 99, 100, 1_000) for index in range(6)]
        self.assertFalse(metric(values, lookback=10, minimum_bars=2))
        values.append(candle(6, 100, 111, 99, 110, 5_000))
        values.extend(
            candle(index, close, close + 0.8, close - 0.8, close, 1_500)
            for index, close in enumerate((109.0, 108.5, 109.5, 110.0), start=7)
        )

        self.assertTrue(metric(values, lookback=10, minimum_bars=2))
        broken = [*values[:-1], candle(10, 104, 105, 103, 104, 1_500)]
        self.assertFalse(metric(broken, lookback=10, minimum_bars=2))

    def test_return_correlation_detects_same_and_opposite_daily_moves(self):
        correlation = getattr(metrics_module, "return_correlation", None)
        self.assertIsNotNone(correlation)

        self.assertAlmostEqual(1.0, correlation([100, 110, 99, 118.8], [200, 220, 198, 237.6]))
        self.assertAlmostEqual(-1.0, correlation([100, 110, 99, 118.8], [200, 180, 198, 158.4]))

    def test_return_correlation_requires_fourteen_paired_returns(self):
        correlation = getattr(metrics_module, "return_correlation", None)
        self.assertIsNotNone(correlation)

        self.assertIsNone(correlation([100] * 14, [200] * 14, minimum_returns=14))

    def test_relative_volume_compares_recent_medians(self):
        self.assertEqual(2.0, relative_volume([100.0] * 66 + [200.0] * 6, recent=6))

    def test_relative_volume_uses_only_previous_sixty_six_hours(self):
        volumes = [10_000.0] * 100 + [100.0] * 66 + [200.0] * 6

        self.assertEqual(2.0, relative_volume(volumes, recent=6))

    def test_relative_volume_requires_a_baseline(self):
        with self.assertRaisesRegex(ValueError, "volume history"):
            relative_volume([100.0] * 6, recent=6)

    def test_return_pct_uses_requested_period(self):
        candles = [candle(i, p, p, p, p, 1.0) for i, p in enumerate([100.0, 105.0, 110.0])]
        self.assertAlmostEqual(10.0, return_pct(candles, periods=2))

    def test_impulse_retention_detects_more_than_half_loss(self):
        self.assertAlmostEqual(0.4, impulse_retention([100.0, 102.0, 110.0, 106.0, 104.0]))

    def test_higher_low_ratio_rewards_rising_pivots(self):
        lows = [10.0, 12.0, 11.0, 14.0, 13.0, 16.0, 15.0, 17.0]
        self.assertGreater(higher_low_ratio(lows, pivot_width=1), 0.65)

    def test_wicks_range_and_green_volume_have_literal_values(self):
        candles = [
            candle(1, 10.0, 13.0, 9.0, 12.0, 300.0),
            candle(2, 12.0, 13.0, 10.0, 11.0, 100.0),
        ]
        self.assertAlmostEqual(2.0 / 7.0, upper_wick_ratio(candles))
        self.assertAlmostEqual(0.75, green_volume_share(candles))
        self.assertAlmostEqual(30.3030303, median_true_range_pct(candles), places=6)


if __name__ == "__main__":
    unittest.main()
