from unittest import TestCase

from veles_intraday.models import Candle, AnalysisRequest, validate_candles


class ModelTests(TestCase):
    def test_request_preserves_deposit_and_unknown_leverage(self):
        request = AnalysisRequest(symbol="pol", deposit=100.0)
        self.assertEqual(request.symbol, "POLUSDT")
        self.assertEqual(request.deposit, 100.0)
        self.assertIsNone(request.leverage)

    def test_rejects_unordered_candles(self):
        candles = (
            Candle(60000, 1.0, 1.1, 0.9, 1.0, 1000.0, 100),
            Candle(0, 1.0, 1.1, 0.9, 1.0, 1000.0, 100),
        )
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            validate_candles(candles, interval_ms=60000, minimum_count=2)

    def test_rejects_invalid_ohlc(self):
        candles = (Candle(0, 1.0, 0.9, 0.8, 1.0, 1000.0, 100),)
        with self.assertRaisesRegex(ValueError, "OHLC"):
            validate_candles(candles, interval_ms=60000, minimum_count=1)

    def test_rejects_candles_not_aligned_to_the_utc_interval(self):
        candles = (
            Candle(1, 1.0, 1.1, 0.9, 1.0, 1000.0, 100),
            Candle(60_001, 1.0, 1.1, 0.9, 1.0, 1000.0, 100),
        )
        with self.assertRaisesRegex(ValueError, "aligned"):
            validate_candles(candles, interval_ms=60_000, minimum_count=2)
