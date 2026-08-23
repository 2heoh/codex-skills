import unittest
from dataclasses import replace

from pump_finder.models import ContractInfo
from pump_finder.pipeline import run_scan
from test_scoring import HOUR_MS, candles, orderly_series


class FixtureAdapter:
    def __init__(self, series_by_symbol, name="fixture"):
        self.name = name
        self.series_by_symbol = series_by_symbol

    def list_perpetuals(self):
        return {
            symbol: ContractInfo(symbol, self.name, series.snapshot.contract)
            for symbol, series in self.series_by_symbol.items()
        }

    def snapshot(self, contract):
        return self.series_by_symbol[contract.symbol].snapshot

    def candles(self, contract, timeframe, limit):
        series = self.series_by_symbol[contract.symbol]
        return getattr(series, f"candles_{timeframe}")[-limit:]


class TrackingFixtureAdapter(FixtureAdapter):
    def __init__(self, series_by_symbol, name="fixture"):
        super().__init__(series_by_symbol, name=name)
        self.candle_calls = []

    def candles(self, contract, timeframe, limit):
        self.candle_calls.append((contract.symbol, timeframe, limit))
        return super().candles(contract, timeframe, limit)


class FailingAdapter:
    name = "failing"

    def list_perpetuals(self):
        raise RuntimeError("unavailable")

    def active_symbols(self, limit):
        raise RuntimeError("unavailable")


class DataFailAdapter:
    name = "datafail"

    def list_perpetuals(self):
        return {"CYS": ContractInfo("CYS", self.name, "CYSUSDT")}

    def snapshot(self, contract):
        raise RuntimeError("snapshot unavailable")


class OptionalDailyFailAdapter(FixtureAdapter):
    def candles(self, contract, timeframe, limit):
        if timeframe == "1d":
            raise RuntimeError("daily unavailable")
        return super().candles(contract, timeframe, limit)


class PipelineTests(unittest.TestCase):
    def test_malformed_optional_btc_daily_is_ignored_without_dropping_candidate(self):
        cys = orderly_series()
        malformed_daily = (
            *cys.candles_1d[:-1],
            replace(cys.candles_1d[-1], high=cys.candles_1d[-1].low - 0.01),
        )
        btc = replace(
            cys,
            snapshot=replace(cys.snapshot, symbol="BTC", contract="BTCUSDT"),
            candles_1d=malformed_daily,
        )
        adapter = FixtureAdapter({"CYS": cys, "BTC": btc})

        report = run_scan(["CYS"], [adapter], now_ms=cys.snapshot.observed_at)

        self.assertEqual(1, report.checked_contracts)
        self.assertFalse(report.total_source_failure)
        result = (*report.candidates, *report.borderline)[0]
        self.assertIsNone(result.metrics.btc_correlation_30d)
        self.assertIsNone(result.metrics.btc_relative_strength_7d_pct)
        self.assertTrue(any("BTC 1d invalid" in item for item in report.limitations))

    def test_stale_optional_context_becomes_unavailable_without_dropping_candidate(self):
        cys = orderly_series()
        stale_daily = tuple(
            replace(item, open_time=item.open_time - 10 * 86_400_000)
            for item in cys.candles_1d
        )
        stale_btc = replace(
            cys,
            snapshot=replace(cys.snapshot, symbol="BTC", contract="BTCUSDT"),
            candles_1h=tuple(replace(item, open_time=item.open_time - 10 * HOUR_MS) for item in cys.candles_1h),
            candles_4h=tuple(replace(item, open_time=item.open_time - 24 * HOUR_MS) for item in cys.candles_4h),
            candles_1d=stale_daily,
        )
        adapter = FixtureAdapter({"CYS": replace(cys, candles_1d=stale_daily), "BTC": stale_btc})

        report = run_scan(["CYS"], [adapter], now_ms=cys.snapshot.observed_at)

        result = (*report.candidates, *report.borderline)[0]
        self.assertEqual(0, result.metrics.daily_history_days)
        self.assertEqual("н/д", result.metrics.btc_regime)
        self.assertTrue(any("stale" in item for item in report.limitations))

    def test_candidate_survives_optional_daily_failure(self):
        cys = orderly_series()
        btc = replace(
            cys,
            snapshot=replace(cys.snapshot, symbol="BTC", contract="BTCUSDT"),
        )
        adapter = OptionalDailyFailAdapter({"CYS": cys, "BTC": btc})

        report = run_scan(["CYS"], [adapter], now_ms=cys.snapshot.observed_at)

        self.assertEqual(1, report.checked_contracts)
        self.assertFalse(report.total_source_failure)
        result = (*report.candidates, *report.borderline)[0]
        self.assertEqual(0, result.metrics.daily_history_days)
        self.assertNotEqual("н/д", result.metrics.btc_regime)
        self.assertTrue(any("CYS 1d unavailable" in item for item in report.limitations))
        self.assertTrue(any("BTC 1d unavailable" in item for item in report.limitations))

    def test_scan_loads_daily_candidate_and_btc_series_once_per_exchange(self):
        cys = orderly_series()
        btc = replace(
            orderly_series(),
            snapshot=replace(
                orderly_series().snapshot,
                symbol="BTC",
                contract="BTCUSDT",
            ),
        )
        adapter = TrackingFixtureAdapter({"CYS": cys, "BTC": btc})

        run_scan(["CYS"], [adapter], now_ms=cys.snapshot.observed_at)

        self.assertIn(("CYS", "1d", 32), adapter.candle_calls)
        self.assertEqual(1, adapter.candle_calls.count(("BTC", "1d", 32)))
        self.assertEqual(1, adapter.candle_calls.count(("BTC", "1h", 169)))
        self.assertEqual(1, adapter.candle_calls.count(("BTC", "4h", 91)))

    def test_returns_fewer_than_five_without_weakening_thresholds(self):
        series = orderly_series()

        report = run_scan(["CYS", "MISSING"], [FixtureAdapter({"CYS": series})], now_ms=series.snapshot.observed_at, top=5)

        self.assertEqual(1, len(report.candidates))
        self.assertEqual(10_000_000.0, report.thresholds.min_quote_volume)
        self.assertIn("MISSING: no perpetual contract", report.limitations)

    def test_overheated_is_separated_from_main_candidates(self):
        early = orderly_series()
        hot = replace(
            orderly_series(funding=0.0006),
            snapshot=replace(orderly_series(funding=0.0006).snapshot, symbol="HOT", contract="HOTUSDT"),
            candles_1h=candles(
                73, HOUR_MS, hourly_step=0.02,
                end_ms=orderly_series().candles_1h[-1].open_time,
            ),
        )

        report = run_scan(["CYS", "HOT"], [FixtureAdapter({"CYS": early, "HOT": hot})], now_ms=early.snapshot.observed_at)

        self.assertEqual(["CYS"], [item.symbol for item in report.candidates])
        self.assertEqual(["HOT"], [item.symbol for item in report.overheated])

    def test_normalizes_screener_suffixes_repeatably(self):
        series = orderly_series()
        report = run_scan(["CYS.F", "CYSUSDT.P", "CYS-USDT-SWAP"], [FixtureAdapter({"CYS": series})], now_ms=series.snapshot.observed_at)

        self.assertEqual(1, report.checked_contracts)
        self.assertEqual("CYS", report.candidates[0].symbol)

    def test_candidate_and_report_preserve_binance_source(self):
        series = orderly_series()
        report = run_scan(
            ["CYS"], [FixtureAdapter({"CYS": series}, name="binance")],
            now_ms=series.snapshot.observed_at,
        )

        self.assertEqual(("binance",), report.candidates[0].sources)
        self.assertEqual(("binance",), report.sources_checked)

    def test_pipeline_rejects_multiple_adapters(self):
        series = orderly_series()
        with self.assertRaisesRegex(ValueError, "Binance-only"):
            run_scan(
                ["CYS"],
                [FixtureAdapter({"CYS": series}), FixtureAdapter({"CYS": series})],
                now_ms=series.snapshot.observed_at,
            )

    def test_all_contract_acquisition_failures_are_total_failure(self):
        series = orderly_series()
        report = run_scan(["CYS"], [DataFailAdapter()], now_ms=series.snapshot.observed_at)

        self.assertTrue(report.total_source_failure)
        self.assertEqual(1, report.checked_contracts)
        self.assertEqual(0, report.evaluated_contracts)


if __name__ == "__main__":
    unittest.main()
