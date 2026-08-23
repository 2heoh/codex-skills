from collections.abc import Sequence

from .models import Candle


def pivot_prices(candles: Sequence[Candle], width: int = 2) -> list[float]:
    """Return confirmed swing-high and swing-low prices from completed candles."""
    if width < 1:
        raise ValueError("pivot width must be positive")
    if len(candles) < width * 2 + 1:
        return []

    pivots: list[float] = []
    for index in range(width, len(candles) - width):
        window = candles[index - width : index + width + 1]
        current = candles[index]
        neighbours = window[:width] + window[width + 1 :]
        if all(current.high > candle.high for candle in neighbours):
            pivots.append(current.high)
        if all(current.low < candle.low for candle in neighbours):
            pivots.append(current.low)
    return pivots


def cluster_levels(levels: Sequence[float], tolerance_pct: float) -> list[float]:
    """Combine nearby price levels into arithmetic-mean price zones."""
    if tolerance_pct < 0:
        raise ValueError("level tolerance must be non-negative")
    if not levels:
        return []

    clusters: list[list[float]] = []
    for level in sorted(levels):
        if level <= 0:
            raise ValueError("levels must be positive")
        if not clusters:
            clusters.append([level])
            continue
        current = clusters[-1]
        mean = sum(current) / len(current)
        distance_pct = abs(level - mean) / mean * 100.0
        if distance_pct <= tolerance_pct:
            current.append(level)
        else:
            clusters.append([level])
    return [sum(cluster) / len(cluster) for cluster in clusters]


def choose_invalidation(
    direction: str, current_price: float, levels: Sequence[float]
) -> float | None:
    """Choose the nearest confirmed structural level on the invalidation side."""
    if direction not in {"long", "short"}:
        raise ValueError("direction must be long or short")
    if current_price <= 0:
        raise ValueError("current price must be positive")
    if any(level <= 0 for level in levels):
        raise ValueError("levels must be positive")

    if direction == "long":
        supports = [level for level in levels if level < current_price]
        return max(supports, default=None)
    resistances = [level for level in levels if level > current_price]
    return min(resistances, default=None)
