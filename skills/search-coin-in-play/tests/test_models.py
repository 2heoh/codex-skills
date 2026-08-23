import json
import math
import tempfile
import unittest
from pathlib import Path

from pump_finder.models import CandidateSeries


def valid_fixture() -> dict:
    candle = {
        "open_time": 1_722_729_600_000,
        "open": 0.30,
        "high": 0.32,
        "low": 0.29,
        "close": 0.31,
        "quote_volume": 1_000_000.0,
        "trade_count": 1200,
        "taker_buy_quote_volume": 550_000.0,
    }
    return {
        "snapshot": {
            "symbol": "CYS",
            "exchange": "binance",
            "contract": "CYSUSDT",
            "bid": 0.309,
            "ask": 0.311,
            "quote_volume_24h": 25_000_000.0,
            "funding": 0.0001,
            "observed_at": 1_722_733_200_000,
        },
        "candles_15m": [candle, {**candle, "open_time": candle["open_time"] + 900_000}],
        "candles_1h": [candle, {**candle, "open_time": candle["open_time"] + 3_600_000}],
        "candles_4h": [candle, {**candle, "open_time": candle["open_time"] + 14_400_000}],
        "sources": ["binance"],
    }


class CandidateSeriesFixtureTests(unittest.TestCase):
    def write_fixture(self, payload: dict) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "fixture.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_loads_three_timeframes_and_sources(self):
        series = CandidateSeries.from_fixture(self.write_fixture(valid_fixture()))

        self.assertEqual("CYS", series.snapshot.symbol)
        self.assertEqual("CYSUSDT", series.snapshot.contract)
        self.assertEqual(2, len(series.candles_15m))
        self.assertEqual(("binance",), series.sources)
        self.assertEqual(1200, series.candles_1h[0].trade_count)
        self.assertEqual(550_000.0, series.candles_1h[0].taker_buy_quote_volume)

    def test_rejects_non_increasing_candle_times(self):
        payload = valid_fixture()
        payload["candles_1h"][1]["open_time"] = payload["candles_1h"][0]["open_time"]

        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            CandidateSeries.from_fixture(self.write_fixture(payload))

    def test_rejects_non_finite_prices(self):
        payload = valid_fixture()
        payload["candles_4h"][0]["close"] = math.inf

        with self.assertRaisesRegex(ValueError, "finite positive"):
            CandidateSeries.from_fixture(self.write_fixture(payload))

    def test_rejects_invalid_ohlc_range(self):
        payload = valid_fixture()
        payload["candles_15m"][0]["high"] = 0.305

        with self.assertRaisesRegex(ValueError, "OHLC range"):
            CandidateSeries.from_fixture(self.write_fixture(payload))

    def test_rejects_invalid_activity_fields(self):
        negative_trades = valid_fixture()
        negative_trades["candles_1h"][0]["trade_count"] = -1
        with self.assertRaisesRegex(ValueError, "trade count"):
            CandidateSeries.from_fixture(self.write_fixture(negative_trades))

        excessive_taker_buy = valid_fixture()
        excessive_taker_buy["candles_1h"][0]["taker_buy_quote_volume"] = 1_000_001.0
        with self.assertRaisesRegex(ValueError, "taker-buy"):
            CandidateSeries.from_fixture(self.write_fixture(excessive_taker_buy))

    def test_rejects_invalid_snapshot_market_fields(self):
        payload = valid_fixture()
        payload["snapshot"]["ask"] = 0.20

        with self.assertRaisesRegex(ValueError, "bid/ask"):
            CandidateSeries.from_fixture(self.write_fixture(payload))


if __name__ == "__main__":
    unittest.main()
