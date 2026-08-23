from types import MappingProxyType
from typing import Mapping


LOW_CORRELATION = 0.30
HIGH_CORRELATION = 0.70
MIN_QUOTE_VOLUME_24H = 10_000_000.0
MAX_SPREAD_PCT = 0.35
MAX_SPREAD_ATR_MULTIPLE = 0.35
CROWDED_FUNDING_PCT = 0.10
MIN_ACTIVITY_EXPANSION = 1.5
OVERHEATED_EXTENSION_6H_PCT = 15.0
MIN_STRUCTURE_RATIO = 0.60
MIN_POST_IMPULSE_RETENTION = 0.50
MAX_CLEAN_RANGE_RATIO_GAP = 0.20

REPORT_THRESHOLDS: Mapping[str, float] = MappingProxyType(
    {
        "low_correlation": LOW_CORRELATION,
        "high_correlation": HIGH_CORRELATION,
        "min_quote_volume_24h": MIN_QUOTE_VOLUME_24H,
        "max_spread_pct": MAX_SPREAD_PCT,
        "max_spread_atr_multiple": MAX_SPREAD_ATR_MULTIPLE,
        "crowded_funding_pct": CROWDED_FUNDING_PCT,
        "min_activity_expansion": MIN_ACTIVITY_EXPANSION,
        "overheated_extension_6h_pct": OVERHEATED_EXTENSION_6H_PCT,
        "min_structure_ratio": MIN_STRUCTURE_RATIO,
        "min_post_impulse_retention": MIN_POST_IMPULSE_RETENTION,
        "max_clean_range_ratio_gap": MAX_CLEAN_RANGE_RATIO_GAP,
    }
)

DOMINANT_DIRECTION_BY_REGIME: Mapping[str, str] = MappingProxyType(
    {
        "trend_up": "long",
        "trend_down": "short",
        "post_impulse_balance": "long",
    }
)


def correlation_band(correlation: float | None) -> str:
    """Classify correlation magnitude while retaining inverse dependence."""
    if correlation is None:
        return "unavailable"
    if not -1.0 <= correlation <= 1.0:
        raise ValueError("correlation must be between -1 and 1")
    suffix = "_inverse" if correlation < 0 else ""
    magnitude = abs(correlation)
    if magnitude < LOW_CORRELATION:
        return "low" + suffix
    if magnitude < HIGH_CORRELATION:
        return "moderate" + suffix
    return "high" + suffix


def classify_btc(h1_24h_return_pct: float, h4_72h_return_pct: float) -> str:
    """Classify BTC only when its two completed-candle horizons agree."""
    if h1_24h_return_pct > 0 and h4_72h_return_pct > 0:
        return "risk_on"
    if h1_24h_return_pct < 0 and h4_72h_return_pct < 0:
        return "risk_off"
    return "mixed"


def is_countertrend(direction: str, symbol_regime: str) -> bool:
    """Return whether a requested side opposes the regime's dominant impulse."""
    if direction not in {"long", "short"}:
        raise ValueError("direction must be long or short")
    dominant_direction = DOMINANT_DIRECTION_BY_REGIME.get(symbol_regime)
    return dominant_direction is not None and direction != dominant_direction


def countertrend_entry_gate(
    direction: str,
    symbol_regime: str,
    *,
    zone_confirmed: bool,
    reaction_confirmed: bool,
    volume_confirmed: bool,
) -> tuple[str, tuple[str, ...]]:
    """Require a confirmed zone, price reaction and volume for countertrend entry."""
    if not is_countertrend(direction, symbol_regime):
        return "RUN", ()
    if not zone_confirmed:
        return "NO BOT", ("countertrend_zone_missing",)

    reasons: list[str] = []
    if not reaction_confirmed:
        reasons.append("countertrend_reaction_pending")
    if not volume_confirmed:
        reasons.append("countertrend_volume_pending")
    if reasons:
        return "WAIT", tuple(reasons)
    return "RUN", ()


def _direction(value: str | float) -> str:
    if isinstance(value, str):
        normalized = value.lower()
        if normalized in {"up", "down", "flat"}:
            return normalized
        raise ValueError("direction must be up, down or flat")
    if value > 0:
        return "up"
    if value < 0:
        return "down"
    return "flat"


def classify_symbol(
    h1_direction: str | float,
    h4_direction: str | float,
    higher_low_ratio: float,
    lower_high_ratio: float,
    post_impulse_retention: float,
    extension_6h_pct: float,
    activity_expansion: float | None,
) -> str:
    """Return one conservative intraday market regime from completed metrics.

    Direction inputs may be explicit ``up``/``down``/``flat`` labels or the
    completed-candle returns from which those labels are derived. Ratios are
    fractions in the inclusive range from zero to one.
    """
    if not 0.0 <= higher_low_ratio <= 1.0 or not 0.0 <= lower_high_ratio <= 1.0:
        raise ValueError("structure ratios must be between 0 and 1")
    if not 0.0 <= post_impulse_retention <= 1.0:
        raise ValueError("post-impulse retention must be between 0 and 1")
    if activity_expansion is not None and activity_expansion < 0:
        raise ValueError("activity expansion must be non-negative")

    h1 = _direction(h1_direction)
    h4 = _direction(h4_direction)
    activity_is_expanding = (
        activity_expansion is not None and activity_expansion >= MIN_ACTIVITY_EXPANSION
    )

    if abs(extension_6h_pct) >= OVERHEATED_EXTENSION_6H_PCT and activity_is_expanding:
        return "overheated"
    if h1 != h4 and h1 != "flat" and h4 != "flat":
        return "broken_structure"
    if (
        h1 == h4 == "up"
        and higher_low_ratio >= MIN_STRUCTURE_RATIO
        and lower_high_ratio < MIN_STRUCTURE_RATIO
    ):
        return "trend_up"
    if (
        h1 == h4 == "down"
        and lower_high_ratio >= MIN_STRUCTURE_RATIO
        and higher_low_ratio < MIN_STRUCTURE_RATIO
    ):
        return "trend_down"
    if (
        h4 == "up"
        and h1 in {"up", "flat"}
        and post_impulse_retention >= MIN_POST_IMPULSE_RETENTION
        and abs(extension_6h_pct) < OVERHEATED_EXTENSION_6H_PCT
    ):
        return "post_impulse_balance"
    if (
        h1 == h4 == "flat"
        and abs(higher_low_ratio - lower_high_ratio) <= MAX_CLEAN_RANGE_RATIO_GAP
    ):
        return "clean_range"
    if h1 == "flat" or h4 == "flat":
        return "noisy_range"
    return "broken_structure"


def liquidity_gate(
    quote_volume_24h: float,
    spread_pct: float | None,
    funding_pct: float | None,
    atr15_pct: float,
    direction: str,
) -> tuple[bool, tuple[str, ...]]:
    """Reject illiquid execution conditions and funding crowded against a side."""
    if direction not in {"long", "short"}:
        raise ValueError("direction must be long or short")
    if (
        quote_volume_24h < 0
        or (spread_pct is not None and spread_pct < 0)
        or atr15_pct < 0
    ):
        raise ValueError("liquidity metrics must be non-negative")

    reasons: list[str] = []
    if quote_volume_24h < MIN_QUOTE_VOLUME_24H:
        reasons.append("low_quote_volume")
    if spread_pct is not None and (
        spread_pct > MAX_SPREAD_PCT
        or spread_pct > MAX_SPREAD_ATR_MULTIPLE * atr15_pct
    ):
        reasons.append("wide_spread")
    if (
        direction == "long"
        and funding_pct is not None
        and funding_pct > CROWDED_FUNDING_PCT
    ):
        reasons.append("crowded_long_funding")
    if (
        direction == "short"
        and funding_pct is not None
        and funding_pct < -CROWDED_FUNDING_PCT
    ):
        reasons.append("crowded_short_funding")
    return not reasons, tuple(reasons)


def decide_direction_and_verdict(
    requested: str,
    symbol_regime: str,
    btc_regime: str,
    tactical_correlation: float | None,
    relative_strength_24h_pct: float,
    overheated: bool,
) -> tuple[str, str | None, tuple[str, ...]]:
    """Choose a side only from the symbol regime, then apply BTC stop-gates."""
    if requested not in {"auto", "long", "short"}:
        raise ValueError("requested direction must be auto, long or short")
    if overheated or symbol_regime == "overheated":
        return "WAIT", requested if requested != "auto" else None, ("overheated",)

    if requested == "auto":
        direction = {
            "trend_up": "long",
            "post_impulse_balance": "long",
            "trend_down": "short",
        }.get(symbol_regime)
    else:
        direction = requested

    if direction is None or symbol_regime in {"noisy_range", "broken_structure"}:
        return "NO BOT", direction, ("no_intraday_edge",)

    correlated = tactical_correlation is not None and tactical_correlation >= LOW_CORRELATION
    if (
        direction == "long"
        and btc_regime == "risk_off"
        and correlated
        and relative_strength_24h_pct <= 0
    ):
        return "WAIT", direction, ("btc_conflict",)
    if (
        direction == "short"
        and btc_regime == "risk_on"
        and correlated
        and relative_strength_24h_pct >= 0
    ):
        return "WAIT", direction, ("btc_conflict",)
    return "RUN", direction, ()
