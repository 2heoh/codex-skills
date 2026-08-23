import argparse
import json
import math
import re
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Sequence

from .exchange import (
    HISTORY_COUNTS,
    INTERVALS_MS,
    BinanceFuturesClient,
    DataError,
    load_fixture,
)
from .levels import choose_invalidation, cluster_levels, pivot_prices
from .metrics import (
    atr_pct,
    quantile,
    relative_activity,
    relative_strength_pct,
    return_correlation,
    return_pct,
    true_ranges_pct,
)
from .models import AnalysisRequest, BotPlan, Candle, MarketBundle, validate_candles
from .regime import (
    REPORT_THRESHOLDS,
    classify_btc,
    classify_symbol,
    correlation_band,
    countertrend_entry_gate,
    decide_direction_and_verdict,
    is_countertrend,
    liquidity_gate,
)
from .render import render_markdown
from .settings import (
    COUNTERTREND_LIFECYCLE_HOURS,
    INTRADAY_HYPOTHESIS_MAX_AGE_HOURS,
    NoBotError,
    build_entry_signals,
    build_grid,
    build_stop_rules,
    build_take_profits,
    estimate_grid_loss,
    nearest_favorable_target_distance_pct,
    preflight_stop_gate_reasons,
)


def _ratio(values: Sequence[float], relation) -> float:
    if len(values) < 2:
        return 0.0
    return sum(relation(left, right) for left, right in zip(values, values[1:])) / (
        len(values) - 1
    )


def _trend_label(change_pct: float, noise_pct: float) -> str:
    if abs(change_pct) < 0.25 * noise_pct:
        return "flat"
    return "up" if change_pct > 0 else "down"


def _post_impulse_retention(candles: Sequence[Candle], direction: str) -> float:
    recent = candles[-24:]
    low = min(candle.low for candle in recent)
    high = max(candle.high for candle in recent)
    if high == low:
        return 0.5
    close = recent[-1].close
    retention = (close - low) / (high - low)
    if direction == "down":
        retention = (high - close) / (high - low)
    return max(0.0, min(1.0, retention))


def _adverse_move_pct(candle: Candle, direction: str) -> float:
    if direction == "long":
        return max(0.0, (candle.open - candle.low) / candle.open * 100.0)
    return max(0.0, (candle.high - candle.open) / candle.open * 100.0)


def _countertrend_confirmation(
    direction: str,
    current_price: float,
    atr15_pct: float,
    level_prices: Sequence[float],
    m15: Sequence[Candle],
) -> tuple[float | None, bool, bool, bool]:
    """Measure the structural zone, completed reaction and volume expansion."""
    maximum_zone_distance_pct = 2.5 * atr15_pct
    candidates = (
        [level for level in level_prices if level < current_price]
        if direction == "long"
        else [level for level in level_prices if level > current_price]
    )
    candidates = [
        level
        for level in candidates
        if abs(level - current_price) / current_price * 100.0
        <= maximum_zone_distance_pct
    ]
    zone_price = (
        max(candidates)
        if direction == "long" and candidates
        else min(candidates)
        if direction == "short" and candidates
        else None
    )
    if zone_price is None:
        return None, False, False, False

    latest = m15[-1]
    tolerance_pct = max(0.50 * atr15_pct, 0.05)
    if direction == "long":
        touched = latest.low <= zone_price * (1.0 + tolerance_pct / 100.0)
        reacted = touched and latest.close > latest.open and latest.close > zone_price
    else:
        touched = latest.high >= zone_price * (1.0 - tolerance_pct / 100.0)
        reacted = touched and latest.close < latest.open and latest.close < zone_price
    baseline_volume = median(candle.quote_volume for candle in m15[-21:-1])
    volume_confirmed = (
        baseline_volume > 0 and latest.quote_volume >= 1.5 * baseline_volume
    )
    return zone_price, True, reacted, volume_confirmed


def _directional_pivot_prices(
    candles: Sequence[Candle], direction: str, width: int = 2
) -> list[float]:
    """Return confirmed H1 swing lows for LONG or swing highs for SHORT."""
    values: list[float] = []
    for index in range(width, len(candles) - width):
        current = candles[index]
        neighbours = (
            list(candles[index - width : index])
            + list(candles[index + 1 : index + width + 1])
        )
        if direction == "long" and all(
            current.low < candle.low for candle in neighbours
        ):
            values.append(current.low)
        if direction == "short" and all(
            current.high > candle.high for candle in neighbours
        ):
            values.append(current.high)
    return values


def _aligned_closes(
    left: Sequence[Candle], right: Sequence[Candle], limit: int
) -> tuple[list[float], list[float]]:
    right_by_time = {candle.open_time_ms: candle.close for candle in right}
    pairs = [
        (candle.close, right_by_time[candle.open_time_ms])
        for candle in left
        if candle.open_time_ms in right_by_time
    ][-limit:]
    return [left_close for left_close, _ in pairs], [right_close for _, right_close in pairs]


def _hard_stop_price(direction: str, invalidation: float, atr15_pct: float) -> float:
    stop_buffer_pct = min(max(atr15_pct * 0.35, 0.10), atr15_pct * 0.50)
    if direction == "long":
        return invalidation * (1.0 - stop_buffer_pct / 100.0)
    return invalidation * (1.0 + stop_buffer_pct / 100.0)


def _iso_utc(milliseconds: int) -> str:
    return (
        datetime.fromtimestamp(milliseconds / 1000.0, timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _backtest_checks(
    request: AnalysisRequest,
    observed_at_ms: int,
    verdict: str,
    atr15_pct: float,
    grid,
    take_profits,
    risk,
) -> tuple[str, ...]:
    if request.in_play_start_ms is not None:
        start = datetime.fromtimestamp(
            request.in_play_start_ms / 1000.0, timezone.utc
        )
        context_start = start - timedelta(hours=72)
        window = (
            f"Begin at {_iso_utc(int(context_start.timestamp() * 1000))}, exactly 72 hours "
            f"before in_play_start {_iso_utc(request.in_play_start_ms)}."
        )
    else:
        end = datetime.fromtimestamp(observed_at_ms / 1000.0, timezone.utc)
        start = end - timedelta(days=30)
        window = (
            f"No in_play_start supplied: use at least 30 completed days from "
            f"{_iso_utc(int(start.timestamp() * 1000))} through {_iso_utc(observed_at_ms)}."
        )

    checks = [
        window,
        "Use the movement window as in-sample context and reserve its last 30% as out-of-sample.",
        "Fewer than 20 completed trades is insufficient for parameter comparison.",
    ]
    if grid is not None:
        depths = (0.85 * grid.depth_pct, grid.depth_pct, 1.15 * grid.depth_pct)
        checks.append(
            "Test grid depth at -15%, base and +15%: "
            + ", ".join(f"{value:.4f}%" for value in depths)
            + "."
        )
    else:
        verdict_label = "WAIT" if verdict == "WAIT" else "NO BOT"
        checks.append(
            f"{verdict_label} has no base grid: do not synthesize runnable depth; only compare "
            "-15%, base and +15% after a valid base hypothesis exists."
        )

    delta = 0.25 * atr15_pct
    if take_profits:
        variants = []
        for take in take_profits:
            values = (
                max(0.0, take.target_pct - delta),
                take.target_pct,
                take.target_pct + delta,
            )
            variants.append(
                f"TP{take.number}={values[0]:.4f}/{values[1]:.4f}/{values[2]:.4f}%"
            )
        checks.append(
            f"Test TP at base plus/minus 0.25 * ATR15 ({delta:.4f} pp): "
            + "; ".join(variants)
            + "."
        )
    else:
        checks.append(
            f"Test TP at base plus/minus 0.25 * ATR15 ({delta:.4f} pp) only after a valid base target exists."
        )
    if risk is not None:
        values = (
            max(0.0, risk.loss_pct_of_notional - delta),
            risk.loss_pct_of_notional,
            risk.loss_pct_of_notional + delta,
        )
        checks.append(
            f"Test SL distance at base plus/minus 0.25 * ATR15 ({delta:.4f} pp): "
            f"{values[0]:.4f}/{values[1]:.4f}/{values[2]:.4f}% of notional."
        )
    else:
        checks.append(
            f"Test SL at base plus/minus 0.25 * ATR15 ({delta:.4f} pp) only after a valid hard stop exists."
        )
    checks.extend(
        (
            "Change only one parameter group per run.",
            "Include commission, slippage, funding and full-grid fills in every run.",
        )
    )
    return tuple(checks)


def _limitations(
    request: AnalysisRequest,
    spread_pct: float | None,
    funding_pct: float | None,
    instrument_rules_provenance: str,
) -> tuple[str, ...]:
    items = [
        "Analysis uses completed M5, M15, H1, H4 and D1 candles only.",
        "This output is for manual Veles setup and never places or manages orders.",
        "A historical calculation does not establish future profitability.",
    ]
    if request.leverage is None:
        items.append("Leverage is unknown; USDT loss and order-notional compatibility are unavailable.")
    if request.fee_pct_per_side is None or request.slippage_pct is None:
        items.append("Execution costs are incomplete; take-profit values are gross, not net.")
    if spread_pct is None:
        items.append("historical_spread_unavailable")
    if funding_pct is None:
        items.append("historical_funding_unavailable")
    if (
        request.analysis_end_ms is not None
        and instrument_rules_provenance.startswith("current Binance")
    ):
        items.append(
            "Historical replay uses current Binance /fapi/v1/exchangeInfo for "
            "contract status, tick size and min notional; these rules are not a "
            "historical snapshot."
        )
    return tuple(items)


def _validate_bundle(request: AnalysisRequest, bundle: MarketBundle) -> None:
    try:
        if bundle.symbol != request.symbol:
            raise ValueError("bundle symbol does not match request")
        if bundle.observed_at_ms <= 0:
            raise ValueError("invalid observation time")
        if bundle.spread_pct is not None and (
            bundle.spread_pct < 0 or not math.isfinite(bundle.spread_pct)
        ):
            raise ValueError("invalid spread")
        if bundle.funding_pct is not None and not math.isfinite(bundle.funding_pct):
            raise ValueError("invalid funding")
        for group_name, group in (
            (request.symbol, bundle.candles),
            ("BTCUSDT", bundle.btc_candles),
        ):
            for interval, interval_ms in INTERVALS_MS.items():
                candles = tuple(group[interval])
                validate_candles(candles, interval_ms, HISTORY_COUNTS[interval])
                last_close = candles[-1].open_time_ms + interval_ms - 1
                if last_close > bundle.observed_at_ms:
                    raise ValueError(f"{group_name} {interval} contains an incomplete candle")
                if bundle.observed_at_ms - last_close > interval_ms:
                    raise ValueError(f"{group_name} {interval} history is stale")
    except (KeyError, TypeError, ValueError) as exc:
        raise DataError(f"market bundle {request.symbol}: {exc}") from exc


def analyze(request: AnalysisRequest, bundle: MarketBundle) -> BotPlan:
    """Build one deterministic, non-executing Veles intraday plan."""
    _validate_bundle(request, bundle)
    candles = bundle.candles
    btc_candles = bundle.btc_candles
    m15 = candles["15m"]
    h1 = candles["1h"]
    h4 = candles["4h"]
    d1 = candles["1d"]
    btc_h1 = btc_candles["1h"]
    btc_h4 = btc_candles["4h"]
    btc_d1 = btc_candles["1d"]

    current_price = m15[-1].close
    atr15 = atr_pct(m15, 14)
    h1_atr = atr_pct(h1, 14)
    h4_atr = atr_pct(h4, 14)
    h1_return_24h = return_pct(h1, 24)
    h4_return_72h = return_pct(h4, 18)
    extension_6h = return_pct(h1, 6)
    h1_direction = _trend_label(h1_return_24h, h1_atr)
    h4_direction = _trend_label(h4_return_72h, h4_atr)
    recent_h1 = h1[-24:]
    higher_low_ratio = _ratio([candle.low for candle in recent_h1], lambda a, b: b > a)
    lower_high_ratio = _ratio([candle.high for candle in recent_h1], lambda a, b: b < a)
    retention = _post_impulse_retention(
        h1, "up" if h4_return_72h >= 0 else "down"
    )
    activity_expansion = relative_activity(
        [candle.quote_volume for candle in h1], recent=6, baseline=24
    )
    trade_activity = None
    if all(candle.trade_count is not None for candle in h1):
        trade_activity = relative_activity(
            [float(candle.trade_count) for candle in h1], recent=6, baseline=24
        )
    relative_volatility = relative_activity(
        true_ranges_pct(m15), recent=12, baseline=96
    )
    symbol_regime = classify_symbol(
        h1_direction,
        h4_direction,
        higher_low_ratio,
        lower_high_ratio,
        retention,
        extension_6h,
        activity_expansion,
    )

    btc_h1_return = return_pct(btc_h1, 24)
    btc_h4_return = return_pct(btc_h4, 18)
    btc_regime = classify_btc(btc_h1_return, btc_h4_return)
    d1_left, d1_right = _aligned_closes(d1, btc_d1, 31)
    h1_left, h1_right = _aligned_closes(h1, btc_h1, 169)
    strategic_correlation = return_correlation(d1_left, d1_right, 14)
    tactical_correlation = return_correlation(h1_left, h1_right, 48)
    strategic_band = correlation_band(strategic_correlation)
    tactical_band = correlation_band(tactical_correlation)
    relative_strength_24h = relative_strength_pct(h1, btc_h1, 24)
    relative_strength_7d = relative_strength_pct(h1, btc_h1, 168)
    if relative_strength_24h is None:
        relative_strength_24h = 0.0

    verdict, direction, decision_reasons = decide_direction_and_verdict(
        requested=request.direction,
        symbol_regime=symbol_regime,
        btc_regime=btc_regime,
        tactical_correlation=tactical_correlation,
        relative_strength_24h_pct=relative_strength_24h,
        overheated=symbol_regime == "overheated",
    )
    reasons = list(decision_reasons)
    countertrend = direction is not None and is_countertrend(
        direction, symbol_regime
    )
    lifecycle_hours = (
        COUNTERTREND_LIFECYCLE_HOURS
        if countertrend
        else INTRADAY_HYPOTHESIS_MAX_AGE_HOURS
    )
    if request.max_loss_pct is not None and request.leverage is None:
        verdict = "NO BOT"
        reasons.append("max_loss_unverifiable_without_leverage")
    quote_volume_24h = sum(candle.quote_volume for candle in h1[-24:])
    if direction is not None:
        liquid, liquidity_reasons = liquidity_gate(
            quote_volume_24h,
            bundle.spread_pct,
            bundle.funding_pct,
            atr15,
            direction,
        )
        if not liquid:
            verdict = "NO BOT"
            reasons.extend(liquidity_reasons)

    level_tolerance = max(0.50 * atr15, 0.05)
    entry_levels = cluster_levels(
        pivot_prices(h1, width=2) + pivot_prices(m15[-96:], width=2),
        level_tolerance,
    )
    invalidation = None
    btc_invalidation = None
    if direction is not None:
        structural_levels = cluster_levels(
            _directional_pivot_prices(h1, direction, width=2),
            level_tolerance,
        )
        invalidation = choose_invalidation(
            direction, current_price, structural_levels
        )
        if invalidation is None:
            # The completed H1 range boundary is the spec's non-pivot base fallback.
            boundary = (
                min(candle.low for candle in recent_h1)
                if direction == "long"
                else max(candle.high for candle in recent_h1)
            )
            invalidation = choose_invalidation(direction, current_price, [boundary])
        if invalidation is not None:
            entry_levels = cluster_levels(
                entry_levels + [invalidation], level_tolerance
            )

        if invalidation is not None and (
            (direction == "long" and h1[-1].close <= invalidation)
            or (direction == "short" and h1[-1].close >= invalidation)
        ):
            verdict = "NO BOT"
            reasons.append("h1_invalidation_already_breached")

        btc_price = btc_h1[-1].close
        btc_levels = cluster_levels(
            _directional_pivot_prices(btc_h1, direction, width=2),
            max(0.50 * atr_pct(btc_h1), 0.05),
        )
        btc_invalidation = choose_invalidation(direction, btc_price, btc_levels)
        if btc_invalidation is None:
            btc_boundary = (
                min(candle.low for candle in btc_h1[-24:])
                if direction == "long"
                else max(candle.high for candle in btc_h1[-24:])
            )
            btc_invalidation = choose_invalidation(direction, btc_price, [btc_boundary])

    countertrend_zone_price = None
    countertrend_zone_confirmed = False
    countertrend_reaction_confirmed = False
    countertrend_volume_confirmed = False
    if countertrend and direction is not None:
        (
            countertrend_zone_price,
            countertrend_zone_confirmed,
            countertrend_reaction_confirmed,
            countertrend_volume_confirmed,
        ) = _countertrend_confirmation(
            direction,
            current_price,
            atr15,
            entry_levels,
            m15,
        )
        gate_verdict, gate_reasons = countertrend_entry_gate(
            direction,
            symbol_regime,
            zone_confirmed=countertrend_zone_confirmed,
            reaction_confirmed=countertrend_reaction_confirmed,
            volume_confirmed=countertrend_volume_confirmed,
        )
        if gate_verdict == "NO BOT":
            verdict = "NO BOT"
        elif gate_verdict == "WAIT" and verdict != "NO BOT":
            verdict = "WAIT"
        reasons.extend(gate_reasons)

    btc_atr = atr_pct(btc_h1, 14)
    btc_last_move = return_pct(btc_h1, 1)
    preflight_reasons = preflight_stop_gate_reasons(
        direction,
        btc_last_move,
        btc_atr,
        bundle.observed_at_ms,
        request.in_play_start_ms,
        lifecycle_hours=lifecycle_hours,
    )
    expired = any(
        reason.startswith(
            ("hypothesis_expired_", "countertrend_lifecycle_expired_")
        )
        for reason in preflight_reasons
    )
    if expired:
        verdict = "NO BOT"
    elif "btc_shock" in preflight_reasons and verdict != "NO BOT":
        verdict = "WAIT"
    reasons.extend(preflight_reasons)
    btc_near_invalidation = False
    if btc_invalidation is not None:
        btc_near_invalidation = (
            abs(btc_h1[-1].close - btc_invalidation) / btc_h1[-1].close * 100.0
            <= btc_atr
        )

    median_h1_true_range = median(true_ranges_pct(h1)[-72:])
    hard_stop = (
        _hard_stop_price(direction, invalidation, atr15)
        if direction is not None and invalidation is not None
        else None
    )
    hard_stop_distance_pct = (
        abs(current_price - hard_stop) / current_price * 100.0
        if hard_stop is not None
        else None
    )
    maximum_hard_stop_distance_pct = 4.0 * median_h1_true_range
    if (
        hard_stop_distance_pct is not None
        and hard_stop_distance_pct > maximum_hard_stop_distance_pct
    ):
        verdict = "NO BOT"
        reasons.append("hard_stop_exceeds_4_h1_true_range")

    metrics: dict[str, object] = {
        "current_price": current_price,
        "atr15_pct": atr15,
        "median_true_range_m15_pct": median(true_ranges_pct(m15)[-96:]),
        "median_true_range_h1_pct": median_h1_true_range,
        "quote_volume_24h": quote_volume_24h,
        "spread_pct": bundle.spread_pct,
        "funding_pct": bundle.funding_pct,
        "instrument_rules_provenance": bundle.instrument_rules_provenance,
        "h1_return_24h_pct": h1_return_24h,
        "h4_return_72h_pct": h4_return_72h,
        "extension_6h_pct": extension_6h,
        "higher_low_ratio": higher_low_ratio,
        "lower_high_ratio": lower_high_ratio,
        "post_impulse_retention": retention,
        "activity_expansion": activity_expansion,
        "relative_trade_activity": trade_activity,
        "relative_volatility": relative_volatility,
        "symbol_regime": symbol_regime,
        "invalidation_price": invalidation,
        "hard_stop_price": hard_stop,
        "hard_stop_distance_pct": hard_stop_distance_pct,
        "maximum_hard_stop_distance_pct": maximum_hard_stop_distance_pct,
        "entry_zone_width_pct": None,
        "countertrend": countertrend,
        "countertrend_zone_price": countertrend_zone_price,
        "countertrend_zone_confirmed": countertrend_zone_confirmed,
        "countertrend_reaction_confirmed": countertrend_reaction_confirmed,
        "countertrend_volume_confirmed": countertrend_volume_confirmed,
        "lifecycle_hours": lifecycle_hours,
        "report_thresholds": dict(REPORT_THRESHOLDS),
    }
    btc = {
        "regime": btc_regime,
        "h1_return_24h_pct": btc_h1_return,
        "h4_return_72h_pct": btc_h4_return,
        "strategic_correlation_d1": strategic_correlation,
        "strategic_correlation_band": strategic_band,
        "tactical_correlation_h1": tactical_correlation,
        "tactical_correlation_band": tactical_band,
        "relative_strength_24h_pct": relative_strength_24h,
        "relative_strength_7d_pct": relative_strength_7d,
        "invalidation_price": btc_invalidation,
        "near_invalidation": btc_near_invalidation,
        "h1_atr_pct": btc_atr,
        "last_h1_move_pct": btc_last_move,
        "last_h1_move_atr": btc_last_move / btc_atr if btc_atr > 0 else None,
    }

    grid = None
    take_profits = ()
    stop_matrix = ()
    entry_signals = ()
    risk = None
    if verdict != "NO BOT" and direction is not None:
        if invalidation is None:
            verdict = "NO BOT"
            reasons.append("no_structural_invalidation")
        else:
            recent_m15 = m15[-96:]
            recent_h1_for_adverse = h1[-72:]
            adverse_p80 = max(
                quantile(
                    [_adverse_move_pct(candle, direction) for candle in recent_m15],
                    0.80,
                ),
                quantile(
                    [
                        _adverse_move_pct(candle, direction)
                        for candle in recent_h1_for_adverse
                    ],
                    0.80,
                ),
            )
            metrics["adverse_p80_pct"] = adverse_p80
            try:
                grid = build_grid(
                    direction,
                    current_price,
                    invalidation,
                    atr15,
                    adverse_p80,
                    entry_levels,
                    bundle.rules,
                    request,
                )
                metrics["entry_zone_width_pct"] = grid.depth_pct
                nearest_target_distance = nearest_favorable_target_distance_pct(
                    direction,
                    grid.average_entry,
                    entry_levels,
                    fallback_pct=2.0 * atr15,
                )
                tp_request = (
                    request
                    if (
                        bundle.spread_pct is not None
                        and bundle.funding_pct is not None
                    )
                    else replace(
                        request, fee_pct_per_side=None, slippage_pct=None
                    )
                )
                take_profits = build_take_profits(
                    direction,
                    grid.average_entry,
                    atr15,
                    bundle.spread_pct if bundle.spread_pct is not None else 0.0,
                    nearest_target_distance,
                    tp_request,
                )
                entry_signals = build_entry_signals(
                    direction,
                    symbol_regime,
                    activity_confirmed=bool(
                        countertrend
                        or (activity_expansion is not None and activity_expansion >= 1.5)
                        or (trade_activity is not None and trade_activity >= 1.5)
                    ),
                    countertrend_zone_price=countertrend_zone_price,
                )
                stop_matrix = build_stop_rules(
                    direction,
                    invalidation,
                    atr15,
                    btc_invalidation=btc_invalidation,
                    correlation_band=tactical_band,
                    request=request,
                    lifecycle_hours=lifecycle_hours,
                )
                risk = estimate_grid_loss(direction, grid, hard_stop, request)
                if (
                    request.max_loss_pct is not None
                    and request.leverage is not None
                ):
                    loss_pct_of_deposit = (
                        risk.loss_pct_of_notional * request.leverage
                    )
                    metrics["estimated_loss_pct_of_deposit"] = loss_pct_of_deposit
                    if loss_pct_of_deposit > request.max_loss_pct:
                        verdict = "NO BOT"
                        reasons.append(
                            "estimated_loss_exceeds_max_loss_pct_of_deposit"
                        )
            except (NoBotError, ValueError) as exc:
                verdict = "NO BOT"
                reasons.append(str(exc))

    if verdict == "NO BOT":
        grid = None
        take_profits = ()
        entry_signals = ()
        conservative_alternative = None
    else:
        ambiguity: list[str] = []
        if btc_regime == "mixed" and btc_near_invalidation:
            ambiguity.append("btc_mixed_near_invalidation")
        if (
            strategic_band != "unavailable"
            and tactical_band != "unavailable"
            and strategic_band != tactical_band
        ):
            ambiguity.append("d1_h1_correlation_bands_disagree")
        if relative_volatility is not None and relative_volatility > 1.5:
            ambiguity.append("relative_volatility_above_1_5")
        if grid is not None and grid.depth_pct > 3.0 * atr15:
            ambiguity.append("entry_zone_wider_than_3_atr15")
        conservative_alternative = None
        if ambiguity and grid is not None and direction is not None and hard_stop is not None:
            conservative_alternative = {
                "direction": direction,
                "hard_stop_price": hard_stop,
                "extra_trigger_confirmation": "one additional completed M15 trigger confirmation",
                "order_count": max(3, len(grid.orders) - 1),
                "lifecycle_hours": max(6.0, lifecycle_hours / 2.0),
                "base_lifecycle_hours": lifecycle_hours,
                "ambiguity_triggers": tuple(ambiguity),
            }

    if not reasons:
        reasons.append("base_conditions_satisfied")
    backtest_checks = _backtest_checks(
        request,
        bundle.observed_at_ms,
        verdict,
        atr15,
        grid,
        take_profits,
        risk,
    )
    return BotPlan(
        request=request,
        observed_at_ms=bundle.observed_at_ms,
        verdict=verdict,
        direction=direction,
        reasons=tuple(dict.fromkeys(reasons)),
        metrics=metrics,
        btc=btc,
        entry_signals=entry_signals,
        grid=grid,
        take_profits=take_profits,
        stop_matrix=stop_matrix,
        risk=risk,
        conservative_alternative=conservative_alternative,
        backtest_checks=backtest_checks,
        limitations=_limitations(
            request,
            bundle.spread_pct,
            bundle.funding_pct,
            bundle.instrument_rules_provenance,
        ),
    )


def _parse_iso8601(value: str) -> int:
    normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a valid ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        milliseconds = int(parsed.timestamp() * 1000)
    except (OSError, OverflowError, ValueError) as exc:
        raise argparse.ArgumentTypeError("timestamp is outside the supported range") from exc
    if milliseconds <= 0:
        raise argparse.ArgumentTypeError("timestamp must be after 1970-01-01")
    return milliseconds


def _finite_number(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed):
        raise argparse.ArgumentTypeError("must be finite")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Calculate one non-executing Binance Futures configuration for Veles."
    )
    parser.add_argument("symbol")
    parser.add_argument("--direction", choices=("auto", "long", "short"), default="auto")
    parser.add_argument("--deposit", type=_finite_number)
    parser.add_argument("--leverage", type=_finite_number)
    parser.add_argument("--max-loss-pct", type=_finite_number)
    parser.add_argument("--fee-pct-per-side", type=_finite_number)
    parser.add_argument("--slippage-pct", type=_finite_number)
    parser.add_argument("--analysis-end", type=_parse_iso8601)
    parser.add_argument("--in-play-start", type=_parse_iso8601)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    return parser


def _request_from_args(args: argparse.Namespace) -> AnalysisRequest:
    symbol = args.symbol.upper()
    base_symbol = symbol[:-4] if symbol.endswith("USDT") else symbol
    if not re.fullmatch(r"[A-Z0-9]{1,20}", base_symbol):
        raise ValueError("symbol must contain only letters and digits")
    for name in ("fee_pct_per_side", "slippage_pct"):
        value = getattr(args, name)
        if value is not None and value < 0:
            raise ValueError(f"{name} must be non-negative")
    if (
        args.analysis_end is not None
        and args.in_play_start is not None
        and args.in_play_start > args.analysis_end
    ):
        raise ValueError("in_play_start must not be after analysis_end")
    return AnalysisRequest(
        symbol=args.symbol,
        direction=args.direction,
        deposit=args.deposit,
        leverage=args.leverage,
        max_loss_pct=args.max_loss_pct,
        fee_pct_per_side=args.fee_pct_per_side,
        slippage_pct=args.slippage_pct,
        analysis_end_ms=args.analysis_end,
        in_play_start_ms=args.in_play_start,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        request = _request_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        bundle = (
            load_fixture(args.fixture, request)
            if args.fixture is not None
            else BinanceFuturesClient().load_bundle(request)
        )
        plan = analyze(request, bundle)
    except DataError as exc:
        print(f"market data error: {exc}", file=sys.stderr)
        return 3
    if args.format == "json":
        print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_markdown(plan))
    return 0
