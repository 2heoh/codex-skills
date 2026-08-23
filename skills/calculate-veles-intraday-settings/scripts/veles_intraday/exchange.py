import json
import math
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .models import (
    AnalysisRequest,
    Candle,
    InstrumentRules,
    MarketBundle,
    validate_candles,
)


BASE_URL = "https://fapi.binance.com"
USER_AGENT = "calculate-veles-intraday-settings/1.0 (public market analysis)"
TIMEOUT_SECONDS = 15
MAX_RETRIES = 2

INTERVALS_MS = {
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
HISTORY_COUNTS = {"5m": 240, "15m": 240, "1h": 180, "4h": 100, "1d": 45}


class DataError(ValueError):
    """Market data was unavailable or failed a required integrity check."""


def _finite_float(value: object, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {label}") from exc
    if not math.isfinite(number):
        raise ValueError(f"invalid {label}")
    return number


def _parse_candle_row(row: dict[str, object]) -> Candle:
    return Candle(
        open_time_ms=int(row["open_time_ms"]),
        open=_finite_float(row["open"], "open"),
        high=_finite_float(row["high"], "high"),
        low=_finite_float(row["low"], "low"),
        close=_finite_float(row["close"], "close"),
        quote_volume=_finite_float(row["quote_volume"], "quote volume"),
        trade_count=(
            None if row.get("trade_count") is None else int(row["trade_count"])
        ),
    )


def _validate_series(
    symbol: str,
    interval: str,
    candles: tuple[Candle, ...],
    observed_at_ms: int,
) -> None:
    endpoint = "/fapi/v1/klines"
    interval_ms = INTERVALS_MS[interval]
    try:
        validate_candles(candles, interval_ms, HISTORY_COUNTS[interval])
        last_close_ms = candles[-1].open_time_ms + interval_ms - 1
        if last_close_ms > observed_at_ms:
            raise ValueError("incomplete candle")
        if observed_at_ms - last_close_ms > interval_ms:
            raise ValueError("stale completed candle history")
    except (IndexError, ValueError) as exc:
        raise DataError(f"{endpoint} {symbol} {interval}: {exc}") from exc


def load_fixture(path: str | Path, request: AnalysisRequest) -> MarketBundle:
    """Load and validate a deterministic Binance-shaped market bundle."""
    source = Path(path)
    endpoint = f"fixture {source}"
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        fixture_symbol = str(payload["symbol"]).upper()
        if fixture_symbol != request.symbol:
            raise ValueError(
                f"fixture symbol {fixture_symbol} does not match {request.symbol}"
            )
        fixture_observed_at = int(payload["observed_at_ms"])
        if fixture_observed_at <= 0:
            raise ValueError("invalid observation time")
        observed_at_ms = (
            min(fixture_observed_at, request.analysis_end_ms)
            if request.analysis_end_ms is not None
            else fixture_observed_at
        )
        rules_payload = payload["rules"]
        rules = InstrumentRules(
            tick_size=_finite_float(rules_payload["tick_size"], "tick size"),
            min_notional=_finite_float(
                rules_payload["min_notional"], "minimum notional"
            ),
        )
        snapshot_matches = (
            request.analysis_end_ms is None
            or request.analysis_end_ms == fixture_observed_at
        )
        spread_pct = (
            _finite_float(payload["spread_pct"], "spread")
            if snapshot_matches
            else None
        )
        funding_pct = (
            _finite_float(payload["funding_pct"], "funding")
            if snapshot_matches
            else None
        )
        if spread_pct is not None and spread_pct < 0:
            raise ValueError("spread must be non-negative")

        def parse_group(group_name: str, group_symbol: str) -> dict[str, tuple[Candle, ...]]:
            raw_group = payload[group_name]
            parsed: dict[str, tuple[Candle, ...]] = {}
            for interval, interval_ms in INTERVALS_MS.items():
                rows = tuple(_parse_candle_row(row) for row in raw_group[interval])
                completed = tuple(
                    candle
                    for candle in rows
                    if candle.open_time_ms + interval_ms - 1 <= observed_at_ms
                )[-HISTORY_COUNTS[interval] :]
                _validate_series(group_symbol, interval, completed, observed_at_ms)
                parsed[interval] = completed
            return parsed

        candles = parse_group("candles", request.symbol)
        btc_candles = parse_group("btc_candles", "BTCUSDT")
    except DataError:
        raise
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        raise DataError(f"{endpoint} {request.symbol}: {exc}") from exc

    return MarketBundle(
        symbol=request.symbol,
        observed_at_ms=observed_at_ms,
        rules=rules,
        candles=candles,
        btc_candles=btc_candles,
        spread_pct=spread_pct,
        funding_pct=funding_pct,
        instrument_rules_provenance="fixture instrument rules",
    )


class BinanceFuturesClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout: int = TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request_json(
        self,
        endpoint: str,
        symbol: str,
        params: dict[str, object] | None = None,
    ) -> object:
        query = f"?{urlencode(params)}" if params else ""
        url = f"{self.base_url}{endpoint}{query}"
        last_error: Exception | None = None
        for _attempt in range(MAX_RETRIES + 1):
            try:
                request = Request(url, headers={"User-Agent": USER_AGENT})
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                return json.loads(raw.decode("utf-8"))
            except (
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                UnicodeError,
                json.JSONDecodeError,
            ) as exc:
                last_error = exc
        raise DataError(f"{endpoint} {symbol}: {last_error}") from last_error

    def _instrument_rules(self, symbol: str) -> InstrumentRules:
        endpoint = "/fapi/v1/exchangeInfo"
        payload = self._request_json(endpoint, symbol)
        try:
            instruments = payload["symbols"]
            instrument = next(item for item in instruments if item["symbol"] == symbol)
            if (
                instrument["status"] != "TRADING"
                or instrument["quoteAsset"] != "USDT"
                or instrument["contractType"] != "PERPETUAL"
            ):
                raise ValueError("contract is not an active USDT perpetual")
            filters = {
                item["filterType"]: item for item in instrument.get("filters", [])
            }
            tick_size = _finite_float(
                filters["PRICE_FILTER"]["tickSize"], "tick size"
            )
            notional_filter = filters.get("MIN_NOTIONAL") or filters.get("NOTIONAL")
            if notional_filter is None:
                raise ValueError("minimum notional filter is missing")
            min_notional = _finite_float(
                notional_filter.get("notional", notional_filter.get("minNotional")),
                "minimum notional",
            )
            return InstrumentRules(tick_size, min_notional)
        except (KeyError, StopIteration, TypeError, ValueError) as exc:
            raise DataError(f"{endpoint} {symbol}: {exc}") from exc

    def _validate_ticker(self, symbol: str) -> None:
        endpoint = "/fapi/v1/ticker/24hr"
        payload = self._request_json(endpoint, symbol, {"symbol": symbol})
        try:
            if payload["symbol"] != symbol:
                raise ValueError("ticker symbol mismatch")
            if _finite_float(payload["quoteVolume"], "24-hour quote volume") < 0:
                raise ValueError("negative 24-hour quote volume")
        except (KeyError, TypeError, ValueError) as exc:
            raise DataError(f"{endpoint} {symbol}: {exc}") from exc

    def _spread_pct(self, symbol: str) -> float:
        endpoint = "/fapi/v1/ticker/bookTicker"
        payload = self._request_json(endpoint, symbol, {"symbol": symbol})
        try:
            if payload["symbol"] != symbol:
                raise ValueError("book ticker symbol mismatch")
            bid = _finite_float(payload["bidPrice"], "bid price")
            ask = _finite_float(payload["askPrice"], "ask price")
            if bid <= 0 or ask <= 0 or ask < bid:
                raise ValueError("invalid bid/ask")
            return (ask - bid) / ((ask + bid) / 2.0) * 100.0
        except (KeyError, TypeError, ValueError) as exc:
            raise DataError(f"{endpoint} {symbol}: {exc}") from exc

    def _funding_pct(self, symbol: str) -> float:
        endpoint = "/fapi/v1/premiumIndex"
        payload = self._request_json(endpoint, symbol, {"symbol": symbol})
        try:
            if payload["symbol"] != symbol:
                raise ValueError("premium index symbol mismatch")
            # Binance returns a decimal ratio; all downstream gates use percent points.
            return _finite_float(payload["lastFundingRate"], "funding rate") * 100.0
        except (KeyError, TypeError, ValueError) as exc:
            raise DataError(f"{endpoint} {symbol}: {exc}") from exc

    def _candles(
        self,
        symbol: str,
        interval: str,
        cutoff_ms: int,
        historical_cutoff: bool,
    ) -> tuple[Candle, ...]:
        endpoint = "/fapi/v1/klines"
        params: dict[str, object] = {
            "symbol": symbol,
            "interval": interval,
            "limit": HISTORY_COUNTS[interval] + 1,
        }
        if historical_cutoff:
            params["endTime"] = cutoff_ms
        payload = self._request_json(endpoint, symbol, params)
        try:
            if not isinstance(payload, list):
                raise ValueError("kline response must be a list")
            candles: list[Candle] = []
            for row in payload:
                if not isinstance(row, list) or len(row) < 9:
                    raise ValueError("invalid kline row")
                if int(row[6]) > cutoff_ms:
                    continue
                candles.append(
                    Candle(
                        open_time_ms=int(row[0]),
                        open=_finite_float(row[1], "open"),
                        high=_finite_float(row[2], "high"),
                        low=_finite_float(row[3], "low"),
                        close=_finite_float(row[4], "close"),
                        quote_volume=_finite_float(row[7], "quote volume"),
                        trade_count=int(row[8]),
                    )
                )
            result = tuple(candles[-HISTORY_COUNTS[interval] :])
            _validate_series(symbol, interval, result, cutoff_ms)
            return result
        except DataError:
            raise
        except (IndexError, TypeError, ValueError) as exc:
            raise DataError(f"{endpoint} {symbol} {interval}: {exc}") from exc

    def load_bundle(self, request: AnalysisRequest) -> MarketBundle:
        symbol = request.symbol
        cutoff_ms = request.analysis_end_ms or int(time.time() * 1000)
        rules = self._instrument_rules(symbol)
        if request.analysis_end_ms is None:
            self._validate_ticker(symbol)
            spread_pct = self._spread_pct(symbol)
            funding_pct = self._funding_pct(symbol)
        else:
            spread_pct = None
            funding_pct = None
        candles = {
            interval: self._candles(
                symbol,
                interval,
                cutoff_ms,
                request.analysis_end_ms is not None,
            )
            for interval in INTERVALS_MS
        }
        btc_candles = (
            candles
            if symbol == "BTCUSDT"
            else {
                interval: self._candles(
                    "BTCUSDT",
                    interval,
                    cutoff_ms,
                    request.analysis_end_ms is not None,
                )
                for interval in INTERVALS_MS
            }
        )
        return MarketBundle(
            symbol=symbol,
            observed_at_ms=cutoff_ms,
            rules=rules,
            candles={name: tuple(values) for name, values in candles.items()},
            btc_candles={name: tuple(values) for name, values in btc_candles.items()},
            spread_pct=spread_pct,
            funding_pct=funding_pct,
            instrument_rules_provenance=(
                "current Binance /fapi/v1/exchangeInfo at analysis time"
            ),
        )
