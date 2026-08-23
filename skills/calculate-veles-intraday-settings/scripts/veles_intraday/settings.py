import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from .models import (
    AnalysisRequest,
    GridOrder,
    GridPlan,
    InstrumentRules,
    RiskEstimate,
    SignalSpec,
    StopRule,
    TakeProfit,
)
from .regime import is_countertrend


class NoBotError(ValueError):
    pass


BTC_SHOCK_ATR_MULTIPLE = 2.5
INTRADAY_HYPOTHESIS_MAX_AGE_HOURS = 24.0
COUNTERTREND_LIFECYCLE_HOURS = 12.0
HOUR_MS = 60 * 60 * 1000


def _validate_direction(direction: str) -> None:
    if direction not in {"long", "short"}:
        raise ValueError("direction must be long or short")


def preflight_stop_gate_reasons(
    direction: str | None,
    btc_h1_move_pct: float,
    btc_h1_atr_pct: float,
    observed_at_ms: int,
    in_play_start_ms: int | None,
    lifecycle_hours: float = INTRADAY_HYPOTHESIS_MAX_AGE_HOURS,
) -> tuple[str, ...]:
    """Return measured stop gates that must be applied before settings exist."""
    if direction is not None:
        _validate_direction(direction)
    if (
        not math.isfinite(btc_h1_move_pct)
        or not math.isfinite(btc_h1_atr_pct)
        or btc_h1_atr_pct <= 0
    ):
        raise ValueError("BTC H1 move and ATR must be finite and ATR positive")
    if observed_at_ms <= 0:
        raise ValueError("observation time must be positive")
    if not math.isfinite(lifecycle_hours) or lifecycle_hours <= 0:
        raise ValueError("lifecycle must be finite and positive")

    reasons: list[str] = []
    if direction is not None:
        adverse_move_pct = (
            -btc_h1_move_pct if direction == "long" else btc_h1_move_pct
        )
        shock_threshold_pct = BTC_SHOCK_ATR_MULTIPLE * btc_h1_atr_pct
        if adverse_move_pct >= shock_threshold_pct or math.isclose(
            adverse_move_pct,
            shock_threshold_pct,
            rel_tol=1e-12,
            abs_tol=1e-12,
        ):
            reasons.append("btc_shock")

    if in_play_start_ms is not None:
        age_ms = observed_at_ms - in_play_start_ms
        expiry_ms = int(lifecycle_hours * HOUR_MS)
        if age_ms >= expiry_ms:
            reasons.append(
                "hypothesis_expired_24h"
                if math.isclose(
                    lifecycle_hours,
                    INTRADAY_HYPOTHESIS_MAX_AGE_HOURS,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                else f"countertrend_lifecycle_expired_{lifecycle_hours:g}h"
            )
    return tuple(reasons)


def _signal(
    name: str,
    timeframe: str,
    direction: str,
    parameters: dict[str, object],
    *,
    lifetime: str = "3 completed M15 trigger candles",
    cancellation: str = "cancel when the H1 context is invalidated",
) -> SignalSpec:
    return SignalSpec(
        name=name,
        timeframe=timeframe,
        direction=direction,
        parameters=parameters,
        logic="AND",
        lifetime=lifetime,
        cancellation=cancellation,
    )


def build_entry_signals(
    direction: str,
    symbol_regime: str,
    activity_confirmed: bool,
    countertrend_zone_price: float | None = None,
) -> tuple[SignalSpec, ...]:
    """Return context, trigger and activity confirmation without duplicate oscillators."""
    _validate_direction(direction)
    long = direction == "long"
    countertrend = is_countertrend(direction, symbol_regime)
    if countertrend and (
        countertrend_zone_price is None or countertrend_zone_price <= 0
    ):
        raise NoBotError("countertrend_zone_missing")
    lifetime = (
        "1 completed M15 trigger candle"
        if countertrend
        else "3 completed M15 trigger candles"
    )
    cancellation = (
        "cancel after 1 completed M15 trigger candle or when the H1 context is invalidated"
        if countertrend
        else "cancel when the H1 context is invalidated"
    )
    signals = [
        _signal(
            "Trend Switch / EMA slope",
            "H1",
            direction,
            {
                "period": 20,
                "condition": (
                    "close above EMA20 and EMA20 rising"
                    if long
                    else "close below EMA20 and EMA20 falling"
                ),
            },
            lifetime=lifetime,
            cancellation=cancellation,
        ),
        _signal(
            "Vortex",
            "M15",
            direction,
            {
                "period": 14,
                "condition": (
                    "VI+ crosses above VI-" if long else "VI- crosses above VI+"
                ),
            },
            lifetime=lifetime,
            cancellation=cancellation,
        ),
    ]

    if countertrend:
        signals.append(
            _signal(
                "Countertrend zone reaction",
                "M15",
                direction,
                {
                    "zone_price": countertrend_zone_price,
                    "condition": (
                        "completed M15 touches the zone and closes above both the zone and its open"
                        if long
                        else "completed M15 touches the zone and closes below both the zone and its open"
                    ),
                    "confirmation": "price reaction at a confirmed structural zone",
                },
                lifetime=lifetime,
                cancellation=cancellation,
            )
        )

    if activity_confirmed or countertrend:
        signals.append(
            _signal(
                "Volume detector",
                "M15",
                direction,
                {
                    "lookback": 20,
                    "threshold": 1.5,
                    "condition": "completed volume >= 1.5 times median volume",
                },
                lifetime=lifetime,
                cancellation=cancellation,
            )
        )
    if countertrend:
        signals.append(
            _signal(
                "RSI",
                "M15",
                direction,
                {
                    "period": 14,
                    "condition": "exit from <30" if long else "exit from >70",
                    "guard_only": True,
                },
                lifetime=lifetime,
                cancellation=cancellation,
            )
        )
    return tuple(signals)


def _spaced_offsets(first: float, final: float, count: int) -> list[float]:
    if count == 1:
        return [final]
    gap_count = count - 1
    raw_gaps = [1.15**index for index in range(gap_count)]
    scale = (final - first) / sum(raw_gaps)
    offsets = [first]
    for gap in raw_gaps:
        offsets.append(offsets[-1] + gap * scale)
    offsets[-1] = final
    return offsets


def _level_offsets(
    direction: str,
    current_price: float,
    level_prices: list[float],
    first: float,
    final: float,
) -> list[float]:
    offsets: set[float] = set()
    for level in level_prices:
        if level <= 0:
            raise ValueError("level prices must be positive")
        if direction == "long" and level < current_price:
            offset = (current_price - level) / current_price * 100.0
        elif direction == "short" and level > current_price:
            offset = (level - current_price) / current_price * 100.0
        else:
            continue
        if first <= offset <= final:
            offsets.add(offset)
    return sorted(offsets)


def _snap_offsets_to_levels(
    offsets: list[float],
    level_offsets: list[float],
    minimum_spacing_pct: float,
) -> list[float]:
    if not level_offsets:
        return offsets
    available = set(range(1, len(offsets) - 1))
    snapped = list(offsets)
    for level_offset in level_offsets:
        if any(math.isclose(level_offset, existing, abs_tol=1e-12) for existing in snapped):
            continue
        for index in sorted(
            available, key=lambda candidate: abs(snapped[candidate] - level_offset)
        ):
            candidate_offsets = list(snapped)
            candidate_offsets[index] = level_offset
            candidate_offsets.sort()
            if all(
                right - left >= minimum_spacing_pct
                for left, right in zip(candidate_offsets, candidate_offsets[1:])
            ):
                snapped = candidate_offsets
                available.remove(index)
                break
    return sorted(snapped)


def _round_to_tick(price: float, tick_size: float, direction: str) -> float:
    price_decimal = Decimal(str(round(price, 12)))
    tick_decimal = Decimal(str(tick_size))
    rounding = ROUND_CEILING if direction == "long" else ROUND_FLOOR
    ticks = (price_decimal / tick_decimal).quantize(Decimal("1"), rounding)
    return float(ticks * tick_decimal)


def _weights(count: int) -> list[float]:
    raw = [1.20**index for index in range(count)]
    assert all(right / left <= 1.35 for left, right in zip(raw, raw[1:]))
    total = sum(raw)
    normalized = [value / total * 100.0 for value in raw]
    normalized[-1] = 100.0 - sum(normalized[:-1])
    return normalized


def _order_count_for_notional(
    requested_count: int,
    rules: InstrumentRules,
    request: AnalysisRequest,
) -> tuple[int, str]:
    if request.deposit is None or request.leverage is None:
        return requested_count, "unknown"
    total_notional = request.deposit * request.leverage
    for count in range(requested_count, 2, -1):
        if all(total_notional * weight / 100.0 >= rules.min_notional for weight in _weights(count)):
            return count, "compatible"
    raise NoBotError("min_notional_incompatible")


def build_grid(
    direction: str,
    current_price: float,
    invalidation: float,
    atr15_pct: float,
    adverse_p80_pct: float,
    level_prices: list[float],
    rules: InstrumentRules,
    request: AnalysisRequest,
) -> GridPlan:
    """Build a 3–8 order grid that stays before invalidation."""
    _validate_direction(direction)
    if current_price <= 0 or invalidation <= 0:
        raise ValueError("prices must be positive")
    if atr15_pct <= 0 or adverse_p80_pct < 0:
        raise ValueError("volatility inputs must be non-negative and ATR positive")
    if (direction == "long" and invalidation >= current_price) or (
        direction == "short" and invalidation <= current_price
    ):
        raise NoBotError("invalidation_on_wrong_side")

    level_guard_pct = max(atr15_pct * 0.25, 0.05)
    raw_depth_pct = max(atr15_pct * 2.5, adverse_p80_pct)
    target_step_pct = max(atr15_pct * 0.75, 0.05)
    minimum_spacing_pct = max(0.25 * atr15_pct, 0.05)
    if direction == "long":
        guarded_price = invalidation * (1.0 + level_guard_pct / 100.0)
        maximum_depth_pct = (current_price - guarded_price) / current_price * 100.0
    else:
        guarded_price = invalidation * (1.0 - level_guard_pct / 100.0)
        maximum_depth_pct = (guarded_price - current_price) / current_price * 100.0
    depth_pct = min(raw_depth_pct, maximum_depth_pct)
    if depth_pct < 2.0 * atr15_pct:
        raise NoBotError("grid_does_not_fit_before_invalidation")

    requested_count = min(8, max(3, round(depth_pct / target_step_pct) + 1))
    count, compatibility = _order_count_for_notional(requested_count, rules, request)
    first_offset = max(0.25 * atr15_pct, 0.05)
    fallback_offsets = _spaced_offsets(first_offset, depth_pct, count)
    offsets = _snap_offsets_to_levels(
        fallback_offsets,
        _level_offsets(direction, current_price, level_prices, first_offset, depth_pct),
        minimum_spacing_pct,
    )
    weights = _weights(count)

    def orders_from(candidate_offsets: list[float]) -> list[GridOrder] | None:
        candidate_orders: list[GridOrder] = []
        for number, (offset, weight) in enumerate(
            zip(candidate_offsets, weights), start=1
        ):
            multiplier = (
                1.0 - offset / 100.0
                if direction == "long"
                else 1.0 + offset / 100.0
            )
            price = _round_to_tick(
                current_price * multiplier, rules.tick_size, direction
            )
            if (direction == "long" and price <= invalidation) or (
                direction == "short" and price >= invalidation
            ):
                return None
            actual_offset = abs(price - current_price) / current_price * 100.0
            candidate_orders.append(GridOrder(number, actual_offset, weight, price))
        if len({order.price for order in candidate_orders}) != len(candidate_orders):
            return None
        if not all(
            right.offset_pct - left.offset_pct + 1e-12 >= minimum_spacing_pct
            for left, right in zip(candidate_orders, candidate_orders[1:])
        ):
            return None
        return candidate_orders

    orders = orders_from(offsets)
    if orders is None and offsets != fallback_offsets:
        orders = orders_from(fallback_offsets)
    if orders is None:
        raise NoBotError("grid_does_not_fit_before_invalidation")

    average_entry = 1.0 / sum(
        (order.weight_pct / 100.0) / order.price for order in orders
    )
    return GridPlan(
        mode="fixed",
        orders=tuple(orders),
        depth_pct=orders[-1].offset_pct,
        average_entry=average_entry,
        compatibility=compatibility,
    )


def build_take_profits(
    direction: str,
    average_entry: float,
    atr15_pct: float,
    spread_pct: float,
    nearest_target_distance_pct: float,
    request: AnalysisRequest,
) -> tuple[TakeProfit, ...]:
    """Return 40/35/25 multi-take with a signal-driven final part."""
    _validate_direction(direction)
    if average_entry <= 0 or atr15_pct <= 0:
        raise ValueError("average entry and ATR must be positive")
    if spread_pct < 0 or nearest_target_distance_pct <= 0:
        raise ValueError("spread must be non-negative and target distance positive")
    for cost in (request.fee_pct_per_side, request.slippage_pct):
        if cost is not None and (cost < 0 or not math.isfinite(cost)):
            raise ValueError("execution costs must be finite and non-negative")
    tp1 = max(0.80 * atr15_pct, 3.0 * spread_pct)
    minimum_gap = max(0.25 * atr15_pct, 0.05)
    tp2 = max(
        1.50 * atr15_pct,
        nearest_target_distance_pct * 0.85,
        tp1 + minimum_gap,
    )
    tp3 = max(2.25 * atr15_pct, tp2 + minimum_gap)
    costs_known = (
        request.fee_pct_per_side is not None and request.slippage_pct is not None
    )
    if costs_known:
        round_trip_cost = 2.0 * request.fee_pct_per_side + request.slippage_pct
        if tp1 <= round_trip_cost + spread_pct:
            raise NoBotError("tp1_below_execution_cost")
        net_status, label = "known", "net_checked"
    else:
        net_status, label = "unknown", "gross"

    exit_direction = "LONG-exit" if direction == "long" else "SHORT-exit"
    final_signal = _signal(
        "Reverse Trend Switch / Vortex",
        "M15",
        exit_direction,
        {
            "ema_period": 20,
            "vortex_period": 14,
            "fallback_target_pct": tp3,
            "condition": (
                "completed bearish Trend Switch and VI- crosses above VI+"
                if direction == "long"
                else "completed bullish Trend Switch and VI+ crosses above VI-"
            ),
        },
    )
    return (
        TakeProfit(1, tp1, 40.0, "fixed", None, label, net_status),
        TakeProfit(2, tp2, 35.0, "fixed", None, label, net_status),
        TakeProfit(3, tp3, 25.0, "hybrid", final_signal, label, net_status),
    )


def nearest_favorable_target_distance_pct(
    direction: str,
    average_entry: float,
    level_prices: list[float],
    *,
    fallback_pct: float,
) -> float:
    """Measure the nearest profitable-side level from the filled average entry."""
    _validate_direction(direction)
    if average_entry <= 0 or not math.isfinite(average_entry):
        raise ValueError("average entry must be finite and positive")
    if fallback_pct <= 0 or not math.isfinite(fallback_pct):
        raise ValueError("fallback target distance must be finite and positive")
    if any(level <= 0 or not math.isfinite(level) for level in level_prices):
        raise ValueError("target levels must be finite and positive")

    favorable_levels = (
        [level for level in level_prices if level > average_entry]
        if direction == "long"
        else [level for level in level_prices if level < average_entry]
    )
    if not favorable_levels:
        return fallback_pct
    target_level = (
        min(favorable_levels)
        if direction == "long"
        else max(favorable_levels)
    )
    distance_pct = abs(target_level - average_entry) / average_entry * 100.0
    if distance_pct <= 0:
        raise ValueError("target level must be on the profitable side")
    return distance_pct


def _format_price(price: float) -> str:
    return f"{price:.12g}"


def build_stop_rules(
    direction: str,
    invalidation: float,
    atr15_pct: float,
    btc_invalidation: float | None = None,
    correlation_band: str = "unknown",
    request: AnalysisRequest | None = None,
    lifecycle_hours: float = INTRADAY_HYPOTHESIS_MAX_AGE_HOURS,
) -> tuple[StopRule, ...]:
    """Return hard, signal, structure, BTC, activity and time stops."""
    _validate_direction(direction)
    if invalidation <= 0 or atr15_pct <= 0:
        raise ValueError("invalidation and ATR must be positive")
    if btc_invalidation is not None and btc_invalidation <= 0:
        raise ValueError("BTC invalidation must be positive")
    if not math.isfinite(lifecycle_hours) or lifecycle_hours <= 0:
        raise ValueError("lifecycle must be finite and positive")
    stop_buffer_pct = min(max(atr15_pct * 0.35, 0.10), atr15_pct * 0.50)
    hard_price = invalidation * (
        1.0 - stop_buffer_pct / 100.0
        if direction == "long"
        else 1.0 + stop_buffer_pct / 100.0
    )
    opposite = "bearish" if direction == "long" else "bullish"
    adverse_btc = "down" if direction == "long" else "up"

    rules = [
        StopRule(
            "price",
            "hard_price",
            f"price reaches {_format_price(hard_price)} ({stop_buffer_pct:.2f}% beyond invalidation)",
            "close all exposure",
            "hard exchange stop; never remove",
        ),
        StopRule(
            "signal",
            "signal",
            f"opposite M15 Trend Switch/Vortex and completed candle close beyond {_format_price(invalidation)}",
            "close all exposure",
            "evaluate on completed M15 candle",
        ),
        StopRule(
            "structure",
            "structure",
            f"completed H1 candle confirms {opposite} structure beyond {_format_price(invalidation)}",
            "close exposure and prevent new cycles",
            "evaluate on completed H1 candle",
        ),
        StopRule(
            "btc",
            "btc_shock",
            f"completed H1 BTC candle moves {adverse_btc} by >= {BTC_SHOCK_ATR_MULTIPLE:g} * BTC H1 ATR",
            "pause new cycles regardless of ordinary correlation",
            "evaluate on completed H1 BTC candle",
        ),
        StopRule(
            "activity",
            "in_play_decay",
            "RVOL < 1.0 AND relative trades < 1.0 AND volatility contracted for 3 completed H1 windows",
            "stop and prevent new cycles",
            "evaluate after three completed H1 windows",
        ),
        StopRule(
            "time",
            "time",
            f"hypothesis age >= {lifecycle_hours:.2f} hours",
            "stop and recalculate the hypothesis",
            "evaluate against in_play_start when known",
        ),
        StopRule(
            "review",
            "manual_review",
            "3 consecutive hard stops",
            "pause new cycles until the hypothesis is recalculated",
            "manual review required",
        ),
        StopRule(
            "event",
            "macro_event",
            "known high-impact event from 30 minutes before through 30 minutes after, when absent from backtest",
            "pause new cycles",
            "resume only after the event window and fresh analysis",
        ),
    ]
    if btc_invalidation is not None and correlation_band in {"moderate", "high"}:
        comparison = "<=" if direction == "long" else ">="
        rules.insert(
            3,
            StopRule(
                "btc",
                "btc_invalidation",
                f"completed H1 BTC close {comparison} {_format_price(btc_invalidation)}",
                "close exposure and pause new cycles",
                "evaluate on completed H1 BTC candle",
            ),
        )
    if request is not None and request.max_loss_pct is not None:
        rules.append(
            StopRule(
                "risk",
                "risk_limit",
                f"estimated deposit loss reaches {request.max_loss_pct:.4g}%",
                "close all exposure and stop",
                "hard user risk limit",
            )
        )
    return tuple(rules)


def estimate_loss(notional_loss_pct: float, request: AnalysisRequest) -> RiskEstimate:
    if notional_loss_pct < 0 or not math.isfinite(notional_loss_pct):
        raise ValueError("notional loss must be finite and non-negative")
    loss_usdt = None
    if request.deposit is not None and request.leverage is not None:
        loss_usdt = request.deposit * request.leverage * notional_loss_pct / 100.0
    return RiskEstimate(
        notional_loss_pct,
        loss_usdt,
        "known" if loss_usdt is not None else "partial",
    )


def estimate_grid_loss(
    direction: str,
    grid: GridPlan,
    hard_stop_price: float,
    request: AnalysisRequest,
) -> RiskEstimate:
    """Derive full-fill loss at the hard stop, then apply known account inputs."""
    _validate_direction(direction)
    if (
        grid.average_entry <= 0
        or hard_stop_price <= 0
        or not math.isfinite(grid.average_entry)
        or not math.isfinite(hard_stop_price)
    ):
        raise ValueError("average entry and hard stop must be finite and positive")
    if direction == "long":
        loss_pct = (grid.average_entry - hard_stop_price) / grid.average_entry * 100.0
    else:
        loss_pct = (hard_stop_price - grid.average_entry) / grid.average_entry * 100.0
    if loss_pct < 0:
        raise ValueError("hard stop must be on the loss side of average entry")
    return estimate_loss(loss_pct, request)
