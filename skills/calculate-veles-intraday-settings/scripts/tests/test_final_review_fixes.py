from dataclasses import replace
from pathlib import Path
from unittest import TestCase

from veles_intraday.cli import analyze
from veles_intraday.exchange import BinanceFuturesClient, load_fixture
from veles_intraday.models import AnalysisRequest, MarketBundle


FIXTURE = Path(__file__).parent / "fixtures" / "polusdt_bundle.json"
HOUR_MS = 60 * 60 * 1000


def loaded_bundle() -> MarketBundle:
    return load_fixture(FIXTURE, AnalysisRequest("POLUSDT"))


def _inverse_asset(bundle: MarketBundle) -> MarketBundle:
    groups = {
        interval: tuple(
            replace(
                candle,
                open=1.0 / candle.open,
                high=1.0 / candle.low,
                low=1.0 / candle.high,
                close=1.0 / candle.close,
            )
            for candle in candles
        )
        for interval, candles in bundle.candles.items()
    }
    return replace(bundle, candles=groups)


def _btc_h1_move_at_exact_atr_multiple(
    bundle: MarketBundle, move_atr: float
) -> MarketBundle:
    """Make the final signed BTC H1 return exactly move_atr times a 1% ATR."""
    rows = list(bundle.btc_candles["1h"])
    base_price = 100_000.0
    target_atr_pct = 1.0
    move_pct = move_atr * target_atr_pct
    quiet_range_pct = (14.0 * target_atr_pct - abs(move_pct)) / 13.0
    half_range = quiet_range_pct / 200.0

    anchor = rows[-15]
    rows[-15] = replace(
        anchor,
        open=base_price,
        high=base_price * (1.0 + half_range),
        low=base_price * (1.0 - half_range),
        close=base_price,
    )
    for index in range(-14, -1):
        candle = rows[index]
        rows[index] = replace(
            candle,
            open=base_price,
            high=base_price * (1.0 + half_range),
            low=base_price * (1.0 - half_range),
            close=base_price,
        )

    final = rows[-1]
    final_close = base_price * (1.0 + move_pct / 100.0)
    rows[-1] = replace(
        final,
        open=base_price,
        high=max(base_price, final_close),
        low=min(base_price, final_close),
        close=final_close,
    )
    btc_groups = dict(bundle.btc_candles)
    btc_groups["1h"] = tuple(rows)
    return replace(bundle, btc_candles=btc_groups)


def _overheated_bundle(bundle: MarketBundle) -> MarketBundle:
    rows = list(bundle.candles["1h"])
    price = rows[-7].close
    for index in range(len(rows) - 6, len(rows)):
        opened = price
        closed = opened * 1.035
        rows[index] = replace(
            rows[index],
            open=opened,
            close=closed,
            high=closed * 1.004,
            low=opened * 0.996,
            quote_volume=25_000_000.0,
        )
        price = closed
    groups = dict(bundle.candles)
    groups["1h"] = tuple(rows)
    return replace(bundle, candles=groups)


class PreflightStopGateTests(TestCase):
    def test_btc_h1_shock_boundary_is_signed_for_long_and_short(self):
        base = loaded_bundle()
        cases = (
            ("long", base, -2.5, True),
            ("long", base, 2.5, False),
            ("short", _inverse_asset(base), 2.5, True),
            ("short", _inverse_asset(base), -2.5, False),
        )

        for direction, bundle, move_atr, should_gate in cases:
            with self.subTest(direction=direction, move_atr=move_atr):
                plan = analyze(
                    AnalysisRequest("POLUSDT", direction=direction),
                    _btc_h1_move_at_exact_atr_multiple(bundle, move_atr),
                )
                self.assertAlmostEqual(
                    plan.btc["last_h1_move_atr"], move_atr, places=9
                )
                self.assertEqual("btc_shock" in plan.reasons, should_gate)
                if should_gate:
                    self.assertIn(plan.verdict, {"WAIT", "NO BOT"})

    def test_hypothesis_age_at_24_hours_is_no_bot_before_grid_build(self):
        bundle = loaded_bundle()
        request = AnalysisRequest(
            "POLUSDT",
            in_play_start_ms=bundle.observed_at_ms - 24 * HOUR_MS,
        )

        plan = analyze(request, bundle)

        self.assertEqual(plan.verdict, "NO BOT")
        self.assertIn("hypothesis_expired_24h", plan.reasons)
        self.assertIsNone(plan.grid)
        self.assertFalse(plan.entry_signals)
        self.assertFalse(plan.take_profits)


class CountertrendGateTests(TestCase):
    def test_countertrend_is_explicit_and_includes_post_impulse_opposite_side(self):
        from veles_intraday.regime import is_countertrend

        cases = (
            ("long", "trend_down", True),
            ("short", "trend_up", True),
            ("short", "post_impulse_balance", True),
            ("long", "post_impulse_balance", False),
            ("long", "trend_up", False),
            ("short", "trend_down", False),
        )
        for direction, regime, expected in cases:
            with self.subTest(direction=direction, regime=regime):
                self.assertEqual(is_countertrend(direction, regime), expected)

    def test_countertrend_requires_zone_reaction_and_volume(self):
        from veles_intraday.regime import countertrend_entry_gate

        self.assertEqual(
            countertrend_entry_gate(
                "long",
                "trend_down",
                zone_confirmed=False,
                reaction_confirmed=False,
                volume_confirmed=False,
            ),
            ("NO BOT", ("countertrend_zone_missing",)),
        )
        self.assertEqual(
            countertrend_entry_gate(
                "short",
                "trend_up",
                zone_confirmed=True,
                reaction_confirmed=False,
                volume_confirmed=False,
            ),
            (
                "WAIT",
                (
                    "countertrend_reaction_pending",
                    "countertrend_volume_pending",
                ),
            ),
        )
        self.assertEqual(
            countertrend_entry_gate(
                "short",
                "post_impulse_balance",
                zone_confirmed=True,
                reaction_confirmed=True,
                volume_confirmed=True,
            ),
            ("RUN", ()),
        )

    def test_countertrend_signals_are_mirrored_and_short_lived(self):
        from veles_intraday.settings import build_entry_signals

        cases = (
            ("long", "trend_down", 95.0, "exit from <30"),
            ("short", "trend_up", 105.0, "exit from >70"),
            ("short", "post_impulse_balance", 106.0, "exit from >70"),
        )
        for direction, regime, zone_price, rsi_condition in cases:
            with self.subTest(direction=direction, regime=regime):
                signals = build_entry_signals(
                    direction,
                    regime,
                    activity_confirmed=True,
                    countertrend_zone_price=zone_price,
                )
                names = [signal.name for signal in signals]
                self.assertTrue(
                    any(name.startswith("Countertrend zone reaction") for name in names)
                )
                self.assertTrue(any(name.startswith("Volume detector") for name in names))
                rsi = next(signal for signal in signals if signal.name == "RSI")
                self.assertEqual(rsi.parameters["condition"], rsi_condition)
                self.assertTrue(
                    all(
                        signal.lifetime == "1 completed M15 trigger candle"
                        for signal in signals
                    )
                )

    def test_countertrend_stop_lifecycle_is_12_hours(self):
        from veles_intraday.settings import (
            build_stop_rules,
            preflight_stop_gate_reasons,
        )

        for direction, invalidation in (("long", 90.0), ("short", 110.0)):
            with self.subTest(direction=direction):
                stops = build_stop_rules(
                    direction,
                    invalidation,
                    atr15_pct=1.0,
                    lifecycle_hours=12.0,
                )
                time_rule = next(rule for rule in stops if rule.kind == "time")
                self.assertEqual(time_rule.condition, "hypothesis age >= 12.00 hours")
                self.assertIn(
                    "countertrend_lifecycle_expired_12h",
                    preflight_stop_gate_reasons(
                        direction,
                        btc_h1_move_pct=0.0,
                        btc_h1_atr_pct=1.0,
                        observed_at_ms=13 * HOUR_MS,
                        in_play_start_ms=HOUR_MS,
                        lifecycle_hours=12.0,
                    ),
                )


class TakeProfitTargetTests(TestCase):
    def test_real_favorable_levels_are_measured_from_average_entry(self):
        from veles_intraday.settings import nearest_favorable_target_distance_pct

        cases = (
            ("long", 98.5, [97.0, 99.0, 103.0], 2.0, (99.0 / 98.5 - 1.0) * 100.0),
            (
                "short",
                101.5,
                [99.0, 101.0, 103.0],
                2.0,
                (101.5 - 101.0) / 101.5 * 100.0,
            ),
        )
        for direction, average_entry, levels, fallback, expected in cases:
            with self.subTest(direction=direction):
                self.assertAlmostEqual(
                    nearest_favorable_target_distance_pct(
                        direction,
                        average_entry,
                        levels,
                        fallback_pct=fallback,
                    ),
                    expected,
                    places=12,
                )

    def test_unprofitable_side_levels_use_the_volatility_fallback(self):
        from veles_intraday.settings import nearest_favorable_target_distance_pct

        self.assertEqual(
            nearest_favorable_target_distance_pct(
                "long", 100.0, [95.0, 99.0], fallback_pct=2.0
            ),
            2.0,
        )
        self.assertEqual(
            nearest_favorable_target_distance_pct(
                "short", 100.0, [101.0, 105.0], fallback_pct=2.0
            ),
            2.0,
        )

    def test_take_profit_distances_are_monotonic_for_long_and_short(self):
        from veles_intraday.settings import build_take_profits

        for direction in ("long", "short"):
            with self.subTest(direction=direction):
                takes = build_take_profits(
                    direction,
                    average_entry=100.0,
                    atr15_pct=1.0,
                    spread_pct=0.1,
                    nearest_target_distance_pct=10.0,
                    request=AnalysisRequest("POLUSDT"),
                )
                distances = [take.target_pct for take in takes]
                self.assertLess(distances[0], distances[1])
                self.assertLess(distances[1], distances[2])
                self.assertEqual(
                    takes[2].signal.direction,
                    "LONG-exit" if direction == "long" else "SHORT-exit",
                )


class MarkdownSignalSpecTests(TestCase):
    def test_tp3_row_renders_every_signal_spec_field_for_long_and_short(self):
        from veles_intraday.render import render_markdown
        from veles_intraday.settings import build_take_profits

        base = analyze(AnalysisRequest("POLUSDT"), loaded_bundle())
        for direction, expected_direction in (
            ("long", "LONG-exit"),
            ("short", "SHORT-exit"),
        ):
            with self.subTest(direction=direction):
                takes = build_take_profits(
                    direction,
                    average_entry=100.0,
                    atr15_pct=1.0,
                    spread_pct=0.1,
                    nearest_target_distance_pct=2.0,
                    request=AnalysisRequest("POLUSDT"),
                )
                markdown = render_markdown(
                    replace(base, direction=direction, take_profits=takes)
                )
                tp3_row = next(
                    line
                    for line in markdown.splitlines()
                    if line.startswith("| Take profit | TP3 |")
                )
                for fragment in (
                    "name=Reverse Trend Switch / Vortex",
                    "timeframe=M15",
                    f"direction={expected_direction}",
                    "parameters={",
                    "logic=AND",
                    "lifetime=3 completed M15 trigger candles",
                    "cancellation=cancel when the H1 context is invalidated",
                ):
                    with self.subTest(fragment=fragment):
                        self.assertIn(fragment, tp3_row)


class ReportMinorRegressionTests(TestCase):
    def test_wait_conservative_alternative_has_its_own_conditional_warning(self):
        from veles_intraday.render import render_markdown

        base = analyze(AnalysisRequest("POLUSDT"), loaded_bundle())
        alternative = {
            "direction": "long",
            "hard_stop_price": base.metrics["hard_stop_price"],
            "extra_trigger_confirmation": "one additional completed M15 trigger",
            "order_count": 3,
            "lifecycle_hours": 12.0,
            "base_lifecycle_hours": 24.0,
            "ambiguity_triggers": ("d1_h1_correlation_bands_disagree",),
        }
        markdown = render_markdown(
            replace(
                base,
                verdict="WAIT",
                reasons=("btc_conflict",),
                conservative_alternative=alternative,
            )
        )

        alternative_section = markdown.split("### Консервативная альтернатива", 1)[1]
        self.assertIn(
            "условно — не запускать до триггера; консервативная альтернатива",
            alternative_section,
        )

    def test_generated_report_marks_unverified_veles_ui_labels(self):
        from veles_intraday.render import render_markdown

        report = render_markdown(
            analyze(AnalysisRequest("POLUSDT"), loaded_bundle())
        )

        self.assertIn("проверить название в Veles", report)

    def test_wait_risk_row_names_notional_and_available_deposit_loss(self):
        from veles_intraday.render import render_markdown

        request = AnalysisRequest("POLUSDT", deposit=100.0, leverage=2.0)
        base = analyze(request, load_fixture(FIXTURE, request))
        report = render_markdown(
            replace(base, verdict="WAIT", reasons=("btc_shock",))
        )
        risk_row = next(
            line for line in report.splitlines() if line.startswith("| Риск |")
        )

        self.assertIn("условно — не запускать до триггера", risk_row)
        self.assertIn("% of notional", risk_row)
        self.assertIn("% of deposit", risk_row)
        self.assertIn("USDT", risk_row)

    def test_gridless_wait_backtest_wording_does_not_call_it_no_bot(self):
        from veles_intraday.render import render_markdown

        plan = analyze(
            AnalysisRequest("POLUSDT"), _overheated_bundle(loaded_bundle())
        )
        report = render_markdown(plan)

        self.assertEqual(plan.verdict, "WAIT")
        self.assertIsNone(plan.grid)
        self.assertIn("WAIT has no base grid", report)
        self.assertNotIn("NO BOT has no base grid", report)

    def test_historical_live_replay_discloses_current_exchange_info_rules(self):
        source = loaded_bundle()

        class HistoricalClient(BinanceFuturesClient):
            def _instrument_rules(self, _symbol):
                return source.rules

            def _candles(self, symbol, interval, _cutoff_ms, historical_cutoff):
                if not historical_cutoff:
                    raise AssertionError("historical request omitted endTime")
                group = source.candles if symbol == "POLUSDT" else source.btc_candles
                return group[interval]

        request = AnalysisRequest(
            "POLUSDT", analysis_end_ms=source.observed_at_ms
        )
        bundle = HistoricalClient().load_bundle(request)
        plan = analyze(request, bundle)

        self.assertTrue(
            any(
                "current Binance /fapi/v1/exchangeInfo" in limitation
                for limitation in plan.limitations
            )
        )
