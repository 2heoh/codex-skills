from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


@dataclass(frozen=True)
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    quote_volume: float
    trade_count: int | None = None
    taker_buy_quote_volume: float | None = None


@dataclass(frozen=True)
class ContractSnapshot:
    symbol: str
    exchange: str
    contract: str
    bid: float
    ask: float
    quote_volume_24h: float
    funding: float
    observed_at: int


@dataclass(frozen=True)
class ContractInfo:
    symbol: str
    exchange: str
    contract: str


@dataclass(frozen=True)
class DiscoveryCandidate:
    symbol: str
    phase: str


@dataclass(frozen=True)
class Catalyst:
    status: str = "не проверено"
    event: str = ""
    url: str = ""
    published_at: str = ""
    event_at: str = ""
    freshness: str = "не проверено"
    timing_match: str = "не проверено"


@dataclass(frozen=True)
class CandidateSeries:
    snapshot: ContractSnapshot
    candles_15m: tuple[Candle, ...]
    candles_1h: tuple[Candle, ...]
    candles_4h: tuple[Candle, ...]
    sources: tuple[str, ...]
    candles_1d: tuple[Candle, ...] = ()
    btc_candles_1d: tuple[Candle, ...] = ()
    btc_candles_1h: tuple[Candle, ...] = ()
    btc_candles_4h: tuple[Candle, ...] = ()

    @classmethod
    def from_fixture(cls, path: Path) -> CandidateSeries:
        raw = json.loads(path.read_text(encoding="utf-8"))
        series = cls(
            snapshot=_snapshot(raw["snapshot"]),
            candles_15m=_candles(raw["candles_15m"]),
            candles_1h=_candles(raw["candles_1h"]),
            candles_4h=_candles(raw["candles_4h"]),
            sources=tuple(str(source) for source in raw["sources"]),
            candles_1d=_candles(raw.get("candles_1d", ())),
            btc_candles_1d=_candles(raw.get("btc_candles_1d", ())),
            btc_candles_1h=_candles(raw.get("btc_candles_1h", ())),
            btc_candles_4h=_candles(raw.get("btc_candles_4h", ())),
        )
        validate_series(series)
        return series


@dataclass(frozen=True)
class Metrics:
    return_6h_15m_pct: float
    return_3h_pct: float
    return_24h_pct: float
    return_72h_pct: float
    return_72h_4h_pct: float
    return_4h_window_hours: int
    relative_volume_15m: float
    relative_volume: float
    relative_volume_4h: float
    higher_low_ratio_15m: float
    higher_low_ratio: float
    higher_low_ratio_4h: float
    timeframe_alignment: int
    volume_confirmations: int
    impulse_retention: float
    impulse_gain_pct: float
    upper_wick_ratio: float
    true_range_pct: float
    green_volume_share: float
    parabolic_extension: float
    spread_pct: float
    history_hours: float
    one_candle_dominance: float
    recent_volume_ratio: float
    quote_volume_24h: float
    funding: float
    return_1h_pct: float
    peak_drawdown_6h_pct: float
    return_7d_1d_pct: float | None
    higher_low_ratio_1d: float | None
    daily_trend_confirmed: bool | None
    daily_history_days: int
    btc_correlation_30d: float | None
    btc_relative_strength_7d_pct: float | None
    btc_return_24h_pct: float | None
    btc_return_72h_pct: float | None
    btc_regime: str
    relative_trades_15m: float | None
    relative_trades_1h: float | None
    relative_trades_4h: float | None
    relative_volatility_1h: float
    taker_buy_share_1h: float | None
    post_impulse_balance: bool


@dataclass(frozen=True)
class ScoreBreakdown:
    trend: int
    volume: int
    structure: int
    early_stage: int
    liquidity: int
    confirmation: int


@dataclass(frozen=True)
class CandidateResult:
    symbol: str
    exchange: str
    contract: str
    score: int
    in_play_score: int
    long_score: int
    confidence_score: int
    stage: str
    excluded: bool
    exclusion_reasons: tuple[str, ...]
    metrics: Metrics
    breakdown: ScoreBreakdown
    invalidation_level: float
    invalidation_method: str
    invalidation_distance_pct: float
    invalidation_atr_multiple: float
    evidence: tuple[str, ...]
    risks: tuple[str, ...]
    chart_links: tuple[str, ...]
    sources: tuple[str, ...]
    catalyst: Catalyst = field(default_factory=Catalyst)


@dataclass(frozen=True)
class ScanReport:
    observed_at: int
    candidates: tuple[CandidateResult, ...]
    overheated: tuple[CandidateResult, ...]
    borderline: tuple[CandidateResult, ...]
    source_errors: tuple[str, ...]
    checked_contracts: int
    evaluated_contracts: int
    thresholds: Any
    limitations: tuple[str, ...]
    sources_checked: tuple[str, ...]
    total_source_failure: bool


def _snapshot(item: dict[str, Any]) -> ContractSnapshot:
    return ContractSnapshot(
        symbol=str(item["symbol"]),
        exchange=str(item["exchange"]),
        contract=str(item["contract"]),
        bid=float(item["bid"]),
        ask=float(item["ask"]),
        quote_volume_24h=float(item["quote_volume_24h"]),
        funding=float(item["funding"]),
        observed_at=int(item["observed_at"]),
    )


def _candles(items: Iterable[dict[str, Any]]) -> tuple[Candle, ...]:
    return tuple(
        Candle(
            open_time=int(item["open_time"]),
            open=float(item["open"]),
            high=float(item["high"]),
            low=float(item["low"]),
            close=float(item["close"]),
            quote_volume=float(item["quote_volume"]),
            trade_count=(int(item["trade_count"]) if item.get("trade_count") is not None else None),
            taker_buy_quote_volume=(
                float(item["taker_buy_quote_volume"])
                if item.get("taker_buy_quote_volume") is not None else None
            ),
        )
        for item in items
    )


def validate_series(
    series: CandidateSeries,
    *,
    now_ms: int | None = None,
    require_history: bool = False,
) -> None:
    if not series.snapshot.symbol or not series.snapshot.contract:
        raise ValueError("symbol and contract are required")
    snapshot = series.snapshot
    if (
        not math.isfinite(snapshot.bid)
        or not math.isfinite(snapshot.ask)
        or snapshot.bid <= 0
        or snapshot.ask < snapshot.bid
    ):
        raise ValueError("snapshot bid/ask must be finite positive and ordered")
    if not math.isfinite(snapshot.quote_volume_24h) or snapshot.quote_volume_24h < 0:
        raise ValueError("snapshot quote volume must be finite and non-negative")
    if not math.isfinite(snapshot.funding):
        raise ValueError("snapshot funding must be finite")
    timeframes = (
        ("15m", series.candles_15m, 900_000, 97),
        ("1h", series.candles_1h, 3_600_000, 25),
        ("4h", series.candles_4h, 14_400_000, 7),
    )
    coverage_ends: list[int] = []
    for timeframe, candles, step_ms, minimum_count in timeframes:
        if not candles:
            raise ValueError(f"{timeframe} candles are required")
        previous_time: int | None = None
        for candle in candles:
            if previous_time is not None and candle.open_time <= previous_time:
                raise ValueError(f"{timeframe} candle times must be strictly increasing")
            previous_time = candle.open_time
            prices = (candle.open, candle.high, candle.low, candle.close)
            if any(not math.isfinite(price) or price <= 0 for price in prices):
                raise ValueError(f"{timeframe} prices must be finite positive values")
            if candle.quote_volume < 0 or not math.isfinite(candle.quote_volume):
                raise ValueError(f"{timeframe} volume must be finite and non-negative")
            _validate_candle_activity(candle, timeframe)
            if candle.high < max(candle.open, candle.close) or candle.low > min(candle.open, candle.close):
                raise ValueError(f"{timeframe} candle has invalid OHLC range")
            if candle.low > candle.high:
                raise ValueError(f"{timeframe} candle has invalid OHLC range")
        if require_history and len(candles) < minimum_count:
            raise ValueError(f"{timeframe} history requires at least {minimum_count} candles")
        if require_history and any(
            right.open_time - left.open_time != step_ms
            for left, right in zip(candles, candles[1:])
        ):
            raise ValueError(f"{timeframe} candle cadence is invalid")
        if require_history and now_ms is not None:
            latest_open = candles[-1].open_time
            if latest_open > now_ms + step_ms:
                raise ValueError(f"{timeframe} candles are from the future")
            freshness_grace_ms = step_ms
            if now_ms - latest_open > step_ms + freshness_grace_ms:
                raise ValueError(f"{timeframe} candles are stale")
            coverage_ends.append(latest_open + step_ms)
    if require_history and len(coverage_ends) == 3:
        if max(coverage_ends) - min(coverage_ends) > 15_300_000:
            raise ValueError("timeframe endpoints do not agree")
    optional_timeframes = (
        ("1d", series.candles_1d, 86_400_000),
        ("BTC 1d", series.btc_candles_1d, 86_400_000),
        ("BTC 1h", series.btc_candles_1h, 3_600_000),
        ("BTC 4h", series.btc_candles_4h, 14_400_000),
    )
    for label, candles, step_ms in optional_timeframes:
        previous_time: int | None = None
        for candle in candles:
            if previous_time is not None:
                if candle.open_time <= previous_time:
                    raise ValueError(f"{label} candle times must be strictly increasing")
                if require_history and candle.open_time - previous_time != step_ms:
                    raise ValueError(f"{label} candle cadence is invalid")
            previous_time = candle.open_time
            prices = (candle.open, candle.high, candle.low, candle.close)
            if any(not math.isfinite(price) or price <= 0 for price in prices):
                raise ValueError(f"{label} prices must be finite positive values")
            if candle.quote_volume < 0 or not math.isfinite(candle.quote_volume):
                raise ValueError(f"{label} volume must be finite and non-negative")
            _validate_candle_activity(candle, label)
            if candle.high < max(candle.open, candle.close) or candle.low > min(candle.open, candle.close):
                raise ValueError(f"{label} candle has invalid OHLC range")


def _validate_candle_activity(candle: Candle, label: str) -> None:
    if candle.trade_count is not None and candle.trade_count < 0:
        raise ValueError(f"{label} trade count must be non-negative")
    taker_buy = candle.taker_buy_quote_volume
    if taker_buy is not None and (
        not math.isfinite(taker_buy)
        or taker_buy < 0
        or taker_buy > candle.quote_volume
    ):
        raise ValueError(f"{label} taker-buy volume must be within quote volume")
