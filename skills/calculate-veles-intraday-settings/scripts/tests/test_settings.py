from unittest import TestCase

from veles_intraday.models import AnalysisRequest, GridPlan, InstrumentRules
from veles_intraday.settings import (
    NoBotError,
    build_entry_signals,
    build_grid,
    build_stop_rules,
    build_take_profits,
    estimate_grid_loss,
    estimate_loss,
)


class SettingsTests(TestCase):
    def setUp(self):
        self.rules = InstrumentRules(tick_size=0.0001, min_notional=5.0)

    def test_long_grid_stays_above_invalidation(self):
        grid = build_grid(
            "long",
            1.0,
            0.90,
            1.0,
            2.5,
            [0.94, 0.97],
            self.rules,
            AnalysisRequest("POLUSDT"),
        )
        self.assertGreaterEqual(len(grid.orders), 3)
        self.assertTrue(all(order.price > 0.90 for order in grid.orders))
        self.assertAlmostEqual(
            sum(order.weight_pct for order in grid.orders), 100.0, places=6
        )

    def test_eligible_level_is_inserted_into_grid(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [98.5],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertIn(98.5, [order.price for order in grid.orders])

    def test_long_average_entry_uses_quote_weighted_harmonic_mean(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertAlmostEqual(grid.average_entry, 98.50264919934523, places=12)

    def test_short_average_entry_uses_quote_weighted_harmonic_mean(self):
        grid = build_grid(
            "short",
            100.0,
            110.0,
            1.0,
            2.5,
            [],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertAlmostEqual(grid.average_entry, 101.48332091045815, places=12)

    def test_nearby_levels_keep_safe_neighbor_spacing(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [98.90, 98.91],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        gaps = [
            right.offset_pct - left.offset_pct
            for left, right in zip(grid.orders, grid.orders[1:])
        ]
        self.assertGreaterEqual(min(gaps), 0.25)
        self.assertTrue({98.90, 98.91}.intersection(order.price for order in grid.orders))

    def test_duplicate_endpoint_levels_retain_geometric_grid(self):
        fallback = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        with_endpoints = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [99.75, 97.50, 99.75],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertEqual(
            [order.price for order in with_endpoints.orders],
            [order.price for order in fallback.orders],
        )

    def test_level_too_close_to_endpoint_is_skipped_for_geometric_fallback(self):
        fallback = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [99.74],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertEqual(
            [order.price for order in grid.orders],
            [order.price for order in fallback.orders],
        )

    def test_level_made_unsafe_by_tick_rounding_uses_geometric_fallback(self):
        rules = InstrumentRules(tick_size=0.03, min_notional=5.0)
        fallback = build_grid(
            "long", 100.0, 90.0, 1.0, 2.5, [], rules, AnalysisRequest("POLUSDT")
        )
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [99.49],
            rules,
            AnalysisRequest("POLUSDT"),
        )
        self.assertEqual(
            [order.price for order in grid.orders],
            [order.price for order in fallback.orders],
        )

    def test_short_eligible_level_is_inserted_into_grid(self):
        grid = build_grid(
            "short",
            100.0,
            110.0,
            1.0,
            2.5,
            [101.5],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertIn(101.5, [order.price for order in grid.orders])

    def test_level_cannot_move_an_order_across_invalidation(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            20.0,
            [89.0, 90.01],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertNotIn(89.0, [order.price for order in grid.orders])
        self.assertTrue(all(order.price > 90.0 for order in grid.orders))

    def test_tick_rounding_preserves_invalidation_guard(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            20.0,
            [],
            InstrumentRules(tick_size=0.1, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertGreaterEqual(grid.orders[-1].price, 90.225)

    def test_short_tick_rounding_preserves_invalidation_guard(self):
        grid = build_grid(
            "short",
            100.0,
            110.0,
            1.0,
            20.0,
            [],
            InstrumentRules(tick_size=0.1, min_notional=5.0),
            AnalysisRequest("POLUSDT"),
        )
        self.assertLessEqual(grid.orders[-1].price, 109.725)

    def test_min_notional_reduces_four_orders_to_three_safely(self):
        grid = build_grid(
            "long",
            100.0,
            90.0,
            1.0,
            2.5,
            [],
            InstrumentRules(tick_size=0.01, min_notional=5.0),
            AnalysisRequest("POLUSDT", deposit=25.0, leverage=1.0),
        )
        self.assertEqual(len(grid.orders), 3)
        self.assertEqual(grid.compatibility, "compatible")
        self.assertTrue(all(order.price > 90.0 for order in grid.orders))
        self.assertAlmostEqual(
            sum(order.weight_pct for order in grid.orders), 100.0, places=9
        )

    def test_unknown_leverage_never_produces_usdt_loss(self):
        request = AnalysisRequest("POLUSDT", deposit=100.0)
        risk = estimate_loss(notional_loss_pct=4.0, request=request)
        self.assertEqual(risk.loss_pct_of_notional, 4.0)
        self.assertIsNone(risk.loss_usdt)

    def test_known_leverage_produces_usdt_loss(self):
        request = AnalysisRequest("POLUSDT", deposit=100.0, leverage=2.0)
        risk = estimate_loss(notional_loss_pct=4.0, request=request)
        self.assertEqual(risk.loss_usdt, 8.0)

    def test_full_long_grid_loss_is_derived_with_unknown_leverage(self):
        grid = GridPlan("fixed", (), 2.5, 100.0, "unknown")
        risk = estimate_grid_loss(
            "long", grid, hard_stop_price=90.0, request=AnalysisRequest("POL", deposit=100.0)
        )
        self.assertEqual(risk.loss_pct_of_notional, 10.0)
        self.assertIsNone(risk.loss_usdt)
        self.assertEqual(risk.status, "partial")

    def test_full_short_grid_loss_is_derived_with_known_leverage(self):
        grid = GridPlan("fixed", (), 2.5, 100.0, "compatible")
        risk = estimate_grid_loss(
            "short",
            grid,
            hard_stop_price=110.0,
            request=AnalysisRequest("POL", deposit=100.0, leverage=2.0),
        )
        self.assertEqual(risk.loss_pct_of_notional, 10.0)
        self.assertEqual(risk.loss_usdt, 20.0)
        self.assertEqual(risk.status, "known")

    def test_signal_stop_keeps_hard_stop(self):
        stops = build_stop_rules("long", invalidation=0.90, atr15_pct=1.0)
        self.assertTrue(any(rule.kind == "hard_price" for rule in stops))
        self.assertTrue(any(rule.kind == "signal" for rule in stops))

    def test_stop_matrix_includes_operational_safety_rules(self):
        request = AnalysisRequest(
            "POLUSDT",
            max_loss_pct=3.0,
            analysis_end_ms=12 * 60 * 60 * 1000,
            in_play_start_ms=0,
        )
        stops = build_stop_rules(
            "short",
            invalidation=1.10,
            atr15_pct=2.0,
            btc_invalidation=70_000.0,
            correlation_band="high",
            request=request,
        )
        kinds = {rule.kind for rule in stops}
        self.assertTrue(
            {
                "hard_price",
                "signal",
                "structure",
                "btc_invalidation",
                "btc_shock",
                "in_play_decay",
                "time",
                "risk_limit",
                "manual_review",
                "macro_event",
            }.issubset(kinds)
        )
        hard_stop = next(rule for rule in stops if rule.kind == "hard_price")
        time_stop = next(rule for rule in stops if rule.kind == "time")
        self.assertIn("1.1077", hard_stop.condition)
        self.assertEqual(time_stop.condition, "hypothesis age >= 24.00 hours")

    def test_btc_invalidation_rules_are_executable_and_mirrored(self):
        long_stops = build_stop_rules(
            "long", 0.9, 1.0, btc_invalidation=70_000.0, correlation_band="moderate"
        )
        short_stops = build_stop_rules(
            "short", 1.1, 1.0, btc_invalidation=71_000.0, correlation_band="high"
        )
        long_rule = next(rule for rule in long_stops if rule.kind == "btc_invalidation")
        short_rule = next(rule for rule in short_stops if rule.kind == "btc_invalidation")
        self.assertEqual(long_rule.condition, "completed H1 BTC close <= 70000")
        self.assertEqual(short_rule.condition, "completed H1 BTC close >= 71000")

    def test_btc_invalidation_rule_is_gated_but_shock_rule_remains(self):
        cases = (
            (None, "high"),
            (70_000.0, "low"),
            (70_000.0, "unknown"),
            (70_000.0, "high_inverse"),
        )
        for btc_invalidation, band in cases:
            with self.subTest(btc_invalidation=btc_invalidation, band=band):
                stops = build_stop_rules(
                    "long", 0.9, 1.0, btc_invalidation, correlation_band=band
                )
                kinds = {rule.kind for rule in stops}
                self.assertNotIn("btc_invalidation", kinds)
                self.assertIn("btc_shock", kinds)

    def test_entry_signals_are_concrete_and_nonduplicating(self):
        signals = build_entry_signals("long", "trend_up", activity_confirmed=True)
        self.assertGreaterEqual(len(signals), 2)
        self.assertLessEqual(len(signals), 3)
        self.assertTrue(
            all(signal.name and signal.timeframe and signal.parameters for signal in signals)
        )
        self.assertTrue(all(signal.logic in {"AND", "OR"} for signal in signals))
        self.assertTrue(
            all(signal.lifetime and signal.cancellation for signal in signals)
        )

    def test_countertrend_activity_keeps_volume_and_adds_rsi_guard(self):
        signals = build_entry_signals(
            "long",
            "trend_down",
            activity_confirmed=True,
            countertrend_zone_price=0.95,
        )
        self.assertEqual(len(signals), 5)
        self.assertEqual(signals[-2].name, "Volume detector")
        self.assertEqual(signals[-1].name, "RSI")
        self.assertEqual(signals[-1].parameters["period"], 14)
        self.assertIn("exit from <30", signals[-1].parameters["condition"])

    def test_take_profits_are_fixed_fixed_hybrid_and_gross_when_costs_unknown(self):
        take_profits = build_take_profits(
            "long",
            average_entry=100.0,
            atr15_pct=2.0,
            spread_pct=0.1,
            nearest_target_distance_pct=3.0,
            request=AnalysisRequest("POLUSDT"),
        )
        self.assertEqual([tp.mode for tp in take_profits], ["fixed", "fixed", "hybrid"])
        self.assertEqual([tp.weight_pct for tp in take_profits], [40.0, 35.0, 25.0])
        self.assertEqual([tp.target_pct for tp in take_profits], [1.6, 3.0, 4.5])
        self.assertTrue(all(tp.net_status == "unknown" for tp in take_profits))
        self.assertTrue(all(tp.label == "gross" for tp in take_profits))

    def test_take_profit_one_must_clear_known_execution_costs(self):
        request = AnalysisRequest(
            "POLUSDT", fee_pct_per_side=0.3, slippage_pct=0.2
        )
        with self.assertRaisesRegex(NoBotError, "tp1_below_execution_cost"):
            build_take_profits(
                "short",
                average_entry=100.0,
                atr15_pct=1.0,
                spread_pct=0.1,
                nearest_target_distance_pct=2.0,
                request=request,
            )

    def test_invalid_execution_costs_cannot_be_net_checked(self):
        cases = (
            {"fee_pct_per_side": -0.01, "slippage_pct": 0.1},
            {"fee_pct_per_side": float("nan"), "slippage_pct": 0.1},
            {"fee_pct_per_side": 0.1, "slippage_pct": float("inf")},
        )
        for costs in cases:
            with self.subTest(costs=costs):
                with self.assertRaisesRegex(ValueError, "finite and non-negative"):
                    build_take_profits(
                        "long",
                        average_entry=100.0,
                        atr15_pct=2.0,
                        spread_pct=0.1,
                        nearest_target_distance_pct=3.0,
                        request=AnalysisRequest("POLUSDT", **costs),
                    )

    def test_short_grid_stays_below_invalidation(self):
        grid = build_grid(
            "short",
            1.0,
            1.10,
            1.0,
            2.5,
            [1.03, 1.06],
            self.rules,
            AnalysisRequest("POLUSDT"),
        )
        self.assertTrue(all(order.price < 1.10 for order in grid.orders))
        self.assertAlmostEqual(
            sum(order.weight_pct for order in grid.orders), 100.0, places=6
        )

    def test_deposit_is_preserved_and_compatibility_unknown_without_leverage(self):
        request = AnalysisRequest("POLUSDT", deposit=100.0)
        grid = build_grid(
            "long",
            1.0,
            0.90,
            1.0,
            2.5,
            [0.94, 0.97],
            self.rules,
            request,
        )
        self.assertEqual(request.deposit, 100.0)
        self.assertEqual(grid.compatibility, "unknown")

    def test_too_small_known_notional_is_rejected(self):
        request = AnalysisRequest("POLUSDT", deposit=5.0, leverage=1.0)
        with self.assertRaisesRegex(NoBotError, "min_notional_incompatible"):
            build_grid(
                "long",
                1.0,
                0.90,
                1.0,
                2.5,
                [0.94, 0.97],
                self.rules,
                request,
            )
