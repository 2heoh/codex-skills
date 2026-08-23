from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from math import ceil, isfinite
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .metrics import relative_trade_count, relative_volume, relative_volatility
from .models import Candle, ContractInfo, ContractSnapshot, DiscoveryCandidate


class HttpStatusError(RuntimeError):
    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"HTTP status {status}")
        self.status = status


class JsonHttpClient:
    def __init__(
        self,
        transport: Callable[[str, float], object] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        timeout: float = 10.0,
    ) -> None:
        self._transport = transport or self._default_transport
        self._sleeper = sleeper
        self._timeout = timeout

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> object:
        full_url = f"{url}?{urlencode(params)}" if params else url
        for attempt in range(3):
            try:
                return self._transport(full_url, self._timeout)
            except HttpStatusError as exc:
                if exc.status not in {429, 500, 502, 503, 504} or attempt == 2:
                    raise
            except (HTTPError, URLError) as exc:
                status = getattr(exc, "code", 0)
                if status not in {429, 500, 502, 503, 504} or attempt == 2:
                    raise
            self._sleeper(0.25 * (2**attempt))
        raise RuntimeError("unreachable retry state")

    @staticmethod
    def _default_transport(url: str, timeout: float) -> object:
        request = Request(url, headers={"User-Agent": "Codex-Futures-Pump-Finder/1.0"})
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            raise HttpStatusError(exc.code, str(exc)) from exc


class BinanceAdapter:
    name = "binance"
    base_url = "https://fapi.binance.com"

    def __init__(self, http: JsonHttpClient | Any | None = None) -> None:
        self.http = http or JsonHttpClient()
        self.discovery_warnings: tuple[str, ...] = ()

    def list_perpetuals(self) -> dict[str, ContractInfo]:
        payload = self.http.get_json(f"{self.base_url}/fapi/v1/exchangeInfo")
        return {
            item["baseAsset"]: ContractInfo(item["baseAsset"], self.name, item["symbol"])
            for item in payload["symbols"]
            if item["contractType"] == "PERPETUAL"
            and item["status"] == "TRADING"
            and item["quoteAsset"] == "USDT"
        }

    def active_symbols(self, limit: int) -> tuple[str, ...]:
        return tuple(item.symbol for item in self.active_candidates(limit))

    def active_candidates(self, limit: int) -> tuple[DiscoveryCandidate, ...]:
        contracts = self.list_perpetuals()
        by_contract = {item.contract: item.symbol for item in contracts.values()}
        payload = self.http.get_json(f"{self.base_url}/fapi/v1/ticker/24hr")
        rows = []
        for item in payload:
            if item["symbol"] not in by_contract:
                continue
            high = float(item.get("highPrice", 0.0))
            low = float(item.get("lowPrice", 0.0))
            range_pct = (high - low) / low * 100.0 if low > 0 else 0.0
            rows.append((
                by_contract[item["symbol"]],
                float(item["priceChangePercent"]),
                float(item["quoteVolume"]),
                int(item.get("count", 0)),
                range_pct,
                int(item.get("closeTime", int(time.time() * 1000))),
            ))
        eligible = [row for row in rows if row[2] >= 10_000_000.0 and -2.0 <= row[1] <= 80.0]

        def enrich(row):
            contract = contracts[row[0]]
            activity, error = self._relative_hourly_activity(contract, row[5])
            return ((*row[:5], *activity), error)

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(eligible)))) as executor:
            outcomes = list(executor.map(enrich, eligible))
        failures = [
            (row[0], error) for row, (_, error) in zip(eligible, outcomes) if error is not None
        ]
        if eligible and len(failures) == len(eligible):
            raise RuntimeError(
                f"all relative-activity pre-scans failed ({len(failures)}/{len(eligible)})"
            )
        if failures:
            details = ", ".join(f"{symbol}: {error}" for symbol, error in failures[:5])
            self.discovery_warnings = (
                f"binance: relative-activity pre-scan failed for {len(failures)}/{len(eligible)} contracts ({details})",
            )
        else:
            self.discovery_warnings = ()
        enriched = [row for row, _ in outcomes]
        return _rank_binance_activity(enriched, limit)

    def _relative_hourly_activity(
        self,
        contract: ContractInfo,
        observed_at: int,
    ) -> tuple[tuple[float, float, float], str | None]:
        try:
            values = tuple(
                item for item in self.candles(contract, "1h", 73)
                if item.open_time + 3_600_000 <= observed_at
            )
            _validate_discovery_candles(values)
            relative_trades = relative_trade_count(values, recent=6, baseline_window=66)
            if relative_trades is None:
                raise ValueError("trade count unavailable")
            return ((
                relative_volume([item.quote_volume for item in values], recent=6, baseline_window=66),
                relative_trades,
                relative_volatility(values, recent=6, baseline_window=66),
            ), None)
        except Exception as exc:
            return ((0.0, 0.0, 0.0), str(exc))

    def snapshot(self, contract: ContractInfo) -> ContractSnapshot:
        params = {"symbol": contract.contract}
        ticker = self.http.get_json(f"{self.base_url}/fapi/v1/ticker/24hr", params)
        book = self.http.get_json(f"{self.base_url}/fapi/v1/ticker/bookTicker", params)
        funding = self.http.get_json(f"{self.base_url}/fapi/v1/premiumIndex", params)
        return ContractSnapshot(
            symbol=contract.symbol,
            exchange=self.name,
            contract=contract.contract,
            bid=float(book["bidPrice"]),
            ask=float(book["askPrice"]),
            quote_volume_24h=float(ticker["quoteVolume"]),
            funding=float(funding["lastFundingRate"]),
            observed_at=max(int(ticker.get("closeTime", 0)), int(book.get("time", 0)), int(funding.get("time", 0))),
        )

    def candles(self, contract: ContractInfo, timeframe: str, limit: int) -> tuple[Candle, ...]:
        payload = self.http.get_json(
            f"{self.base_url}/fapi/v1/klines",
            {"symbol": contract.contract, "interval": timeframe, "limit": str(limit)},
        )
        return tuple(
            Candle(
                int(row[0]),
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
                float(row[7]),
                int(row[8]),
                float(row[10]),
            )
            for row in payload
        )


def _rank_binance_activity(
    rows: list[tuple[str, float, float, int, float, float, float, float]],
    limit: int,
) -> tuple[DiscoveryCandidate, ...]:
    eligible = [row for row in rows if row[2] >= 10_000_000.0 and -2.0 <= row[1] <= 80.0]
    early = [row for row in eligible if row[1] <= 3.0]
    moving = [row for row in eligible if row[1] > 3.0]
    early_slots = min(len(early), ceil(limit * 0.25)) if early and limit > 0 else 0
    selected_moving = _round_robin_activity(moving, max(0, limit - early_slots))
    selected_early = _round_robin_activity(early, early_slots)
    selected = [*selected_moving, *selected_early]
    if len(selected) < limit:
        selected_symbols = {row[0] for row in selected}
        selected.extend(
            row for row in _round_robin_activity(eligible, len(eligible))
            if row[0] not in selected_symbols
        )
    return tuple(
        DiscoveryCandidate(row[0], "early" if row[1] <= 3.0 else "moving")
        for row in selected[:limit]
    )


def _round_robin_activity(rows, limit):
    if limit <= 0 or not rows:
        return []
    rankings = (
        sorted(rows, key=lambda row: (row[5], row[6], row[7], row[1]), reverse=True),
        sorted(rows, key=lambda row: (row[6], row[5], row[7], row[1]), reverse=True),
        sorted(rows, key=lambda row: (row[7], row[5], row[6], row[1]), reverse=True),
        sorted(rows, key=lambda row: (row[1], row[2], row[3], row[4]), reverse=True),
        sorted(rows, key=lambda row: (row[3], row[4], row[2], row[1]), reverse=True),
        sorted(rows, key=lambda row: (row[4], row[3], row[2], row[1]), reverse=True),
        sorted(rows, key=lambda row: (row[2], row[3], row[4], row[1]), reverse=True),
    )
    selected = []
    selected_symbols = set()
    for depth in range(len(rows)):
        for ranking in rankings:
            row = ranking[depth]
            if row[0] in selected_symbols:
                continue
            selected.append(row)
            selected_symbols.add(row[0])
            if len(selected) >= limit:
                return selected
    return selected


def _validate_discovery_candles(candles: tuple[Candle, ...]) -> None:
    if len(candles) < 72:
        raise ValueError("fewer than 72 completed 1h candles")
    for left, right in zip(candles, candles[1:]):
        if right.open_time - left.open_time != 3_600_000:
            raise ValueError("invalid 1h cadence")
    for candle in candles:
        prices = (candle.open, candle.high, candle.low, candle.close)
        if any(not isfinite(value) or value <= 0 for value in prices):
            raise ValueError("invalid OHLC")
        if candle.low > min(candle.open, candle.close) or candle.high < max(candle.open, candle.close):
            raise ValueError("invalid OHLC range")
        if not isfinite(candle.quote_volume) or candle.quote_volume < 0:
            raise ValueError("invalid quote volume")
        if candle.trade_count is None or candle.trade_count < 0:
            raise ValueError("invalid trade count")
        taker_buy = candle.taker_buy_quote_volume
        if taker_buy is None or not isfinite(taker_buy) or not 0 <= taker_buy <= candle.quote_volume:
            raise ValueError("invalid taker-buy volume")
