from __future__ import annotations

from collections.abc import Sequence
from math import isfinite

from .models import CandidateResult, CandidateSeries, ScanReport
from .scoring import Thresholds, evaluate_candidate


def discover_symbols(
    adapters: Sequence[object], limit: int = 40
) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, tuple[str, ...]]]:
    adapter = _only_adapter(adapters)
    if adapter is None:
        return (), ("binance: unavailable",), {}
    try:
        if hasattr(adapter, "active_candidates"):
            selected = tuple(
                _normalize_symbol(item.symbol)
                for item in adapter.active_candidates(limit)
            )
        else:
            selected = tuple(
                _normalize_symbol(symbol) for symbol in adapter.active_symbols(limit)
            )
    except Exception as exc:
        return (), (f"{adapter.name}: {exc}",), {}
    selected = tuple(symbol for symbol in dict.fromkeys(selected) if symbol)[:limit]
    warnings = tuple(getattr(adapter, "discovery_warnings", ()))
    return selected, warnings, {symbol: (adapter.name,) for symbol in selected}


def run_scan(
    symbols: Sequence[str],
    adapters: Sequence[object],
    now_ms: int,
    top: int = 5,
    thresholds: Thresholds = Thresholds(),
) -> ScanReport:
    normalized = tuple(dict.fromkeys(_normalize_symbol(symbol) for symbol in symbols if symbol.strip()))
    source_errors: list[str] = []
    limitations: list[str] = []
    adapter = _only_adapter(adapters)
    contracts = {}
    catalog_available = False
    if adapter is not None:
        try:
            contracts = adapter.list_perpetuals()
            catalog_available = True
        except Exception as exc:
            source_errors.append(f"{adapter.name}: {exc}")

    btc_context: dict[str, tuple] = {}
    btc_contract = contracts.get("BTC")
    if adapter is not None and btc_contract is not None:
        for timeframe, limit in (("1h", 169), ("4h", 91), ("1d", 32)):
            values = _optional_candles(
                adapter, btc_contract, timeframe, limit, limitations, "BTC", now_ms
            )
            if values:
                btc_context[timeframe] = values

    results: list[CandidateResult] = []
    acquisition_attempts = 0
    acquisition_successes = 0
    for symbol in normalized:
        if symbol not in contracts or adapter is None:
            limitations.append(f"{symbol}: no perpetual contract")
            continue
        acquisition_attempts += 1
        result = _evaluate_one(
            symbol, adapter, contracts[symbol], btc_context, now_ms, thresholds, limitations
        )
        if result is not None:
            acquisition_successes += 1
            results.append(result)

    main = sorted(
        (item for item in results if not item.excluded and item.score >= 60),
        key=lambda item: item.score,
        reverse=True,
    )[: min(max(top, 0), 5)]
    overheated = sorted(
        (item for item in results if item.stage == "перегрев"),
        key=lambda item: item.score,
        reverse=True,
    )
    borderline = sorted(
        (item for item in results if item not in main and item not in overheated),
        key=lambda item: item.score,
        reverse=True,
    )
    return ScanReport(
        observed_at=now_ms,
        candidates=tuple(main),
        overheated=tuple(overheated),
        borderline=tuple(borderline),
        source_errors=tuple(source_errors),
        checked_contracts=acquisition_attempts,
        evaluated_contracts=acquisition_successes,
        thresholds=thresholds,
        limitations=tuple(limitations),
        sources_checked=((adapter.name,) if adapter is not None and catalog_available else ()),
        total_source_failure=bool(adapters) and (
            not catalog_available or (acquisition_attempts > 0 and acquisition_successes == 0)
        ),
    )


def _evaluate_one(symbol, adapter, contract, btc_context, now_ms, thresholds, limitations):
    try:
        snapshot = adapter.snapshot(contract)
        series = CandidateSeries(
            snapshot=snapshot,
            candles_15m=tuple(adapter.candles(contract, "15m", 289)),
            candles_1h=tuple(adapter.candles(contract, "1h", 169)),
            candles_4h=tuple(adapter.candles(contract, "4h", 91)),
            sources=(adapter.name,),
            candles_1d=_optional_candles(
                adapter, contract, "1d", 32, limitations, symbol, snapshot.observed_at
            ),
            btc_candles_1d=tuple(btc_context.get("1d", ())),
            btc_candles_1h=tuple(btc_context.get("1h", ())),
            btc_candles_4h=tuple(btc_context.get("4h", ())),
        )
        result = evaluate_candidate(series, now_ms=now_ms, thresholds=thresholds)
    except Exception as exc:
        limitations.append(f"{symbol}: no confirmed data ({adapter.name}: {exc})")
        return None
    if result.excluded:
        limitations.append(
            f"{symbol}: non-confirming Binance data ({','.join(result.exclusion_reasons) or result.stage})"
        )
    if result.metrics.history_hours < 72:
        limitations.append(f"{symbol}: limited history {result.metrics.history_hours:.0f}h")
    return result


def _only_adapter(adapters: Sequence[object]):
    if len(adapters) > 1:
        raise ValueError("Binance-only pipeline accepts one adapter")
    return adapters[0] if adapters else None


def _optional_candles(adapter, contract, timeframe, limit, limitations, label, observed_at):
    try:
        values = tuple(adapter.candles(contract, timeframe, limit))
    except Exception as exc:
        limitations.append(f"{adapter.name}: {label} {timeframe} unavailable ({exc})")
        return ()
    step_ms = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}[timeframe]
    try:
        _validate_optional_candles(values, step_ms)
    except ValueError as exc:
        limitations.append(f"{adapter.name}: {label} {timeframe} invalid ({exc})")
        return ()
    if values and (
        values[-1].open_time > observed_at + step_ms
        or observed_at - values[-1].open_time > 2 * step_ms
    ):
        limitations.append(f"{adapter.name}: {label} {timeframe} stale")
        return ()
    return values


def _validate_optional_candles(values, step_ms):
    previous_time = None
    for candle in values:
        if previous_time is not None:
            if candle.open_time <= previous_time:
                raise ValueError("times must be strictly increasing")
            if candle.open_time - previous_time != step_ms:
                raise ValueError("cadence is invalid")
        previous_time = candle.open_time
        prices = (candle.open, candle.high, candle.low, candle.close)
        if any(not isfinite(price) or price <= 0 for price in prices):
            raise ValueError("prices must be finite positive values")
        if candle.quote_volume < 0 or not isfinite(candle.quote_volume):
            raise ValueError("volume must be finite and non-negative")
        if (
            candle.low > candle.high
            or candle.high < max(candle.open, candle.close)
            or candle.low > min(candle.open, candle.close)
        ):
            raise ValueError("candle has invalid OHLC range")


def _normalize_symbol(symbol: str) -> str:
    value = symbol.strip().upper()
    changed = True
    while changed:
        changed = False
        for suffix in ("-USDT-SWAP", "USDT", ".P", ".F"):
            if value.endswith(suffix):
                value = value[: -len(suffix)]
                changed = True
                break
    return value
