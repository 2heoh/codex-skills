from __future__ import annotations

from dataclasses import dataclass, replace
from statistics import median

from .metrics import (
    green_volume_share,
    higher_low_ratio,
    holds_post_impulse_balance,
    impulse_retention,
    median_true_range_pct,
    parabolic_extension,
    relative_trade_count,
    relative_volume,
    relative_volatility,
    return_correlation,
    return_pct,
    taker_buy_share,
    upper_wick_ratio,
)
from .models import CandidateResult, CandidateSeries, Metrics, ScoreBreakdown, validate_series


@dataclass(frozen=True)
class Thresholds:
    min_quote_volume: float = 10_000_000.0
    max_spread_pct: float = 0.35
    max_funding: float = 0.001
    stale_after_ms: int = 600_000


def calculate_metrics(series: CandidateSeries) -> Metrics:
    series = _completed_candidate_series(series)
    fifteen = series.candles_15m
    hourly = series.candles_1h
    four_hour = series.candles_4h
    periods_24 = min(24, len(hourly) - 1)
    periods_72 = min(72, len(hourly) - 1)
    periods_4h = min(18, len(four_hour) - 1)
    closes_24 = [item.close for item in hourly[-(periods_24 + 1) :]]
    lows = [item.low for item in hourly]
    volumes = [item.quote_volume for item in hourly]
    recent_volume_ratio = _recent_volume_ratio(volumes)
    bid, ask = series.snapshot.bid, series.snapshot.ask
    midpoint = (bid + ask) / 2.0
    spread_pct = (ask - bid) / midpoint * 100.0 if midpoint > 0 else float("inf")
    daily_series = _fresh_optional_series(series.candles_1d, series.snapshot.observed_at, 86_400_000)
    btc_daily_series = _fresh_optional_series(series.btc_candles_1d, series.snapshot.observed_at, 86_400_000)
    btc_hourly_series = _fresh_optional_series(series.btc_candles_1h, series.snapshot.observed_at, 3_600_000)
    btc_four_hour_series = _fresh_optional_series(series.btc_candles_4h, series.snapshot.observed_at, 14_400_000)
    completed_daily = tuple(
        item for item in daily_series
        if item.open_time + 86_400_000 <= series.snapshot.observed_at
    )
    completed_btc_daily = tuple(
        item for item in btc_daily_series
        if item.open_time + 86_400_000 <= series.snapshot.observed_at
    )
    daily_periods = min(7, len(completed_daily) - 1)
    daily_return = return_pct(completed_daily, daily_periods) if daily_periods >= 1 else None
    daily_higher_lows = (
        higher_low_ratio([item.low for item in completed_daily[-31:]], pivot_width=1)
        if len(completed_daily) >= 5 else None
    )
    daily_confirmed = (
        daily_return > 0
        and completed_daily[-1].close >= median(item.close for item in completed_daily[-8:])
        if daily_periods >= 7 else None
    )
    common_daily_times = sorted(
        set(item.open_time for item in completed_daily)
        & set(item.open_time for item in completed_btc_daily)
    )[-31:]
    asset_by_time = {item.open_time: item.close for item in completed_daily}
    btc_by_time = {item.open_time: item.close for item in completed_btc_daily}
    btc_correlation = return_correlation(
        [asset_by_time[item] for item in common_daily_times],
        [btc_by_time[item] for item in common_daily_times],
        minimum_returns=14,
    )
    relative_strength = None
    if len(common_daily_times) >= 8:
        asset_prices = [asset_by_time[item] for item in common_daily_times[-8:]]
        btc_prices = [btc_by_time[item] for item in common_daily_times[-8:]]
        relative_strength = (
            (asset_prices[-1] / asset_prices[0] - 1.0)
            - (btc_prices[-1] / btc_prices[0] - 1.0)
        ) * 100.0
    completed_btc_hourly = tuple(
        item for item in btc_hourly_series
        if item.open_time + 3_600_000 <= series.snapshot.observed_at
    )
    completed_btc_four_hour = tuple(
        item for item in btc_four_hour_series
        if item.open_time + 14_400_000 <= series.snapshot.observed_at
    )
    btc_return_24h = return_pct(completed_btc_hourly, 24) if len(completed_btc_hourly) >= 25 else None
    btc_return_72h = return_pct(completed_btc_four_hour, 18) if len(completed_btc_four_hour) >= 19 else None
    btc_regime = _btc_regime(completed_btc_hourly, completed_btc_four_hour, btc_return_24h, btc_return_72h)
    six_hour_high = max(item.high for item in fifteen[-25:])
    return Metrics(
        return_6h_15m_pct=return_pct(fifteen, 24),
        return_3h_pct=return_pct(hourly, 3),
        return_24h_pct=return_pct(hourly, periods_24),
        return_72h_pct=return_pct(hourly, periods_72),
        return_72h_4h_pct=return_pct(four_hour, periods_4h),
        return_4h_window_hours=periods_4h * 4,
        relative_volume_15m=relative_volume([item.quote_volume for item in fifteen], recent=8, baseline_window=96),
        relative_volume=relative_volume(volumes, recent=6, baseline_window=66),
        relative_volume_4h=relative_volume(
            [item.quote_volume for item in four_hour],
            recent=min(2, len(four_hour) - 1),
            baseline_window=min(16, len(four_hour) - 2),
        ),
        higher_low_ratio_15m=higher_low_ratio([item.low for item in fifteen[-96:]], pivot_width=2),
        higher_low_ratio=higher_low_ratio(lows, pivot_width=2),
        higher_low_ratio_4h=higher_low_ratio([item.low for item in four_hour[-24:]], pivot_width=1),
        timeframe_alignment=_timeframe_alignment(fifteen, hourly, four_hour),
        volume_confirmations=sum((
            _volume_confirmed(fifteen, recent=96, short_relative_threshold=1.1),
            _volume_confirmed(hourly, recent=24, short_relative_threshold=1.3),
            _volume_confirmed(four_hour, recent=6, short_relative_threshold=1.1),
        )),
        impulse_retention=impulse_retention(closes_24),
        impulse_gain_pct=(max(closes_24) / closes_24[0] - 1.0) * 100.0,
        upper_wick_ratio=upper_wick_ratio(hourly[-24:]),
        true_range_pct=median_true_range_pct(hourly[-24:]),
        green_volume_share=green_volume_share(hourly[-24:]),
        parabolic_extension=parabolic_extension(hourly, lookback=20),
        spread_pct=spread_pct,
        history_hours=(hourly[-1].open_time - hourly[0].open_time) / 3_600_000,
        one_candle_dominance=_one_candle_dominance(hourly[-24:]),
        recent_volume_ratio=recent_volume_ratio,
        quote_volume_24h=series.snapshot.quote_volume_24h,
        funding=series.snapshot.funding,
        return_1h_pct=return_pct(fifteen, 4),
        peak_drawdown_6h_pct=(fifteen[-1].close / six_hour_high - 1.0) * 100.0,
        return_7d_1d_pct=daily_return,
        higher_low_ratio_1d=daily_higher_lows,
        daily_trend_confirmed=daily_confirmed,
        daily_history_days=max(0, len(completed_daily) - 1),
        btc_correlation_30d=btc_correlation,
        btc_relative_strength_7d_pct=relative_strength,
        btc_return_24h_pct=btc_return_24h,
        btc_return_72h_pct=btc_return_72h,
        btc_regime=btc_regime,
        relative_trades_15m=relative_trade_count(fifteen, recent=8, baseline_window=96),
        relative_trades_1h=relative_trade_count(hourly, recent=6, baseline_window=66),
        relative_trades_4h=relative_trade_count(
            four_hour,
            recent=min(2, len(four_hour) - 1),
            baseline_window=min(16, len(four_hour) - 2),
        ),
        relative_volatility_1h=relative_volatility(hourly, recent=6, baseline_window=66),
        taker_buy_share_1h=taker_buy_share(hourly, recent=6),
        post_impulse_balance=holds_post_impulse_balance(hourly, lookback=24, minimum_bars=2),
    )


def _fresh_optional_series(candles, observed_at: int, step_ms: int):
    if not candles:
        return ()
    latest_open = candles[-1].open_time
    if latest_open > observed_at + step_ms or observed_at - latest_open > 2 * step_ms:
        return ()
    return candles


def _completed_candidate_series(series: CandidateSeries) -> CandidateSeries:
    observed_at = series.snapshot.observed_at
    return replace(
        series,
        candles_15m=_completed_candles(series.candles_15m, observed_at, 900_000),
        candles_1h=_completed_candles(series.candles_1h, observed_at, 3_600_000),
        candles_4h=_completed_candles(series.candles_4h, observed_at, 14_400_000),
    )


def _completed_candles(candles, observed_at: int, step_ms: int):
    return tuple(item for item in candles if item.open_time + step_ms <= observed_at)


def evaluate_candidate(
    series: CandidateSeries,
    now_ms: int,
    thresholds: Thresholds = Thresholds(),
) -> CandidateResult:
    validate_series(series, now_ms=now_ms, require_history=True)
    analysis_series = _completed_candidate_series(series)
    metrics = calculate_metrics(analysis_series)
    in_play_score = _in_play_score(analysis_series, metrics)
    reasons = _exclusion_reasons(analysis_series, metrics, in_play_score, now_ms, thresholds)
    breakdown = _score_breakdown(analysis_series, metrics)
    raw_score = sum((
        breakdown.trend,
        breakdown.volume,
        breakdown.structure,
        breakdown.early_stage,
        breakdown.liquidity,
        breakdown.confirmation,
    ))
    if metrics.history_hours < 72:
        raw_score -= 5
    if metrics.daily_trend_confirmed is False:
        raw_score -= 5
    if (
        metrics.btc_regime == "risk_off"
        and metrics.btc_correlation_30d is not None
        and metrics.btc_correlation_30d >= 0.3
        and (metrics.btc_relative_strength_7d_pct or 0.0) <= 0.0
    ):
        raw_score -= 8
    invalidation_level, invalidation_method = _invalidation(analysis_series)
    latest_close = analysis_series.candles_1h[-1].close
    invalidation_breached = latest_close <= invalidation_level
    if invalidation_breached and "invalidation_breached" not in reasons:
        reasons.append("invalidation_breached")
    stage = "сломанный импульс" if invalidation_breached else _stage(analysis_series, metrics)
    invalidation_distance_pct = (latest_close - invalidation_level) / latest_close * 100.0
    invalidation_atr_multiple = (
        abs(invalidation_distance_pct) / metrics.true_range_pct
        if metrics.true_range_pct > 0 else 0.0
    )
    long_score = max(0, min(100, round(raw_score)))
    if reasons:
        long_score = min(long_score, 59)
    if stage == "перегрев":
        long_score = min(long_score, 49)
    if not invalidation_breached and invalidation_atr_multiple > 4.0:
        long_score = max(0, long_score - 8)
    confidence_score = _confidence_score(analysis_series, metrics)
    evidence = _evidence(metrics)
    risk_invalidation_multiple = 0.0 if invalidation_breached else invalidation_atr_multiple
    risks = tuple(_risk_messages(reasons, metrics, risk_invalidation_multiple))
    return CandidateResult(
        symbol=series.snapshot.symbol,
        exchange=series.snapshot.exchange,
        contract=series.snapshot.contract,
        score=long_score,
        in_play_score=in_play_score,
        long_score=long_score,
        confidence_score=confidence_score,
        stage=stage,
        excluded=bool(reasons) or stage == "перегрев",
        exclusion_reasons=tuple(reasons),
        metrics=metrics,
        breakdown=breakdown,
        invalidation_level=invalidation_level,
        invalidation_method=invalidation_method,
        invalidation_distance_pct=invalidation_distance_pct,
        invalidation_atr_multiple=invalidation_atr_multiple,
        evidence=evidence,
        risks=risks,
        chart_links=_chart_links(series.snapshot.exchange, series.snapshot.contract),
        sources=series.sources,
    )


def _in_play_score(series: CandidateSeries, metrics: Metrics) -> int:
    score = 0
    score += 20 if metrics.relative_volume >= 1.8 else 15 if metrics.relative_volume >= 1.3 else 8 if metrics.relative_volume >= 1.1 else 0
    score += 10 if metrics.relative_volume_15m >= 1.3 else 6 if metrics.relative_volume_15m >= 1.1 else 0
    score += 8 if metrics.relative_volume_4h >= 1.3 else 5 if metrics.relative_volume_4h >= 1.1 else 0
    score += _activity_ratio_points(metrics.relative_trades_1h, 6)
    score += _activity_ratio_points(metrics.relative_trades_15m, 4)
    score += _activity_ratio_points(metrics.relative_trades_4h, 4)
    score += 15 if metrics.relative_volatility_1h >= 2.0 else 10 if metrics.relative_volatility_1h >= 1.5 else 5 if metrics.relative_volatility_1h >= 1.2 else 0
    score += 10 if metrics.quote_volume_24h >= 25_000_000 else 6 if metrics.quote_volume_24h >= 10_000_000 else 0
    score += 10 if metrics.spread_pct <= 0.20 else 5 if metrics.spread_pct <= 0.35 else 0
    score += round(metrics.volume_confirmations / 3 * 8)
    score += 10 if metrics.return_24h_pct >= 15 else 5 if metrics.return_24h_pct >= 7 else 2 if metrics.return_24h_pct >= 3 else 0
    score += 8 if metrics.return_72h_pct >= 30 else 3 if metrics.return_72h_pct >= 12 else 0
    score += 8 if metrics.impulse_gain_pct >= 15 else 4 if metrics.impulse_gain_pct >= 10 else 0
    score += 5 if metrics.timeframe_alignment == 3 else 2 if metrics.timeframe_alignment == 2 else 0
    average_hl = (
        metrics.higher_low_ratio_15m
        + metrics.higher_low_ratio
        + metrics.higher_low_ratio_4h
    ) / 3
    score += 3 if average_hl >= 0.6 else 1 if average_hl >= 0.3 else 0
    if metrics.recent_volume_ratio >= 0.7 or metrics.post_impulse_balance:
        score += 5
    return max(0, min(100, round(score)))


def _activity_ratio_points(value: float | None, maximum: int) -> int:
    if value is None:
        return 0
    if value >= 1.8:
        return maximum
    if value >= 1.3:
        return round(maximum * 0.65)
    if value >= 1.1:
        return round(maximum * 0.35)
    return 0


def _confidence_score(series: CandidateSeries, metrics: Metrics) -> int:
    score = 60
    if metrics.relative_trades_1h is not None and metrics.taker_buy_share_1h is not None:
        score += 5
    score += 10 if metrics.daily_history_days >= 14 else 5 if metrics.daily_history_days >= 7 else 0
    fresh_btc_daily = _fresh_optional_series(
        series.btc_candles_1d, series.snapshot.observed_at, 86_400_000
    )
    score += 5 if len(fresh_btc_daily) >= 15 else 0
    score += 10 if metrics.btc_regime != "н/д" else 0
    score += 10 if metrics.history_hours >= 72 else 5
    return max(0, min(100, score))


def _btc_regime(hourly, four_hour, return_24h, return_72h) -> str:
    if return_24h is None or return_72h is None:
        return "н/д"
    hourly_above_center = hourly[-1].close >= median(item.close for item in hourly[-24:])
    four_hour_above_center = four_hour[-1].close >= median(item.close for item in four_hour[-18:])
    if return_24h > 0 and return_72h > 0 and hourly_above_center and four_hour_above_center:
        return "risk_on"
    if return_24h < 0 and return_72h < 0 and not hourly_above_center and not four_hour_above_center:
        return "risk_off"
    return "mixed"


def _score_breakdown(series: CandidateSeries, metrics: Metrics) -> ScoreBreakdown:
    trend = 0
    trend += 7 if 3 <= metrics.return_24h_pct <= 35 else 3 if metrics.return_24h_pct > 0 else 0
    trend += 5 if 7 <= metrics.return_72h_pct <= 100 else 2 if metrics.return_72h_pct > 0 else 0
    trend += 7 if metrics.timeframe_alignment == 3 else 3 if metrics.timeframe_alignment == 2 else 0
    average_hl = (metrics.higher_low_ratio_15m + metrics.higher_low_ratio + metrics.higher_low_ratio_4h) / 3
    trend += 3 if average_hl >= 0.6 else 1 if average_hl >= 0.3 else 0
    trend += 3 if series.candles_4h[-1].close > median(item.close for item in series.candles_4h[-18:]) else 0
    trend += 3 if metrics.daily_trend_confirmed is True else 0

    volume = 8 if metrics.relative_volume >= 1.8 else 6 if metrics.relative_volume >= 1.3 else 0
    volume += 4 if metrics.relative_volume_15m >= 1.3 else 2 if metrics.relative_volume_15m >= 1.1 else 0
    volume += 4 if metrics.relative_volume_4h >= 1.3 else 2 if metrics.relative_volume_4h >= 1.1 else 0
    volume += 5 if (metrics.relative_trades_1h or 0.0) >= 1.8 else 3 if (metrics.relative_trades_1h or 0.0) >= 1.3 else 0
    buy_share = metrics.taker_buy_share_1h if metrics.taker_buy_share_1h is not None else metrics.green_volume_share
    volume += 4 if buy_share >= 0.58 else 2 if buy_share >= 0.50 else 0
    volume += round(metrics.volume_confirmations / 3 * 5)

    structure = 7 if metrics.impulse_retention >= 0.6 else 3 if metrics.impulse_retention >= 0.5 else 0
    structure += 6 if average_hl >= 0.6 else 3 if average_hl >= 0.3 else 0
    structure += 3 if metrics.one_candle_dominance <= 0.5 else 0
    structure += 4 if metrics.post_impulse_balance else 0

    early_stage = 8 if 0.2 <= metrics.parabolic_extension <= 5.0 else 3
    early_stage += 4 if metrics.return_24h_pct <= 30 else 0
    early_stage += 3 if metrics.upper_wick_ratio <= 0.30 else 0

    liquidity = 5 if series.snapshot.quote_volume_24h >= 25_000_000 else 3
    liquidity += 5 if metrics.spread_pct <= 0.20 else 2 if metrics.spread_pct <= 0.35 else 0
    confirmation = 5 if metrics.volume_confirmations >= 2 and metrics.timeframe_alignment == 3 else 0
    return ScoreBreakdown(min(25, trend), min(25, volume), min(20, structure), early_stage, liquidity, confirmation)


def _exclusion_reasons(series, metrics, in_play_score, now_ms, thresholds) -> list[str]:
    reasons: list[str] = []
    if now_ms - series.snapshot.observed_at > thresholds.stale_after_ms:
        reasons.append("stale_data")
    if series.snapshot.quote_volume_24h < thresholds.min_quote_volume:
        reasons.append("low_liquidity")
    if metrics.spread_pct > thresholds.max_spread_pct:
        reasons.append("wide_spread")
    if series.snapshot.funding > thresholds.max_funding:
        reasons.append("high_funding")
    if in_play_score < 60:
        reasons.append("not_in_play")
    if metrics.history_hours >= 72 and metrics.return_72h_pct <= 0:
        reasons.append("negative_72h_trend")
    if metrics.timeframe_alignment < 3:
        reasons.append("timeframe_disagreement")
    if metrics.volume_confirmations < 2:
        reasons.append("unconfirmed_volume")
    if metrics.impulse_gain_pct >= 5 and metrics.impulse_retention < 0.5:
        reasons.append("one_candle_impulse" if metrics.one_candle_dominance > 0.55 else "failed_impulse")
    healthy_balance = metrics.post_impulse_balance and metrics.relative_volume >= 1.3
    if (
        metrics.return_3h_pct > 1.0
        and metrics.relative_volume >= 1.3
        and metrics.recent_volume_ratio < 0.7
        and not healthy_balance
    ):
        reasons.append("fading_volume")
    if _is_recent_reversal(metrics):
        reasons.append("recent_reversal")
    return reasons


def _stage(series: CandidateSeries, metrics: Metrics) -> str:
    if _is_recent_reversal(metrics):
        return "сломанный импульс"
    overheated = metrics.parabolic_extension > 3.0 and (
        series.snapshot.funding > 0.0005 or metrics.upper_wick_ratio > 0.35
    )
    crowded_daily_impulse = metrics.return_24h_pct > 30 and metrics.relative_volume >= 4.0
    crowded_six_hour_impulse = (
        metrics.return_6h_15m_pct >= 20 and metrics.relative_volume_15m >= 4.0
    )
    if overheated or crowded_daily_impulse or crowded_six_hour_impulse or metrics.return_24h_pct > 40:
        return "перегрев"
    if metrics.post_impulse_balance and metrics.return_24h_pct >= 3:
        return "баланс после импульса"
    if metrics.return_24h_pct < 3 and metrics.relative_volume >= 1.3:
        return "раннее накопление"
    if metrics.return_24h_pct < 12:
        return "начальный импульс"
    return "здоровое продолжение"


def _one_candle_dominance(candles) -> float:
    positive_returns = [
        max(0.0, item.close / previous.close - 1.0)
        for previous, item in zip(candles, candles[1:])
    ]
    total = sum(positive_returns)
    return max(positive_returns, default=0.0) / total if total > 0 else 0.0


def _recent_volume_ratio(volumes) -> float:
    if len(volumes) < 6:
        return 0.0
    previous = median(volumes[-6:-3])
    return median(volumes[-3:]) / previous if previous > 0 else 0.0


def _invalidation(series: CandidateSeries) -> tuple[float, str]:
    lows = [item.low for item in series.candles_1h]
    pivots = [
        lows[index]
        for index in range(2, len(lows) - 2)
        if lows[index] == min(lows[index - 2 : index + 3])
    ]
    if len(pivots) >= 2 and pivots[-1] > pivots[-2]:
        return pivots[-1], "last_1h_higher_low"
    return min(lows[-12:]), "breakout_base_low"


def _evidence(metrics: Metrics) -> tuple[str, ...]:
    daily_return = (
        f"{metrics.return_7d_1d_pct:+.2f}%"
        if metrics.return_7d_1d_pct is not None else "н/д"
    )
    daily_hl = (
        f"{metrics.higher_low_ratio_1d:.2f}"
        if metrics.higher_low_ratio_1d is not None else "н/д"
    )
    btc_correlation = (
        f"{metrics.btc_correlation_30d:+.2f}"
        if metrics.btc_correlation_30d is not None else "н/д"
    )
    btc_relative = (
        f"{metrics.btc_relative_strength_7d_pct:+.2f}%"
        if metrics.btc_relative_strength_7d_pct is not None else "н/д"
    )
    btc_24h = f"{metrics.btc_return_24h_pct:+.2f}%" if metrics.btc_return_24h_pct is not None else "н/д"
    btc_72h = f"{metrics.btc_return_72h_pct:+.2f}%" if metrics.btc_return_72h_pct is not None else "н/д"
    trades_1h = f"{metrics.relative_trades_1h:.2f}x" if metrics.relative_trades_1h is not None else "н/д"
    taker_buy = f"{metrics.taker_buy_share_1h * 100:.1f}%" if metrics.taker_buy_share_1h is not None else "н/д"
    return (
        f"15m: 6h {metrics.return_6h_15m_pct:+.2f}%, RV {metrics.relative_volume_15m:.2f}x, HL {metrics.higher_low_ratio_15m:.2f}",
        f"1h: 24h {metrics.return_24h_pct:+.2f}%, RV {metrics.relative_volume:.2f}x, HL {metrics.higher_low_ratio:.2f}",
        f"4h: {metrics.return_4h_window_hours}h {metrics.return_72h_4h_pct:+.2f}%, RV {metrics.relative_volume_4h:.2f}x, HL {metrics.higher_low_ratio_4h:.2f}",
        f"1D: 7d {daily_return}, HL {daily_hl}, history {metrics.daily_history_days}d",
        f"BTC: regime {metrics.btc_regime}, 24h {btc_24h}, 72h {btc_72h}, corr {btc_correlation}, relative 7d {btc_relative}",
        f"volume confirmations {metrics.volume_confirmations}/3",
        f"activity: trades RV 1h {trades_1h}, volatility RV 1h {metrics.relative_volatility_1h:.2f}x, taker buy {taker_buy}",
        f"post-impulse balance {'held' if metrics.post_impulse_balance else 'not confirmed'}",
        f"impulse retention {metrics.impulse_retention:.2f}",
    )


def _risk_messages(reasons: list[str], metrics: Metrics, invalidation_atr_multiple: float):
    yield from reasons
    if metrics.upper_wick_ratio > 0.30:
        yield "upper_wicks"
    if metrics.parabolic_extension > 3.0:
        yield "extended_from_base"
    if metrics.funding >= 0.00075:
        yield "crowded_funding"
    if metrics.funding <= -0.001:
        yield "short_squeeze_funding"
    if metrics.daily_trend_confirmed is False:
        yield "daily_trend_disagreement"
    if metrics.daily_history_days < 14:
        yield "limited_daily_history"
    if metrics.btc_regime == "risk_off":
        yield "btc_risk_off"
    if metrics.recent_volume_ratio < 0.7 and not (
        metrics.post_impulse_balance and metrics.relative_volume >= 1.3
    ):
        yield "volume_cooling"
    if invalidation_atr_multiple > 4.0:
        yield "distant_invalidation"
    if 24 <= metrics.history_hours < 72:
        yield "limited_history_24_72h"


def _is_recent_reversal(metrics: Metrics) -> bool:
    multiday_failure = (
        metrics.return_72h_pct >= 5.0
        and metrics.return_3h_pct <= -3.0
        and metrics.impulse_retention < 0.5
    )
    fast_failure = (
        metrics.return_1h_pct <= -3.0
        and metrics.peak_drawdown_6h_pct <= -5.0
    )
    return multiday_failure or fast_failure


def _timeframe_alignment(fifteen, hourly, four_hour) -> int:
    fifteen_confirmed = (
        return_pct(fifteen, 24) >= -2.0
        and fifteen[-1].close >= median(item.close for item in fifteen[-96:]) * 0.98
    )
    hourly_confirmed = (
        return_pct(hourly, 24) > 0
        and hourly[-1].close >= median(item.close for item in hourly[-24:])
    )
    four_hour_confirmed = (
        return_pct(four_hour, min(18, len(four_hour) - 1)) > 0
        and four_hour[-1].close >= median(item.close for item in four_hour[-min(18, len(four_hour)) :])
    )
    return sum((fifteen_confirmed, hourly_confirmed, four_hour_confirmed))


def _volume_confirmed(candles, recent: int, short_relative_threshold: float) -> bool:
    volumes = [item.quote_volume for item in candles]
    short_recent = min(6, max(1, len(volumes) // 4))
    short_ratio = relative_volume(
        volumes,
        recent=short_recent,
        baseline_window=min(66, len(volumes) - short_recent),
    )
    if len(volumes) <= recent:
        return short_ratio >= short_relative_threshold
    baseline = median(volumes[:-recent])
    regime_ratio = median(volumes[-recent:]) / baseline if baseline > 0 else 0.0
    return short_ratio >= short_relative_threshold or regime_ratio >= 1.3


def _chart_links(exchange: str, contract: str) -> tuple[str, ...]:
    symbol = contract.upper().removesuffix("USDT")
    screener_contract = f"{symbol}USDT"
    return (
        f"https://scalpstation.com/chart/{screener_contract}",
        f"https://www.tradingview.com/chart/?symbol={exchange.upper()}:{screener_contract}.P",
        f"https://digash.live/#/app/charts-screener?symbol={symbol}",
    )
