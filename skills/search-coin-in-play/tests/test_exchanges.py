import unittest
import time
from urllib.parse import urlparse

from pump_finder.exchanges import (
    BinanceAdapter,
    HttpStatusError,
    JsonHttpClient,
)


class FixtureHttp:
    def __init__(self, responses):
        self.responses = responses

    def get_json(self, url, params=None):
        key = urlparse(url).path
        response = self.responses[key]
        return response(params) if callable(response) else response


class SequenceTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def __call__(self, url, timeout):
        response = self.responses[self.calls]
        self.calls += 1
        if isinstance(response, Exception):
            raise response
        return response


def neutral_hourly_klines(params=None):
    current_hour = int(time.time() * 1000) // 3_600_000 * 3_600_000
    start = current_hour - 72 * 3_600_000
    return [
        [
            start + index * 3_600_000,
            "1.0", "1.01", "0.99", "1.0", "10", 0, "1000", 100, "5", "550", "0",
        ]
        for index in range(73)
    ]


class ExchangeAdapterTests(unittest.TestCase):
    def test_binance_discovery_reports_partial_relative_prescan_failure(self):
        symbols = [
            {"symbol": f"{name}USDT", "baseAsset": name, "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"}
            for name in ("GOOD", "BAD")
        ]
        tickers = [
            {"symbol": f"{name}USDT", "quoteVolume": "20000000", "priceChangePercent": "5", "highPrice": "1.1", "lowPrice": "1.0", "count": 10000}
            for name in ("GOOD", "BAD")
        ]

        def partial_klines(params):
            if params["symbol"] == "BADUSDT":
                raise RuntimeError("rate limited")
            return neutral_hourly_klines(params)

        adapter = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": symbols},
            "/fapi/v1/ticker/24hr": tickers,
            "/fapi/v1/klines": partial_klines,
        }))

        adapter.active_symbols(2)

        self.assertTrue(any("1/2" in item and "BAD" in item for item in adapter.discovery_warnings))

    def test_binance_discovery_fails_if_every_relative_prescan_fails(self):
        symbols = [
            {"symbol": "BADUSDT", "baseAsset": "BAD", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"}
        ]
        tickers = [
            {"symbol": "BADUSDT", "quoteVolume": "20000000", "priceChangePercent": "5", "highPrice": "1.1", "lowPrice": "1.0", "count": 10000}
        ]
        adapter = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": symbols},
            "/fapi/v1/ticker/24hr": tickers,
            "/fapi/v1/klines": lambda params: (_ for _ in ()).throw(RuntimeError("rate limited")),
        }))

        with self.assertRaisesRegex(RuntimeError, "all relative-activity pre-scans failed"):
            adapter.active_symbols(1)

    def test_binance_discovery_promotes_relative_activity_before_final_cutoff(self):
        names = ("FAST1", "FAST2", "FAST3", "RELATIVE")
        symbols = [
            {
                "symbol": f"{name}USDT",
                "baseAsset": name,
                "quoteAsset": "USDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
            }
            for name in names
        ]
        tickers = [
            {
                "symbol": f"{name}USDT",
                "quoteVolume": "30000000" if name != "RELATIVE" else "11000000",
                "priceChangePercent": str(change),
                "highPrice": "1.10",
                "lowPrice": "1.00",
                "count": 100_000 if name != "RELATIVE" else 5_000,
                "closeTime": 1_800_000_000_000,
            }
            for name, change in zip(names, (40, 30, 20, 4))
        ]

        def klines(params):
            relative = params["symbol"] == "RELATIVEUSDT"
            rows = []
            for index in range(73):
                recent = index >= 66
                multiplier = 8 if relative and recent else 1
                spread = 0.08 if relative and recent else 0.01
                rows.append([
                    1_799_737_200_000 + index * 3_600_000,
                    "1.0", str(1.0 + spread), str(1.0 - spread), "1.0", "10",
                    0, str(1000 * multiplier), 100 * multiplier, "5",
                    str(550 * multiplier), "0",
                ])
            return rows

        adapter = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": symbols},
            "/fapi/v1/ticker/24hr": tickers,
            "/fapi/v1/klines": klines,
        }))

        selected = adapter.active_symbols(3)

        self.assertIn("RELATIVE", selected)

    def test_binance_discovery_includes_trade_and_range_activity_not_only_price_leaders(self):
        symbols = [
            {
                "symbol": f"{name}USDT",
                "baseAsset": name,
                "quoteAsset": "USDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
            }
            for name in ("FAST1", "FAST2", "FAST3", "ACTIVITY")
        ]
        tickers = [
            {"symbol": "FAST1USDT", "quoteVolume": "30000000", "priceChangePercent": "40", "highPrice": "1.40", "lowPrice": "1.00", "count": 10_000},
            {"symbol": "FAST2USDT", "quoteVolume": "30000000", "priceChangePercent": "30", "highPrice": "1.30", "lowPrice": "1.00", "count": 9_000},
            {"symbol": "FAST3USDT", "quoteVolume": "30000000", "priceChangePercent": "20", "highPrice": "1.20", "lowPrice": "1.00", "count": 8_000},
            {"symbol": "ACTIVITYUSDT", "quoteVolume": "40000000", "priceChangePercent": "4", "highPrice": "1.80", "lowPrice": "1.00", "count": 1_000_000},
        ]
        adapter = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": symbols},
            "/fapi/v1/ticker/24hr": tickers,
            "/fapi/v1/klines": neutral_hourly_klines,
        }))

        selected = adapter.active_symbols(3)

        self.assertIn("ACTIVITY", selected)

    def test_json_client_retries_429_twice_then_returns(self):
        transport = SequenceTransport([HttpStatusError(429), HttpStatusError(429), {"ok": True}])
        client = JsonHttpClient(transport=transport, sleeper=lambda _: None)

        self.assertEqual({"ok": True}, client.get_json("https://example.test/data", {"symbol": "CYS"}))
        self.assertEqual(3, transport.calls)

    def test_binance_normalizes_perpetual_snapshot_and_oldest_first_candles(self):
        http = FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": [
                {"symbol": "CYSUSDT", "baseAsset": "CYS", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"},
                {"symbol": "OLDUSDT", "baseAsset": "OLD", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "CLOSE"},
            ]},
            "/fapi/v1/ticker/24hr": {"quoteVolume": "25000000", "priceChangePercent": "12.5", "closeTime": 1_722_733_200_000},
            "/fapi/v1/ticker/bookTicker": {"bidPrice": "1.20", "askPrice": "1.21", "time": 1_722_733_200_000},
            "/fapi/v1/premiumIndex": {"lastFundingRate": "0.0001", "time": 1_722_733_200_000},
            "/fapi/v1/klines": [
                [1000, "1.0", "1.2", "0.9", "1.1", "10", 1999, "1000", 120, "6", "600", "0"],
                [2000, "1.1", "1.3", "1.0", "1.2", "20", 2999, "2000", 240, "13", "1300", "0"],
            ],
        })
        adapter = BinanceAdapter(http)

        contracts = adapter.list_perpetuals()
        snapshot = adapter.snapshot(contracts["CYS"])
        candles = adapter.candles(contracts["CYS"], "1h", 2)

        self.assertEqual("CYSUSDT", contracts["CYS"].contract)
        self.assertNotIn("OLD", contracts)
        self.assertEqual(25_000_000.0, snapshot.quote_volume_24h)
        self.assertEqual(0.0001, snapshot.funding)
        self.assertEqual([1000, 2000], [item.open_time for item in candles])
        self.assertEqual(2000.0, candles[-1].quote_volume)
        self.assertEqual(240, getattr(candles[-1], "trade_count", None))
        self.assertEqual(1300.0, getattr(candles[-1], "taker_buy_quote_volume", None))

    def test_binance_keeps_liquid_early_activity_below_two_percent(self):
        binance = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": [
                {"symbol": "CYSUSDT", "baseAsset": "CYS", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"},
                {"symbol": "EARLYUSDT", "baseAsset": "EARLY", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"},
                {"symbol": "LOWUSDT", "baseAsset": "LOW", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"},
            ]},
            "/fapi/v1/ticker/24hr": [
                {"symbol": "CYSUSDT", "quoteVolume": "25000000", "priceChangePercent": "12", "highPrice": "1.20", "lowPrice": "1.00", "count": 50_000},
                {"symbol": "EARLYUSDT", "quoteVolume": "22000000", "priceChangePercent": "1", "highPrice": "1.10", "lowPrice": "1.00", "count": 80_000},
                {"symbol": "LOWUSDT", "quoteVolume": "1000000", "priceChangePercent": "30", "highPrice": "1.40", "lowPrice": "1.00", "count": 1_000},
            ],
            "/fapi/v1/klines": neutral_hourly_klines,
        }))
        self.assertEqual({"CYS", "EARLY"}, set(binance.active_symbols(10)))

    def test_discovery_reserves_capacity_for_early_activity(self):
        symbols = [
            {"symbol": f"MOVE{index}USDT", "baseAsset": f"MOVE{index}", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"}
            for index in range(5)
        ]
        symbols.append(
            {"symbol": "EARLYUSDT", "baseAsset": "EARLY", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"}
        )
        tickers = [
            {"symbol": f"MOVE{index}USDT", "quoteVolume": "30000000", "priceChangePercent": str(15 - index)}
            for index in range(5)
        ]
        tickers.append(
            {"symbol": "EARLYUSDT", "quoteVolume": "28000000", "priceChangePercent": "1.2"}
        )
        adapter = BinanceAdapter(FixtureHttp({
            "/fapi/v1/exchangeInfo": {"symbols": symbols},
            "/fapi/v1/ticker/24hr": tickers,
            "/fapi/v1/klines": neutral_hourly_klines,
        }))

        selected = adapter.active_symbols(3)

        self.assertEqual(3, len(selected))
        self.assertIn("EARLY", selected)


if __name__ == "__main__":
    unittest.main()
