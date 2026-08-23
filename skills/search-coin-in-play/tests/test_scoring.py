import math
import unittest
from dataclasses import replace

from pump_finder.models import Candle, CandidateSeries, ContractSnapshot
from pump_finder.scoring import calculate_metrics, evaluate_candidate


HOUR_MS = 3_600_000
START_MS = 1_722_729_600_000


def candles(
    count: int,
    step_ms: int,
    hourly_step: float,
    recent_volume_multiplier: float = 2.0,
    end_ms: int | None = None,
) -> tuple[Candle, ...]:
    result = []
    cycle = max(8, int(HOUR_MS / step_ms) * 8)
    start_ms = START_MS if end_ms is None else end_ms - (count - 1) * step_ms
    for index in range(count):
        trend = hourly_step * (step_ms / HOUR_MS) * index
        wave = math.sin(2 * math.pi * index / cycle) * 0.01
        close = 1.0 + trend + wave
        open_ = close - hourly_step * (step_ms / HOUR_MS) * 0.6
        volume = 1_000_000.0 * (step_ms / HOUR_MS)
        if index >= count - max(1, int(6 * HOUR_MS / step_ms)):
            volume *= recent_volume_multiplier
        result.append(Candle(
            start_ms + index * step_ms,
            open_,
            max(open_, close) + 0.002,
            min(open_, close) - 0.006,
            close,
            volume,
        ))
    return tuple(result)


def orderly_series(**snapshot_changes) -> CandidateSeries:
    end_ms = START_MS + 168 * HOUR_MS
    hourly = candles(169, HOUR_MS, hourly_step=0.004, end_ms=end_ms)
    observed_at = hourly[-1].open_time + 900_000
    snapshot = ContractSnapshot(
        symbol="CYS",
        exchange="binance",
        contract="CYSUSDT",
        bid=1.287,
        ask=1.289,
        quote_volume_24h=50_000_000.0,
        funding=0.0002,
        observed_at=observed_at,
    )
    snapshot = replace(snapshot, **snapshot_changes)
    return CandidateSeries(
        snapshot=snapshot,
        candles_15m=candles(385, 900_000, hourly_step=0.004, end_ms=end_ms),
        candles_1h=hourly,
        candles_4h=candles(43, 14_400_000, hourly_step=0.004, end_ms=end_ms),
        sources=("binance",),
        candles_1d=candles(32, 86_400_000, hourly_step=0.004, end_ms=end_ms),
        btc_candles_1d=candles(32, 86_400_000, hourly_step=0.002, end_ms=end_ms),
    )


def one_candle_dump_series() -> CandidateSeries:
    series = orderly_series()
    items = list(series.candles_1h)
    base = items[-8].close
    closes = [base, base * 1.02, base * 1.65, base * 1.45, base * 1.30, base * 1.25, base * 1.22, base * 1.20]
    for offset, close in enumerate(closes):
        index = len(items) - len(closes) + offset
        prior = items[index - 1].close
        items[index] = Candle(items[index].open_time, prior, max(prior, close) * 1.01, min(prior, close) * 0.99, close, 5_000_000.0)
    return replace(series, candles_1h=tuple(items))


def with_activity_data(
    series: CandidateSeries,
    trade_multiplier: float,
    expand_recent_hourly_range: bool,
) -> CandidateSeries:
    def enrich(items, recent):
        values = []
        for index, item in enumerate(items):
            multiplier = trade_multiplier if index >= len(items) - recent else 1.0
            high = item.high
            low = item.low
            if expand_recent_hourly_range and recent == 6 and index >= len(items) - recent:
                high = max(item.open, item.close) + 0.02
                low = min(item.open, item.close) - 0.02
            values.append(replace(
                item,
                high=high,
                low=low,
                trade_count=round(100 * multiplier),
                taker_buy_quote_volume=item.quote_volume * 0.60,
            ))
        return tuple(values)

    return replace(
        series,
        candles_15m=enrich(series.candles_15m, 8),
        candles_1h=enrich(series.candles_1h, 6),
        candles_4h=enrich(series.candles_4h, 2),
    )


class ScoringTests(unittest.TestCase):
    def test_incomplete_current_candle_does_not_distort_activity_metrics(self):
        series = with_activity_data(orderly_series(), 1.0, False)
        last = series.candles_1h[-1]
        distorted = replace(
            series,
            candles_1h=series.candles_1h[:-1] + (replace(
                last,
                high=last.high * 1.5,
                low=last.low * 0.5,
                quote_volume=last.quote_volume * 100,
                trade_count=(last.trade_count or 1) * 100,
                taker_buy_quote_volume=last.quote_volume * 60,
            ),),
        )

        baseline = calculate_metrics(series)
        current = calculate_metrics(distorted)

        self.assertEqual(baseline.relative_volume, current.relative_volume)
        self.assertEqual(baseline.relative_trades_1h, current.relative_trades_1h)
        self.assertEqual(baseline.relative_volatility_1h, current.relative_volatility_1h)

    def test_in_play_rewards_relative_trades_and_relative_volatility(self):
        active = with_activity_data(orderly_series(), 3.0, True)
        quiet = with_activity_data(orderly_series(), 1.0, False)

        active_result = evaluate_candidate(active, now_ms=active.snapshot.observed_at)
        quiet_result = evaluate_candidate(quiet, now_ms=quiet.snapshot.observed_at)

        self.assertGreaterEqual(getattr(active_result.metrics, "relative_trades_1h", 0.0), 3.0)
        self.assertGreater(
            getattr(active_result.metrics, "relative_volatility_1h", 0.0),
            getattr(quiet_result.metrics, "relative_volatility_1h", 0.0),
        )
        self.assertAlmostEqual(0.60, getattr(active_result.metrics, "taker_buy_share_1h", 0.0))
        self.assertGreaterEqual(active_result.in_play_score - quiet_result.in_play_score, 15)

    def test_long_candidate_must_first_clear_in_play_activity_floor(self):
        series = orderly_series()
        end_ms = series.candles_1h[-1].open_time
        quiet = replace(
            series,
            candles_15m=candles(385, 900_000, hourly_step=0.004, recent_volume_multiplier=1.0, end_ms=end_ms),
            candles_1h=candles(169, HOUR_MS, hourly_step=0.004, recent_volume_multiplier=1.0, end_ms=end_ms),
            candles_4h=candles(43, 14_400_000, hourly_step=0.004, recent_volume_multiplier=1.0, end_ms=end_ms),
        )
        quiet = with_activity_data(quiet, 1.0, False)

        result = evaluate_candidate(quiet, now_ms=quiet.snapshot.observed_at)

        self.assertLess(result.in_play_score, 60)
        self.assertIn("not_in_play", result.exclusion_reasons)

    def test_elevated_volume_cooling_inside_held_balance_is_not_fading(self):
        series = with_activity_data(orderly_series(), 2.0, False)
        items = list(series.candles_1h)
        base = items[-7].close
        closes = [base * value for value in (1.10, 1.07, 1.075, 1.08, 1.085, 1.09)]
        volumes = [6_000_000, 3_000_000, 3_000_000, 1_400_000, 1_300_000, 1_200_000]
        for index, close, volume in zip(range(len(items) - 6, len(items)), closes, volumes):
            items[index] = replace(
                items[index],
                open=close * 0.998,
                high=close * 1.006,
                low=close * 0.994,
                close=close,
                quote_volume=volume,
                taker_buy_quote_volume=volume * 0.60,
            )
        balanced = replace(series, candles_1h=tuple(items))

        result = evaluate_candidate(balanced, now_ms=balanced.snapshot.observed_at)

        self.assertTrue(getattr(result.metrics, "post_impulse_balance", False))
        self.assertNotIn("fading_volume", result.exclusion_reasons)
        self.assertNotIn("volume_cooling", result.risks)
        self.assertEqual("баланс после импульса", result.stage)

    def test_bearish_daily_context_materially_reduces_long_quality(self):
        bullish = orderly_series()
        bearish_daily = candles(
            32,
            86_400_000,
            hourly_step=-0.0004,
            end_ms=bullish.candles_1d[-1].open_time,
        )

        bullish_result = evaluate_candidate(bullish, now_ms=bullish.snapshot.observed_at)
        bearish_result = evaluate_candidate(
            replace(bullish, candles_1d=bearish_daily),
            now_ms=bullish.snapshot.observed_at,
        )

        self.assertFalse(bearish_result.metrics.daily_trend_confirmed)
        self.assertGreaterEqual(bullish_result.long_score - bearish_result.long_score, 5)

    def test_extreme_negative_funding_is_flagged_as_short_squeeze_risk(self):
        series = orderly_series(funding=-0.0012)

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertIn("short_squeeze_funding", result.risks)

    def test_close_below_invalidation_breaks_long_scenario(self):
        series = orderly_series()
        hourly = list(series.candles_1h)
        hourly[-2] = replace(
            hourly[-2],
            open=0.52,
            high=0.53,
            low=0.49,
            close=0.50,
        )

        result = evaluate_candidate(
            replace(series, candles_1h=tuple(hourly)),
            now_ms=series.snapshot.observed_at,
        )

        self.assertGreater(result.invalidation_level, hourly[-2].close)
        self.assertIn("invalidation_breached", result.exclusion_reasons)
        self.assertEqual("сломанный импульс", result.stage)
        self.assertLess(result.long_score, 60)
        self.assertLess(result.invalidation_distance_pct, 0)

    def test_latest_completed_hourly_bar_is_fresh_during_next_hour(self):
        series = orderly_series()
        shifted_fifteen = tuple(
            replace(item, open_time=item.open_time + HOUR_MS)
            for item in series.candles_15m
        )
        observed_at = series.snapshot.observed_at + 61 * 60_000
        completed_only = replace(
            series,
            snapshot=replace(series.snapshot, observed_at=observed_at),
            candles_15m=shifted_fifteen,
        )

        try:
            result = evaluate_candidate(completed_only, now_ms=observed_at)
        except ValueError as exc:
            self.fail(str(exc))

        self.assertEqual("CYS", result.symbol)

    def test_distant_invalidation_is_reported_as_long_risk(self):
        series = orderly_series()
        hourly = list(series.candles_1h)
        for offset, index in enumerate(range(len(hourly) - 12, len(hourly))):
            low = hourly[index].close * (0.80 + 0.015 * offset)
            hourly[index] = replace(hourly[index], low=low)

        result = evaluate_candidate(
            replace(series, candles_1h=tuple(hourly)),
            now_ms=series.snapshot.observed_at,
        )

        self.assertGreater(result.invalidation_atr_multiple, 4.0)
        self.assertIn("distant_invalidation", result.risks)

    def test_bearish_btc_context_is_reported_and_reduces_dependent_long_quality(self):
        series = orderly_series()
        bullish = replace(
            series,
            btc_candles_1h=series.candles_1h,
            btc_candles_4h=series.candles_4h,
            btc_candles_1d=series.candles_1d,
        )
        bearish = replace(
            bullish,
            btc_candles_1h=candles(169, HOUR_MS, hourly_step=-0.004, end_ms=series.candles_1h[-1].open_time),
            btc_candles_4h=candles(43, 4 * HOUR_MS, hourly_step=-0.004, end_ms=series.candles_4h[-1].open_time),
        )

        bullish_result = evaluate_candidate(bullish, now_ms=series.snapshot.observed_at)
        bearish_result = evaluate_candidate(bearish, now_ms=series.snapshot.observed_at)

        self.assertTrue(hasattr(bearish_result.metrics, "btc_regime"))
        self.assertEqual("risk_off", bearish_result.metrics.btc_regime)
        self.assertIn("btc_risk_off", bearish_result.risks)
        self.assertLess(bearish_result.long_score, bullish_result.long_score)

    def test_invalidation_distance_is_normalized_by_typical_range(self):
        series = orderly_series()

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertTrue(hasattr(result, "invalidation_distance_pct"))
        self.assertGreater(result.invalidation_distance_pct, 0)
        self.assertGreater(result.invalidation_atr_multiple, 0)

    def test_high_activity_crowded_contract_separates_in_play_from_long_quality(self):
        series = orderly_series(funding=0.0011)

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertTrue(hasattr(result, "in_play_score"))
        self.assertTrue(hasattr(result, "long_score"))
        self.assertGreaterEqual(result.in_play_score, 60)
        self.assertLess(result.long_score, 60)
        self.assertEqual(result.long_score, result.score)
        self.assertIn("high_funding", result.exclusion_reasons)

    def test_confidence_uses_data_completeness_not_exchange_count(self):
        daily_only = orderly_series()
        complete = replace(
            daily_only,
            btc_candles_1h=daily_only.candles_1h,
            btc_candles_4h=daily_only.candles_4h,
        )
        one_source = replace(complete, sources=("binance",))
        three_sources = replace(complete, sources=("binance", "duplicate-a", "duplicate-b"))
        limited = replace(
            complete,
            candles_1d=(),
            btc_candles_1d=(),
            btc_candles_1h=(),
            btc_candles_4h=(),
        )

        one_source_result = evaluate_candidate(one_source, now_ms=complete.snapshot.observed_at)
        three_source_result = evaluate_candidate(three_sources, now_ms=complete.snapshot.observed_at)
        limited_result = evaluate_candidate(limited, now_ms=limited.snapshot.observed_at)

        self.assertEqual(one_source_result.confidence_score, three_source_result.confidence_score)
        self.assertGreater(one_source_result.confidence_score, limited_result.confidence_score)

    def test_in_play_is_not_boosted_by_multiple_exchange_labels(self):
        series = orderly_series()
        binance_only = evaluate_candidate(
            replace(series, sources=("binance",)),
            now_ms=series.snapshot.observed_at,
        )
        multi_exchange = evaluate_candidate(
            replace(series, sources=("binance", "duplicate-a", "duplicate-b")),
            now_ms=series.snapshot.observed_at,
        )

        self.assertEqual(binance_only.in_play_score, multi_exchange.in_play_score)

    def test_long_confirmation_is_not_boosted_by_multiple_exchange_labels(self):
        series = orderly_series()
        no_source = evaluate_candidate(
            replace(series, sources=()),
            now_ms=series.snapshot.observed_at,
        )
        binance_only = evaluate_candidate(
            replace(series, sources=("binance",)),
            now_ms=series.snapshot.observed_at,
        )
        multi_exchange = evaluate_candidate(
            replace(series, sources=("binance", "duplicate-a", "duplicate-b")),
            now_ms=series.snapshot.observed_at,
        )

        self.assertEqual(no_source.long_score, binance_only.long_score)
        self.assertEqual(binance_only.long_score, multi_exchange.long_score)
        self.assertEqual(5, no_source.breakdown.confirmation)
        self.assertEqual(
            binance_only.breakdown.confirmation,
            multi_exchange.breakdown.confirmation,
        )

    def test_multiday_pump_with_fast_reversal_is_marked_broken(self):
        series = orderly_series()
        items = list(series.candles_1h)
        start = items[-73].close
        for offset, index in enumerate(range(len(items) - 73, len(items))):
            if offset <= 66:
                close = start * (1.0 + 0.22 * offset / 66)
            else:
                close = start * (1.22 - 0.10 * (offset - 66) / 6)
            items[index] = replace(
                items[index],
                open=close * 1.002,
                high=close * 1.008,
                low=close * 0.992,
                close=close,
                quote_volume=3_000_000.0,
            )

        result = evaluate_candidate(
            replace(series, candles_1h=tuple(items)),
            now_ms=series.snapshot.observed_at,
        )

        self.assertEqual("сломанный импульс", result.stage)
        self.assertIn("recent_reversal", result.exclusion_reasons)

    def test_twenty_percent_six_hour_surge_is_overheated(self):
        series = orderly_series()
        fifteen = list(series.candles_15m)
        start = fifteen[-25].close
        for offset, index in enumerate(range(len(fifteen) - 25, len(fifteen))):
            close = start * (1.0 + 0.25 * offset / 24)
            fifteen[index] = replace(
                fifteen[index],
                open=close * 0.997,
                high=close * 1.01,
                low=close * 0.99,
                close=close,
                quote_volume=5_000_000.0,
            )

        result = evaluate_candidate(
            replace(series, candles_15m=tuple(fifteen)),
            now_ms=series.snapshot.observed_at,
        )

        self.assertGreater(result.metrics.return_6h_15m_pct, 20)
        self.assertEqual("перегрев", result.stage)
        self.assertTrue(result.excluded)

    def test_near_limit_funding_is_reported_as_crowded(self):
        series = orderly_series(funding=0.0008)

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertIn("crowded_funding", result.risks)

    def test_sharp_one_hour_drop_after_six_hour_rise_is_recent_reversal(self):
        series = orderly_series()
        fifteen = list(series.candles_15m)
        start = fifteen[-25].close
        closes = [start * (1.0 + 0.10 * offset / 20) for offset in range(21)]
        closes += [start * 1.08, start * 1.06, start * 1.04, start * 1.03]
        for close, index in zip(closes, range(len(fifteen) - 25, len(fifteen))):
            fifteen[index] = replace(
                fifteen[index],
                open=close * 1.003,
                high=close * 1.008,
                low=close * 0.992,
                close=close,
                quote_volume=3_000_000.0,
            )

        result = evaluate_candidate(
            replace(series, candles_15m=tuple(fifteen)),
            now_ms=series.snapshot.observed_at,
        )

        self.assertGreater(result.metrics.return_6h_15m_pct, 0)
        self.assertIn("recent_reversal", result.exclusion_reasons)

    def test_orderly_growth_scores_at_least_70(self):
        series = orderly_series()
        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertGreaterEqual(result.score, 70)
        self.assertLessEqual(result.breakdown.trend, 25)
        self.assertIn(result.stage, {"начальный импульс", "здоровое продолжение"})
        self.assertFalse(result.excluded)
        self.assertEqual("last_1h_higher_low", result.invalidation_method)

    def test_missing_or_bearish_timeframe_cannot_be_accepted(self):
        series = orderly_series()
        with self.assertRaisesRegex(ValueError, "15m candles"):
            evaluate_candidate(replace(series, candles_15m=()), now_ms=series.snapshot.observed_at)

        bearish_4h = tuple(
            replace(item, open=2.01 - index * 0.02, high=2.02 - index * 0.02,
                    low=1.98 - index * 0.02, close=2.0 - index * 0.02)
            for index, item in enumerate(series.candles_4h)
        )
        result = evaluate_candidate(replace(series, candles_4h=bearish_4h), now_ms=series.snapshot.observed_at)
        self.assertIn("timeframe_disagreement", result.exclusion_reasons)

    def test_short_gapped_or_stale_history_is_rejected(self):
        series = orderly_series()
        with self.assertRaisesRegex(ValueError, "1h history"):
            evaluate_candidate(replace(series, candles_1h=series.candles_1h[-20:]), now_ms=series.snapshot.observed_at)

        gapped = list(series.candles_1h)
        gapped[-2] = replace(gapped[-2], open_time=gapped[-2].open_time + HOUR_MS // 2)
        with self.assertRaisesRegex(ValueError, "1h candle cadence"):
            evaluate_candidate(replace(series, candles_1h=tuple(gapped)), now_ms=series.snapshot.observed_at)

        with self.assertRaisesRegex(ValueError, "15m candles are stale"):
            evaluate_candidate(series, now_ms=series.snapshot.observed_at + 6 * HOUR_MS)

    def test_twenty_four_to_seventy_two_hours_gets_limited_history_risk(self):
        series = orderly_series()
        result = evaluate_candidate(
            replace(
                series,
                candles_15m=series.candles_15m[-98:],
                candles_1h=series.candles_1h[-26:],
                candles_4h=series.candles_4h[-8:],
            ),
            now_ms=series.snapshot.observed_at,
        )

        self.assertIn("limited_history_24_72h", result.risks)
        self.assertEqual(24, result.metrics.return_4h_window_hours)

    def test_four_hour_candles_seventeen_hours_old_are_stale(self):
        series = orderly_series()
        stale_4h = tuple(
            replace(item, open_time=item.open_time - 17 * HOUR_MS)
            for item in series.candles_4h
        )

        with self.assertRaisesRegex(ValueError, "4h candles are stale"):
            evaluate_candidate(
                replace(series, candles_4h=stale_4h),
                now_ms=series.snapshot.observed_at,
            )

    def test_multicandle_impulse_losing_half_is_excluded(self):
        series = orderly_series()
        items = list(series.candles_1h)
        start = items[-25].close
        closes = [start * (1 + 0.50 * offset / 14) for offset in range(15)]
        closes += [start * (1.50 - 0.35 * offset / 9) for offset in range(1, 10)]
        for index, close in zip(range(len(items) - 24, len(items)), closes):
            items[index] = replace(items[index], open=close * 0.995, high=close * 1.01,
                                   low=close * 0.99, close=close, quote_volume=3_000_000)
        result = evaluate_candidate(replace(series, candles_1h=tuple(items)), now_ms=series.snapshot.observed_at)

        self.assertLess(result.metrics.impulse_retention, 0.5)
        self.assertIn("failed_impulse", result.exclusion_reasons)

    def test_one_candle_dump_is_excluded(self):
        series = one_candle_dump_series()
        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertTrue(result.excluded)
        self.assertIn("one_candle_impulse", result.exclusion_reasons)

    def test_hard_filters_have_specific_reasons(self):
        cases = (
            (orderly_series(quote_volume_24h=9_999_999.0), "low_liquidity"),
            (orderly_series(bid=1.0, ask=1.004), "wide_spread"),
            (orderly_series(funding=0.0011), "high_funding"),
        )
        for series, reason in cases:
            with self.subTest(reason=reason):
                result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)
                self.assertIn(reason, result.exclusion_reasons)

    def test_stale_snapshot_is_excluded(self):
        series = orderly_series()
        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at + 600_001)

        self.assertIn("stale_data", result.exclusion_reasons)

    def test_rising_price_with_fading_recent_volume_is_excluded(self):
        series = orderly_series()
        items = list(series.candles_1h)
        for index, volume in zip(range(len(items) - 7, len(items) - 1), [3_000_000, 3_000_000, 3_000_000, 1_400_000, 1_300_000, 1_200_000]):
            items[index] = replace(items[index], quote_volume=volume)
        rising_closes = [items[-5].close * 1.005, items[-5].close * 1.010, items[-5].close * 1.015]
        for index, close in zip(range(len(items) - 4, len(items) - 1), rising_closes):
            items[index] = replace(
                items[index],
                close=close,
                low=min(items[index].low, close),
                high=max(items[index].high, close),
            )
        series = replace(series, candles_1h=tuple(items))

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertIn("fading_volume", result.exclusion_reasons)

    def test_volume_contraction_during_pullback_is_not_fading_volume(self):
        series = orderly_series()
        items = list(series.candles_1h)
        for index, volume in zip(range(len(items) - 7, len(items) - 1), [3_000_000, 3_000_000, 3_000_000, 1_400_000, 1_300_000, 1_200_000]):
            items[index] = replace(items[index], quote_volume=volume)
        pullback_closes = [items[-5].close * 0.998, items[-5].close * 0.996, items[-5].close * 0.995]
        for index, close in zip(range(len(items) - 4, len(items) - 1), pullback_closes):
            items[index] = replace(items[index], close=close, low=min(items[index].low, close), high=max(items[index].high, close))
        series = replace(series, candles_1h=tuple(items))

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertNotIn("fading_volume", result.exclusion_reasons)
        self.assertIn("volume_cooling", result.risks)

    def test_parabolic_extension_with_crowded_funding_is_overheated(self):
        series = orderly_series(funding=0.0006)
        series = replace(series, candles_1h=candles(
            73, HOUR_MS, hourly_step=0.02, end_ms=series.candles_1h[-1].open_time,
        ))

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertEqual("перегрев", result.stage)
        self.assertTrue(result.excluded)

    def test_negative_72h_trend_is_not_a_multiday_long_candidate(self):
        series = orderly_series()
        items = list(series.candles_1h)
        start_index = len(items) - 73
        for offset, item in enumerate(items[-73:]):
            if offset <= 48:
                close = 2.0 - offset / 48
            else:
                close = 1.0 + (offset - 48) / 24 * 0.30
            index = start_index + offset
            items[index] = replace(item, open=close * 0.999, high=close * 1.003, low=close * 0.997, close=close)
        series = replace(series, candles_1h=tuple(items))

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertGreater(result.metrics.return_24h_pct, 20)
        self.assertLess(result.metrics.return_72h_pct, 0)
        self.assertIn("negative_72h_trend", result.exclusion_reasons)

    def test_thirty_percent_day_on_extreme_relative_volume_is_overheated(self):
        series = orderly_series()
        items = list(series.candles_1h)
        start = items[-25].close
        for offset, index in enumerate(range(len(items) - 25, len(items))):
            close = start * (1.0 + 0.35 * offset / 24)
            volume = 5_000_000.0 if offset >= 19 else items[index].quote_volume
            items[index] = replace(items[index], open=close * 0.998, high=close * 1.05, low=close * 0.85, close=close, quote_volume=volume)
        series = replace(series, candles_1h=tuple(items))

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertGreater(result.metrics.return_24h_pct, 30)
        self.assertGreater(result.metrics.relative_volume, 4)
        self.assertEqual("перегрев", result.stage)


if __name__ == "__main__":
    unittest.main()
