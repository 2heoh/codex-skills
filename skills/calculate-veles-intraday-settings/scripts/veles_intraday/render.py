import json
from datetime import datetime, timezone

from .models import BotPlan, SignalSpec


def _escape(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _number(value: object, digits: int = 4, suffix: str = "") -> str:
    if value is None:
        return "н/д"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}{suffix}"
    return str(value)


def _iso(milliseconds: int) -> str:
    return (
        datetime.fromtimestamp(milliseconds / 1000.0, timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _hard_stop(plan: BotPlan) -> str:
    rule = next((item for item in plan.stop_matrix if item.kind == "hard_price"), None)
    return rule.condition if rule is not None else "н/д"


def _conditional(plan: BotPlan, value: str) -> str:
    if plan.verdict == "WAIT":
        return f"условно — не запускать до триггера; {value}"
    return value


def _signal_spec(signal: SignalSpec) -> str:
    parameters = json.dumps(signal.parameters, ensure_ascii=False, sort_keys=True)
    ui_caveat = (
        "; ui_label=проверить название в Veles"
        if any(
            label in signal.name
            for label in (
                "Trend Switch",
                "Volume detector",
                "Countertrend zone reaction",
            )
        )
        else ""
    )
    return (
        f"name={signal.name}; timeframe={signal.timeframe}; "
        f"direction={signal.direction}; parameters={parameters}; "
        f"logic={signal.logic}; lifetime={signal.lifetime}; "
        f"cancellation={signal.cancellation}{ui_caveat}"
    )


def _signals(plan: BotPlan) -> str:
    values = [_signal_spec(signal) for signal in plan.entry_signals]
    return "; ".join(values) if values else "н/д"


def render_markdown(plan: BotPlan) -> str:
    metrics = plan.metrics
    request = plan.request
    lines = [
        "## Паспорт анализа",
        "",
        "| Поле | Значение |",
        "|---|---|",
        f"| Символ и контракт | {request.symbol} perpetual |",
        f"| Время данных | {_iso(plan.observed_at_ms)} |",
        f"| Режим монеты | {_escape(metrics.get('symbol_regime', 'н/д'))} |",
        f"| Направление | {(plan.direction or 'н/д').upper()} |",
        f"| Вердикт | {plan.verdict} |",
        f"| Причины | {_escape(', '.join(plan.reasons))} |",
        f"| BTC H1/H4 | {_escape(plan.btc.get('regime', 'н/д'))}; "
        f"{_number(plan.btc.get('h1_return_24h_pct'), 4, '%')} / "
        f"{_number(plan.btc.get('h4_return_72h_pct'), 4, '%')} |",
        f"| Корреляция D1/H1 | "
        f"{_number(plan.btc.get('strategic_correlation_d1'))} "
        f"({plan.btc.get('strategic_correlation_band', 'н/д')}) / "
        f"{_number(plan.btc.get('tactical_correlation_h1'))} "
        f"({plan.btc.get('tactical_correlation_band', 'н/д')}) |",
        f"| Относительная сила к BTC 24h/7d | "
        f"{_number(plan.btc.get('relative_strength_24h_pct'), 4, '%')} / "
        f"{_number(plan.btc.get('relative_strength_7d_pct'), 4, '%')} |",
        f"| Основная инвалидация | {_number(metrics.get('invalidation_price'), 8)} |",
        f"| ATR15 | {_number(metrics.get('atr15_pct'), 4, '%')} |",
        f"| Spread / funding | {_number(metrics.get('spread_pct'), 4, '%')} / "
        f"{_number(metrics.get('funding_pct'), 4, '%')} |",
        f"| Пороги отчёта | {_escape(json.dumps(metrics.get('report_thresholds', {}), ensure_ascii=False, sort_keys=True))} |",
        "",
        "## Сводная таблица Veles",
        "",
        "| Раздел | Поле Veles | Значение для ввода | Тип | Обоснование |",
        "|---|---|---|---|---|",
        f"| Капитал | Депозит | "
        f"{f'{request.deposit:.2f} USDT' if request.deposit is not None else 'н/д'} | Фиксированный | Вход пользователя не меняется |",
        f"| Капитал | Плечо | "
        f"{_number(request.leverage, 2, 'x') if request.leverage is not None else 'н/д'} | Фиксированный | Неизвестное плечо не выводится |",
    ]

    if plan.verdict == "NO BOT":
        lines.append(
            f"| Отказ | Причины | {_escape(', '.join(plan.reasons))} | Не запускать | "
            "Рабочая сетка и ордера не формируются |"
        )
    elif plan.grid is None:
        lines.append(
            f"| Ожидание | Статус | {_escape(_conditional(plan, ', '.join(plan.reasons)))} | "
            "Не запускать | Условная сетка не сформирована до появления направления и триггера |"
        )
    else:
        lines.extend(
            (
                f"| Вход | Сигналы | {_escape(_conditional(plan, _signals(plan)))} | Сигнальный | "
                "Контекст, триггер и подтверждение соединены явной логикой |",
                f"| Сетка | Число / глубина | {_escape(_conditional(plan, f'{len(plan.grid.orders)} / {plan.grid.depth_pct:.4f}%'))} | Фиксированный | Полная сетка до инвалидации |",
                f"| Сетка | Средняя цена | {_escape(_conditional(plan, f'{plan.grid.average_entry:.8f}'))} | Расчётный | После заполнения всей сетки |",
                f"| Stop loss | Hard stop | {_escape(_conditional(plan, _hard_stop(plan)))} | Фиксированный | Аварийный stop не удаляется |",
            )
        )
        for take in plan.take_profits:
            signal = (
                f"; {_signal_spec(take.signal)}"
                if take.signal is not None
                else ""
            )
            value = _conditional(
                plan,
                f"{take.target_pct:.4f}% / {take.weight_pct:.2f}%{signal}",
            )
            lines.append(
                f"| Take profit | TP{take.number} | {_escape(value)} | {take.mode} | "
                f"{take.label}; net={take.net_status} |"
            )
        if plan.risk is not None:
            loss_usdt = (
                f"{plan.risk.loss_usdt:.2f} USDT"
                if plan.risk.loss_usdt is not None
                else "н/д"
            )
            risk_parts = [f"{plan.risk.loss_pct_of_notional:.4f}% of notional"]
            if request.leverage is not None:
                risk_parts.append(
                    f"{plan.risk.loss_pct_of_notional * request.leverage:.4f}% of deposit"
                )
            risk_parts.append(loss_usdt)
            risk_value = _conditional(plan, " / ".join(risk_parts))
            lines.append(
                f"| Риск | Полная сетка до stop | {_escape(risk_value)} | Расчётный | "
                "Процент notional всегда доступен; deposit loss требует известного плеча |"
            )

    if plan.conservative_alternative is not None:
        alternative = plan.conservative_alternative
        lines.extend(
            (
                "",
                "### Консервативная альтернатива",
                "",
                *(
                    (
                        "условно — не запускать до триггера; консервативная альтернатива "
                        "также не является разрешением на запуск.",
                        "",
                    )
                    if plan.verdict == "WAIT"
                    else ()
                ),
                "| Направление | Hard stop | Доп. подтверждение | Ордеры | Срок | Причины |",
                "|---|---:|---|---:|---:|---|",
                f"| {str(alternative['direction']).upper()} | {alternative['hard_stop_price']:.8f} | "
                f"{_escape(alternative['extra_trigger_confirmation'])} | {alternative['order_count']} | "
                f"{alternative['lifecycle_hours']} h | {_escape(', '.join(alternative['ambiguity_triggers']))} |",
            )
        )

    lines.extend(("", "## Ордера сетки", ""))
    if plan.grid is None and plan.verdict == "WAIT":
        lines.append(
            f"условно — не запускать до триггера; ордера не сформированы: "
            f"{_escape(', '.join(plan.reasons))}."
        )
    elif plan.verdict == "NO BOT" or plan.grid is None:
        lines.append(
            "Ордера отсутствуют: для `NO BOT` рабочая псевдосетка не выводится."
        )
    else:
        lines.extend(
            (
                "| № | Отступ | Доля депозита | Кумулятивная доля | Цена |",
                "|---:|---:|---:|---:|---:|",
            )
        )
        cumulative = 0.0
        for order in plan.grid.orders:
            cumulative += order.weight_pct
            values = (
                f"{order.offset_pct:.4f}%",
                f"{order.weight_pct:.4f}%",
                f"{cumulative:.4f}%",
                f"{order.price:.8f}",
            )
            if plan.verdict == "WAIT":
                values = tuple(
                    f"условно — не запускать до триггера; {value}" for value in values
                )
            lines.append(
                f"| {order.number} | {values[0]} | {values[1]} | {values[2]} | {values[3]} |"
            )

    lines.extend(
        (
            "",
            "## Матрица остановки",
            "",
            "| Категория | Тип | Измеримое условие | Действие | Исполнение |",
            "|---|---|---|---|---|",
        )
    )
    if plan.stop_matrix:
        for rule in plan.stop_matrix:
            lines.append(
                f"| {_escape(rule.category)} | {_escape(rule.kind)} | {_escape(rule.condition)} | "
                f"{_escape(rule.action)} | {_escape(rule.execution)} |"
            )
    else:
        if plan.verdict == "WAIT":
            lines.append(
                f"| Ожидание | WAIT | {_escape(_conditional(plan, ', '.join(plan.reasons)))} | "
                "Не запускать до триггера | Вручную |"
            )
        else:
            lines.append(
                "| Отказ | NO BOT | Нет валидной конфигурации | Не запускать | Вручную |"
            )

    lines.extend(("", "## Проверка перед ручным запуском", ""))
    lines.extend(f"- {_escape(check)}" for check in plan.backtest_checks)
    lines.extend(("", "## Ограничения расчёта", ""))
    lines.extend(f"- {_escape(item)}" for item in plan.limitations)
    return "\n".join(lines)
