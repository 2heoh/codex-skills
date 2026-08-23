import json
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest import TestCase

from veles_intraday.cli import analyze
from veles_intraday.exchange import (
    BinanceFuturesClient,
    INTERVALS_MS,
    load_fixture,
)
from veles_intraday.models import AnalysisRequest, Candle, MarketBundle


FIXTURE = Path(__file__).parent / "fixtures" / "polusdt_bundle.json"
SCRIPT = Path(__file__).resolve().parents[1] / "analyze_veles_symbol.py"


def loaded_bundle() -> MarketBundle:
    return load_fixture(FIXTURE, AnalysisRequest("POLUSDT"))


def with_candles(
    bundle: MarketBundle, interval: str, candles: tuple[Candle, ...]
) -> MarketBundle:
    groups = dict(bundle.candles)
    groups[interval] = candles
    return replace(bundle, candles=groups)


def wide_h1_ranges(bundle: MarketBundle) -> MarketBundle:
    candles = tuple(
        replace(
            candle,
            high=max(candle.open, candle.close) * 1.04,
            low=min(candle.open, candle.close) * 0.96,
        )
        for candle in bundle.candles["1h"]
    )
    return with_candles(bundle, "1h", candles)


class HistoricalSnapshotTests(TestCase):
    def test_fixture_snapshot_changes_cannot_change_mismatched_historical_result(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        for row in payload["candles"]["1h"]:
            row["high"] = max(row["open"], row["close"]) * 1.04
            row["low"] = min(row["open"], row["close"]) * 0.96
        request = AnalysisRequest(
            "POLUSDT",
            deposit=100.0,
            leverage=2.0,
            fee_pct_per_side=0.10,
            slippage_pct=0.10,
            analysis_end_ms=payload["observed_at_ms"] + 1,
        )
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for name, spread, funding in (
                ("quiet", 0.01, 0.01),
                ("current_shock", 25.0, 25.0),
            ):
                variant = dict(payload)
                variant["spread_pct"] = spread
                variant["funding_pct"] = funding
                path = Path(directory) / f"{name}.json"
                path.write_text(json.dumps(variant), encoding="utf-8")
                paths.append(path)

            bundles = [load_fixture(path, request) for path in paths]
            plans = [analyze(request, bundle) for bundle in bundles]

        self.assertTrue(all(bundle.spread_pct is None for bundle in bundles))
        self.assertTrue(all(bundle.funding_pct is None for bundle in bundles))
        self.assertEqual(plans[0].to_dict(), plans[1].to_dict())
        self.assertIsNone(plans[0].metrics["spread_pct"])
        self.assertIsNone(plans[0].metrics["funding_pct"])
        self.assertTrue(all(take.label == "gross" for take in plans[0].take_profits))
        self.assertIn("historical_spread_unavailable", plans[0].limitations)
        self.assertIn("historical_funding_unavailable", plans[0].limitations)

    def test_historical_client_does_not_fetch_current_snapshot_endpoints(self):
        source = loaded_bundle()

        class HistoricalClient(BinanceFuturesClient):
            def _instrument_rules(self, symbol):
                return source.rules

            def _validate_ticker(self, symbol):
                self.fail_current_snapshot()

            def _spread_pct(self, symbol):
                self.fail_current_snapshot()

            def _funding_pct(self, symbol):
                self.fail_current_snapshot()

            def _candles(self, symbol, interval, cutoff_ms, historical_cutoff):
                self.assert_historical(historical_cutoff)
                group = source.candles if symbol == "POLUSDT" else source.btc_candles
                return group[interval]

            @staticmethod
            def fail_current_snapshot():
                raise AssertionError("historical load touched a current snapshot endpoint")

            @staticmethod
            def assert_historical(value):
                if not value:
                    raise AssertionError("historical candle request omitted endTime")

        request = AnalysisRequest(
            "POLUSDT", analysis_end_ms=source.observed_at_ms
        )
        bundle = HistoricalClient().load_bundle(request)
        self.assertIsNone(bundle.spread_pct)
        self.assertIsNone(bundle.funding_pct)

    def test_missing_historical_funding_prevents_net_precision_claim(self):
        request = AnalysisRequest(
            "POLUSDT",
            direction="long",
            fee_pct_per_side=0.05,
            slippage_pct=0.05,
        )
        bundle = replace(wide_h1_ranges(loaded_bundle()), funding_pct=None)
        plan = analyze(request, bundle)
        self.assertTrue(plan.take_profits)
        self.assertTrue(all(take.label == "gross" for take in plan.take_profits))
        self.assertTrue(all(take.net_status == "unknown" for take in plan.take_profits))
        self.assertIn("historical_funding_unavailable", plan.limitations)


class RenderingAndRiskTests(TestCase):
    def test_auto_overheated_gridless_wait_renders_all_sections_and_exits_zero(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        rows = payload["candles"]["1h"]
        price = rows[-7]["close"]
        for row in rows[-6:]:
            row["open"] = price
            row["close"] = price * 1.035
            row["high"] = row["close"] * 1.004
            row["low"] = row["open"] * 0.996
            row["quote_volume"] = 25_000_000.0
            price = row["close"]

        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "overheated.json"
            fixture.write_text(json.dumps(payload), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "POLUSDT",
                    "--fixture",
                    str(fixture),
                    "--format",
                    "markdown",
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("| Вердикт | WAIT |", result.stdout)
        self.assertIn("overheated", result.stdout)
        self.assertIn("условно — не запускать до триггера", result.stdout)
        for section in (
            "## Паспорт анализа",
            "## Сводная таблица Veles",
            "## Ордера сетки",
            "## Матрица остановки",
            "## Проверка перед ручным запуском",
            "## Ограничения расчёта",
        ):
            self.assertIn(section, result.stdout)

    def test_ten_x_risk_limit_is_percent_of_deposit(self):
        request = AnalysisRequest(
            "POLUSDT", direction="long", deposit=100.0, leverage=10.0, max_loss_pct=20.0
        )
        plan = analyze(request, wide_h1_ranges(loaded_bundle()))
        self.assertIsNotNone(plan.risk)
        self.assertGreater(plan.risk.loss_pct_of_notional * 10.0, 20.0)
        self.assertEqual(plan.verdict, "NO BOT")
        self.assertIn("estimated_loss_exceeds_max_loss_pct_of_deposit", plan.reasons)
        self.assertIsNone(plan.grid)
        risk_rule = next(rule for rule in plan.stop_matrix if rule.kind == "risk_limit")
        self.assertEqual(
            risk_rule.condition, "estimated deposit loss reaches 20%"
        )

    def test_unknown_leverage_makes_max_loss_limit_unverifiable(self):
        request = AnalysisRequest(
            "POLUSDT", direction="long", deposit=100.0, max_loss_pct=20.0
        )
        plan = analyze(request, wide_h1_ranges(loaded_bundle()))
        self.assertEqual(plan.verdict, "NO BOT")
        self.assertIn("max_loss_unverifiable_without_leverage", plan.reasons)
        self.assertIsNone(plan.grid)


class StructureAndDistanceTests(TestCase):
    def test_m15_micro_pivot_cannot_replace_h1_structural_invalidation(self):
        bundle = loaded_bundle()
        m15 = list(bundle.candles["15m"])
        m15[-10] = replace(m15[-10], low=0.225)
        modified = with_candles(bundle, "15m", tuple(m15))
        expected_h1_base = min(candle.low for candle in bundle.candles["1h"][-24:])
        plan = analyze(AnalysisRequest("POLUSDT", direction="long"), modified)
        self.assertAlmostEqual(plan.metrics["invalidation_price"], expected_h1_base)

    def test_completed_h1_close_beyond_invalidation_rejects_long(self):
        bundle = loaded_bundle()
        h1 = list(bundle.candles["1h"])
        current = bundle.candles["15m"][-1].close
        support = current * 0.99
        prices = (
            (support * 1.004, support * 1.007, support * 1.003),
            (support * 1.002, support * 1.005, support * 1.001),
            (support * 1.001, support * 1.004, support),
            (support * 1.002, support * 1.005, support * 1.001),
            (support * 1.004, support * 1.007, support * 1.003),
        )
        for index, (price, high, low) in zip(range(-12, -7), prices):
            h1[index] = replace(h1[index], open=price, close=price, high=high, low=low)
        breached_close = support * 0.995
        h1[-1] = replace(
            h1[-1],
            open=breached_close,
            close=breached_close,
            high=breached_close * 1.002,
            low=breached_close * 0.998,
        )
        plan = analyze(
            AnalysisRequest("POLUSDT", direction="long"),
            with_candles(bundle, "1h", tuple(h1)),
        )
        self.assertEqual(plan.verdict, "NO BOT")
        self.assertIn("h1_invalidation_already_breached", plan.reasons)
        self.assertIsNone(plan.grid)

    def test_completed_h1_close_beyond_invalidation_rejects_short(self):
        bundle = loaded_bundle()
        h1 = list(bundle.candles["1h"])
        prices = (
            (0.2225, 0.2230, 0.2220),
            (0.2227, 0.2232, 0.2222),
            (0.2235, 0.2240, 0.2230),
            (0.2227, 0.2232, 0.2222),
            (0.2225, 0.2230, 0.2220),
        )
        for index, (price, high, low) in zip(range(-12, -7), prices):
            h1[index] = replace(h1[index], open=price, close=price, high=high, low=low)
        h1[-1] = replace(
            h1[-1], open=0.2245, close=0.2250, high=0.2255, low=0.2240
        )
        m15 = list(bundle.candles["15m"])
        m15[-1] = replace(
            m15[-1], open=0.2200, close=0.2200, high=0.2210, low=0.2190
        )
        modified = with_candles(
            with_candles(bundle, "1h", tuple(h1)), "15m", tuple(m15)
        )
        plan = analyze(AnalysisRequest("POLUSDT", direction="short"), modified)
        self.assertEqual(plan.verdict, "NO BOT")
        self.assertIn("h1_invalidation_already_breached", plan.reasons)
        self.assertIsNone(plan.grid)

    def test_hard_stop_beyond_four_h1_ranges_rejects_long_and_short(self):
        base = loaded_bundle()
        distant_m15 = tuple(
            replace(
                candle,
                open=candle.open * 1.05,
                high=candle.high * 1.05,
                low=candle.low * 1.05,
                close=candle.close * 1.05,
            )
            for candle in base.candles["15m"]
        )
        distant_long = with_candles(base, "15m", distant_m15)
        inverse_groups = {}
        for interval, candles in distant_long.candles.items():
            inverse_groups[interval] = tuple(
                replace(
                    candle,
                    open=1.0 / candle.open,
                    high=1.0 / candle.low,
                    low=1.0 / candle.high,
                    close=1.0 / candle.close,
                )
                for candle in candles
            )
        inverse = replace(distant_long, candles=inverse_groups)

        for direction, bundle in (("long", distant_long), ("short", inverse)):
            with self.subTest(direction=direction):
                plan = analyze(
                    AnalysisRequest("POLUSDT", direction=direction), bundle
                )
                self.assertEqual(plan.verdict, "NO BOT")
                self.assertIn("hard_stop_exceeds_4_h1_true_range", plan.reasons)
                self.assertIsNone(plan.grid)


class FixtureAlignmentTests(TestCase):
    def test_committed_fixture_is_utc_aligned_and_completed(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        observed_at_ms = payload["observed_at_ms"]
        for group_name in ("candles", "btc_candles"):
            for interval, interval_ms in INTERVALS_MS.items():
                rows = payload[group_name][interval]
                with self.subTest(group=group_name, interval=interval):
                    self.assertTrue(
                        all(row["open_time_ms"] % interval_ms == 0 for row in rows)
                    )
                    self.assertEqual(
                        rows[-1]["open_time_ms"] + interval_ms - 1,
                        observed_at_ms,
                    )
