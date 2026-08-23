from unittest import TestCase

from veles_intraday.metrics import atr_pct, quantile, return_correlation
from veles_intraday.models import Candle


def candle(i, close, volume=100.0, trades=10):
    return Candle(i * 60_000, close, close * 1.01, close * 0.99, close, volume, trades)


class MetricTests(TestCase):
    def test_atr_pct_uses_completed_ranges(self):
        values = tuple(candle(i, 100.0) for i in range(20))
        self.assertAlmostEqual(atr_pct(values, period=14), 2.0, places=6)

    def test_quantile_interpolates(self):
        self.assertAlmostEqual(quantile([1.0, 2.0, 3.0, 4.0], 0.80), 3.4)

    def test_return_correlation_detects_same_returns(self):
        left = [100.0, 101.0, 99.0, 102.0, 103.0]
        right = [200.0, 202.0, 198.0, 204.0, 206.0]
        self.assertAlmostEqual(return_correlation(left, right, minimum_returns=4), 1.0)

    def test_return_correlation_requires_history(self):
        self.assertIsNone(return_correlation([1.0, 2.0], [2.0, 3.0], minimum_returns=2))
