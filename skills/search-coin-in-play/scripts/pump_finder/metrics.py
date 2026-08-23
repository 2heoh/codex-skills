from __future__ import annotations

from collections.abc import Sequence
from math import sqrt
from statistics import mean, median

from .models import Candle


def return_pct(candles: Sequence[Candle], periods: int) -> float:
    if periods < 1 or len(candles) < periods + 1:
        raise ValueError("not enough candles for return period")
    start = candles[-(periods + 1)].close
    if start <= 0:
        raise ValueError("return start must be positive")
    return (candles[-1].close / start - 1.0) * 100.0


def relative_volume(
    hourly_quote_volumes: Sequence[float],
    recent: int = 6,
    baseline_window: int = 66,
) -> float:
    if recent < 1 or len(hourly_quote_volumes) <= recent:
        raise ValueError("not enough volume history")
    baseline_values = hourly_quote_volumes[-(recent + baseline_window) : -recent]
    baseline = median(baseline_values)
    if baseline <= 0:
        return 0.0
    return median(hourly_quote_volumes[-recent:]) / baseline


def relative_trade_count(
    candles: Sequence[Candle],
    recent: int = 6,
    baseline_window: int = 66,
) -> float | None:
    counts = [item.trade_count for item in candles]
    if any(value is None for value in counts):
        return None
    return relative_volume(
        [float(value) for value in counts if value is not None],
        recent=recent,
        baseline_window=baseline_window,
    )


def relative_volatility(
    candles: Sequence[Candle],
    recent: int = 6,
    baseline_window: int = 66,
) -> float:
    ranges = [
        (item.high - item.low) / item.close * 100.0
        for item in candles
        if item.close > 0
    ]
    return relative_volume(ranges, recent=recent, baseline_window=baseline_window)


def taker_buy_share(candles: Sequence[Candle], recent: int = 6) -> float | None:
    if recent < 1 or len(candles) < recent:
        raise ValueError("not enough candles for taker-buy share")
    window = candles[-recent:]
    if any(item.taker_buy_quote_volume is None for item in window):
        return None
    total = sum(item.quote_volume for item in window)
    taker_buy = sum(
        item.taker_buy_quote_volume or 0.0
        for item in window
    )
    return taker_buy / total if total > 0 else None


def holds_post_impulse_balance(
    candles: Sequence[Candle],
    lookback: int = 24,
    minimum_bars: int = 2,
) -> bool:
    if minimum_bars < 1 or len(candles) < minimum_bars + 2:
        return False
    window = candles[-min(len(candles), lookback + 1) :]
    candidate_indexes = range(1, len(window) - minimum_bars)
    if not candidate_indexes:
        return False
    impulse_index = max(
        candidate_indexes,
        key=lambda index: window[index].close / window[index - 1].close - 1.0,
    )
    previous = window[impulse_index - 1]
    impulse = window[impulse_index]
    if impulse.close <= previous.close:
        return False
    impulse_return_pct = (impulse.close / previous.close - 1.0) * 100.0
    baseline = window[:impulse_index]
    typical_range_pct = median(
        (item.high - item.low) / item.close * 100.0
        for item in baseline
    )
    if impulse_return_pct < max(1.0, typical_range_pct * 1.5):
        return False
    post_impulse = window[impulse_index + 1 :]
    impulse_top = max(impulse.high, impulse.close)
    impulse_bottom = min(previous.close, impulse.low)
    midpoint = (impulse_top + impulse_bottom) / 2.0
    holds_upper_half = min(item.close for item in post_impulse) >= midpoint
    impulse_range_pct = (impulse_top - impulse_bottom) / impulse.close * 100.0
    post_range_pct = median(
        (item.high - item.low) / item.close * 100.0
        for item in post_impulse
    )
    return holds_upper_half and post_range_pct <= impulse_range_pct


def higher_low_ratio(lows: Sequence[float], pivot_width: int = 2) -> float:
    if pivot_width < 1:
        raise ValueError("pivot_width must be positive")
    pivots = [
        lows[index]
        for index in range(pivot_width, len(lows) - pivot_width)
        if lows[index] == min(lows[index - pivot_width : index + pivot_width + 1])
    ]
    if len(pivots) < 2:
        return 0.0
    comparisons = [right > left for left, right in zip(pivots, pivots[1:])]
    return sum(comparisons) / len(comparisons)


def impulse_retention(closes: Sequence[float]) -> float:
    if len(closes) < 2:
        raise ValueError("at least two closes are required")
    start = closes[0]
    peak = max(closes)
    impulse = peak - start
    if impulse <= 0:
        return 0.0
    return max(0.0, min(1.0, (closes[-1] - start) / impulse))


def upper_wick_ratio(candles: Sequence[Candle]) -> float:
    if not candles:
        raise ValueError("candles are required")
    wick = sum(max(0.0, item.high - max(item.open, item.close)) for item in candles)
    total_range = sum(max(item.high - item.low, 1e-12) for item in candles)
    return wick / total_range


def median_true_range_pct(candles: Sequence[Candle]) -> float:
    if not candles:
        raise ValueError("candles are required")
    values = [(item.high - item.low) / item.close * 100.0 for item in candles if item.close > 0]
    return median(values) if values else 0.0


def green_volume_share(candles: Sequence[Candle]) -> float:
    if not candles:
        raise ValueError("candles are required")
    total = sum(item.quote_volume for item in candles)
    green = sum(item.quote_volume for item in candles if item.close >= item.open)
    return green / total if total > 0 else 0.0


def parabolic_extension(candles: Sequence[Candle], lookback: int = 20) -> float:
    if len(candles) < 3:
        raise ValueError("at least three candles are required")
    window = candles[-min(lookback, len(candles)) :]
    typical_range = median_true_range_pct(window)
    center = median(item.close for item in window)
    distance_pct = (window[-1].close / center - 1.0) * 100.0
    return distance_pct / typical_range if typical_range > 0 else 0.0


def return_correlation(
    left_prices: Sequence[float],
    right_prices: Sequence[float],
    minimum_returns: int = 3,
) -> float | None:
    paired_count = min(len(left_prices), len(right_prices))
    if paired_count - 1 < minimum_returns:
        return None
    left = left_prices[-paired_count:]
    right = right_prices[-paired_count:]
    left_returns = [current / previous - 1.0 for previous, current in zip(left, left[1:])]
    right_returns = [current / previous - 1.0 for previous, current in zip(right, right[1:])]
    left_mean = mean(left_returns)
    right_mean = mean(right_returns)
    numerator = sum(
        (left_value - left_mean) * (right_value - right_mean)
        for left_value, right_value in zip(left_returns, right_returns)
    )
    left_variance = sum((value - left_mean) ** 2 for value in left_returns)
    right_variance = sum((value - right_mean) ** 2 for value in right_returns)
    denominator = sqrt(left_variance * right_variance)
    if denominator == 0:
        return None
    return max(-1.0, min(1.0, numerator / denominator))
