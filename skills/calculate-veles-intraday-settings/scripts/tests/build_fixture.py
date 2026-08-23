import json
from pathlib import Path


INTERVALS = {
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
COUNTS = {"5m": 240, "15m": 240, "1h": 180, "4h": 100, "1d": 45}


def series(count, interval_ms, end_ms, terminal_price, drift, volume):
    rows = []
    factors = [
        1.0 + drift + ((index % 9) - 4) * 0.00035 for index in range(count)
    ]
    cumulative_growth = 1.0
    for factor in factors:
        cumulative_growth *= factor
    price = terminal_price / cumulative_growth
    start_ms = end_ms + 1 - count * interval_ms
    for index, factor in enumerate(factors):
        open_price = price
        close = open_price * factor
        high = max(open_price, close) * 1.004
        low = min(open_price, close) * 0.996
        rows.append(
            {
                "open_time_ms": start_ms + index * interval_ms,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                "quote_volume": volume * (1.0 + (index % 7) * 0.08),
                "trade_count": int(1000 * (1.0 + (index % 5) * 0.10)),
            }
        )
        price = close
    return rows


observed_at_ms = 1_787_443_199_999
payload = {
    "symbol": "POLUSDT",
    "observed_at_ms": observed_at_ms,
    "rules": {"tick_size": 0.0001, "min_notional": 5.0},
    "spread_pct": 0.03,
    "funding_pct": 0.01,
    "candles": {
        name: series(COUNTS[name], step, observed_at_ms, 0.23, 0.0006, 2_000_000.0)
        for name, step in INTERVALS.items()
    },
    "btc_candles": {
        name: series(
            COUNTS[name], step, observed_at_ms, 110_000.0, 0.0003, 1_000_000_000.0
        )
        for name, step in INTERVALS.items()
    },
}

target = Path(__file__).parent / "fixtures" / "polusdt_bundle.json"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
