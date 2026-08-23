from math import sqrt
from statistics import mean, median
from typing import Sequence

from .models import Candle


def return_pct(candles: Sequence[Candle], periods: int) -> float:
    if periods < 1 or len(candles) < periods + 1:
        raise ValueError("insufficient return history")
    return (candles[-1].close / candles[-periods - 1].close - 1.0) * 100.0


def true_ranges_pct(candles: Sequence[Candle]) -> list[float]:
    if not candles:
        raise ValueError("candles are required")
    values = [(candles[0].high - candles[0].low) / candles[0].close * 100.0]
    for previous, current in zip(candles, candles[1:]):
        true_range = max(
            current.high - current.low,
            abs(current.high - previous.close),
            abs(current.low - previous.close),
        )
        values.append(true_range / previous.close * 100.0)
    return values


def atr_pct(candles: Sequence[Candle], period: int = 14) -> float:
    values = true_ranges_pct(candles)
    if period < 1 or len(values) < period:
        raise ValueError("insufficient ATR history")
    return mean(values[-period:])


def quantile(values: Sequence[float], probability: float) -> float:
    if not values or not 0.0 <= probability <= 1.0:
        raise ValueError("invalid quantile input")
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def relative_activity(values: Sequence[float], recent: int, baseline: int) -> float | None:
    if recent < 1 or baseline < 1 or len(values) < recent + baseline:
        return None
    recent_value = median(values[-recent:])
    baseline_value = median(values[-recent - baseline:-recent])
    return recent_value / baseline_value if baseline_value > 0 else None


def return_correlation(
    left_prices: Sequence[float], right_prices: Sequence[float], minimum_returns: int
) -> float | None:
    count = min(len(left_prices), len(right_prices))
    if count - 1 < minimum_returns:
        return None
    left = left_prices[-count:]
    right = right_prices[-count:]
    left_returns = [b / a - 1.0 for a, b in zip(left, left[1:])]
    right_returns = [b / a - 1.0 for a, b in zip(right, right[1:])]
    left_mean, right_mean = mean(left_returns), mean(right_returns)
    numerator = sum(
        (a - left_mean) * (b - right_mean)
        for a, b in zip(left_returns, right_returns)
    )
    left_variance = sum((value - left_mean) ** 2 for value in left_returns)
    right_variance = sum((value - right_mean) ** 2 for value in right_returns)
    denominator = sqrt(left_variance * right_variance)
    return None if denominator == 0 else max(-1.0, min(1.0, numerator / denominator))


def relative_strength_pct(
    asset: Sequence[Candle], btc: Sequence[Candle], periods: int
) -> float | None:
    if min(len(asset), len(btc)) < periods + 1:
        return None
    return return_pct(asset, periods) - return_pct(btc, periods)
