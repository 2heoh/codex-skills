from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Candle:
    open_time_ms: int
    open: float
    high: float
    low: float
    close: float
    quote_volume: float
    trade_count: int | None = None


@dataclass(frozen=True)
class AnalysisRequest:
    symbol: str
    direction: str = "auto"
    deposit: float | None = None
    leverage: float | None = None
    max_loss_pct: float | None = None
    fee_pct_per_side: float | None = None
    slippage_pct: float | None = None
    analysis_end_ms: int | None = None
    in_play_start_ms: int | None = None

    def __post_init__(self) -> None:
        normalized = self.symbol.upper()
        if not normalized.endswith("USDT"):
            normalized += "USDT"
        object.__setattr__(self, "symbol", normalized)
        if self.direction not in {"auto", "long", "short"}:
            raise ValueError("direction must be auto, long or short")
        for name in ("deposit", "leverage", "max_loss_pct"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")


class JsonMixin:
    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class InstrumentRules(JsonMixin):
    tick_size: float
    min_notional: float

    def __post_init__(self) -> None:
        if self.tick_size <= 0 or self.min_notional <= 0:
            raise ValueError("instrument rules must be positive")


@dataclass(frozen=True)
class MarketBundle(JsonMixin):
    symbol: str
    observed_at_ms: int
    rules: InstrumentRules
    candles: dict[str, tuple[Candle, ...]]
    btc_candles: dict[str, tuple[Candle, ...]]
    spread_pct: float | None
    funding_pct: float | None
    instrument_rules_provenance: str = "unspecified"


@dataclass(frozen=True)
class SignalSpec(JsonMixin):
    name: str
    timeframe: str
    direction: str
    parameters: dict[str, object]
    logic: str
    lifetime: str
    cancellation: str

    def __post_init__(self) -> None:
        if self.logic not in {"AND", "OR"}:
            raise ValueError("signal logic must be AND or OR")


@dataclass(frozen=True)
class GridOrder(JsonMixin):
    number: int
    offset_pct: float
    weight_pct: float
    price: float

    def __post_init__(self) -> None:
        if self.weight_pct <= 0:
            raise ValueError("grid weight must be positive")


@dataclass(frozen=True)
class GridPlan(JsonMixin):
    mode: str
    orders: tuple[GridOrder, ...]
    depth_pct: float
    average_entry: float
    compatibility: str


@dataclass(frozen=True)
class TakeProfit(JsonMixin):
    number: int
    target_pct: float
    weight_pct: float
    mode: str
    signal: SignalSpec | None
    label: str
    net_status: str = "unknown"

    def __post_init__(self) -> None:
        if self.weight_pct <= 0:
            raise ValueError("take profit weight must be positive")


@dataclass(frozen=True)
class StopRule(JsonMixin):
    category: str
    kind: str
    condition: str
    action: str
    execution: str


@dataclass(frozen=True)
class RiskEstimate(JsonMixin):
    loss_pct_of_notional: float
    loss_usdt: float | None
    status: str


@dataclass(frozen=True)
class BotPlan(JsonMixin):
    request: AnalysisRequest
    observed_at_ms: int
    verdict: str
    direction: str | None
    reasons: tuple[str, ...]
    metrics: dict[str, object]
    btc: dict[str, object]
    entry_signals: tuple[SignalSpec, ...]
    grid: GridPlan | None
    take_profits: tuple[TakeProfit, ...]
    stop_matrix: tuple[StopRule, ...]
    risk: RiskEstimate | None
    conservative_alternative: dict[str, object] | None
    backtest_checks: tuple[str, ...]
    limitations: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.verdict not in {"RUN", "WAIT", "NO BOT"}:
            raise ValueError("verdict must be RUN, WAIT or NO BOT")


def validate_candles(
    candles: tuple[Candle, ...], interval_ms: int, minimum_count: int
) -> None:
    if len(candles) < minimum_count:
        raise ValueError("insufficient candle history")
    if any(candle.open_time_ms % interval_ms != 0 for candle in candles):
        raise ValueError("candle time must be aligned to the UTC interval")
    for previous, current in zip(candles, candles[1:]):
        if current.open_time_ms <= previous.open_time_ms:
            raise ValueError("candle times must be strictly increasing")
        if current.open_time_ms - previous.open_time_ms != interval_ms:
            raise ValueError("candle interval gap")
    for candle in candles:
        prices = (candle.open, candle.high, candle.low, candle.close)
        if (
            min(prices) <= 0
            or candle.low > min(candle.open, candle.close)
            or candle.high < max(candle.open, candle.close)
        ):
            raise ValueError("invalid OHLC")
        if candle.quote_volume < 0 or (
            candle.trade_count is not None and candle.trade_count < 0
        ):
            raise ValueError("invalid candle activity")
