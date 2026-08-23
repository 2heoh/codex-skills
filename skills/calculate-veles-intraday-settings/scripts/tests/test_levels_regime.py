from unittest import TestCase

from veles_intraday.levels import cluster_levels, choose_invalidation
from veles_intraday.regime import (
    HIGH_CORRELATION,
    LOW_CORRELATION,
    MAX_CLEAN_RANGE_RATIO_GAP,
    MAX_SPREAD_ATR_MULTIPLE,
    MAX_SPREAD_PCT,
    MIN_ACTIVITY_EXPANSION,
    MIN_POST_IMPULSE_RETENTION,
    MIN_QUOTE_VOLUME_24H,
    MIN_STRUCTURE_RATIO,
    OVERHEATED_EXTENSION_6H_PCT,
    REPORT_THRESHOLDS,
    correlation_band,
    decide_direction_and_verdict,
    liquidity_gate,
)


class StructureTests(TestCase):
    def test_clusters_nearby_levels(self):
        self.assertEqual(
            cluster_levels([99.8, 100.0, 100.2, 105.0], tolerance_pct=0.5),
            [100.0, 105.0],
        )

    def test_long_invalidation_uses_last_support_below_price(self):
        self.assertEqual(choose_invalidation("long", 103.0, [100.0, 105.0]), 100.0)

    def test_correlation_bands(self):
        self.assertEqual(correlation_band(0.29), "low")
        self.assertEqual(correlation_band(0.30), "moderate")
        self.assertEqual(correlation_band(-0.71), "high_inverse")

    def test_high_correlation_and_btc_risk_off_blocks_long(self):
        verdict, direction, reasons = decide_direction_and_verdict(
            requested="long",
            symbol_regime="trend_up",
            btc_regime="risk_off",
            tactical_correlation=0.82,
            relative_strength_24h_pct=-1.0,
            overheated=False,
        )
        self.assertEqual((verdict, direction), ("WAIT", "long"))
        self.assertIn("btc_conflict", reasons)

    def test_overheated_market_is_not_run(self):
        verdict, _, reasons = decide_direction_and_verdict(
            requested="auto",
            symbol_regime="overheated",
            btc_regime="risk_on",
            tactical_correlation=0.1,
            relative_strength_24h_pct=5.0,
            overheated=True,
        )
        self.assertEqual(verdict, "WAIT")
        self.assertIn("overheated", reasons)

    def test_low_liquidity_is_rejected(self):
        allowed, reasons = liquidity_gate(
            quote_volume_24h=5_000_000.0,
            spread_pct=0.10,
            funding_pct=0.01,
            atr15_pct=1.0,
            direction="long",
        )
        self.assertFalse(allowed)
        self.assertIn("low_quote_volume", reasons)

    def test_unavailable_historical_spread_and_funding_skip_only_their_gates(self):
        try:
            allowed, reasons = liquidity_gate(
                quote_volume_24h=20_000_000.0,
                spread_pct=None,
                funding_pct=None,
                atr15_pct=1.0,
                direction="long",
            )
        except TypeError as exc:
            self.fail(f"optional historical snapshot metrics raised TypeError: {exc}")
        self.assertTrue(allowed)
        self.assertEqual(reasons, ())

    def test_report_thresholds_expose_liquidity_and_regime_cutoffs(self):
        self.assertEqual(
            dict(REPORT_THRESHOLDS),
            {
                "low_correlation": 0.30,
                "high_correlation": 0.70,
                "min_quote_volume_24h": 10_000_000.0,
                "max_spread_pct": 0.35,
                "max_spread_atr_multiple": 0.35,
                "crowded_funding_pct": 0.10,
                "min_activity_expansion": 1.5,
                "overheated_extension_6h_pct": 15.0,
                "min_structure_ratio": 0.60,
                "min_post_impulse_retention": 0.50,
                "max_clean_range_ratio_gap": 0.20,
            },
        )
        self.assertEqual(
            (
                LOW_CORRELATION,
                HIGH_CORRELATION,
                MIN_QUOTE_VOLUME_24H,
                MAX_SPREAD_PCT,
                MAX_SPREAD_ATR_MULTIPLE,
                MIN_ACTIVITY_EXPANSION,
                OVERHEATED_EXTENSION_6H_PCT,
                MIN_STRUCTURE_RATIO,
                MIN_POST_IMPULSE_RETENTION,
                MAX_CLEAN_RANGE_RATIO_GAP,
            ),
            (0.30, 0.70, 10_000_000.0, 0.35, 0.35, 1.5, 15.0, 0.60, 0.50, 0.20),
        )
