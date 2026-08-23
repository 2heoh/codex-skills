from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone

from .models import CandidateResult, ScanReport


def render_markdown(report: ScanReport) -> str:
    observed = datetime.fromtimestamp(report.observed_at / 1000, tz=timezone.utc).isoformat()
    thresholds = report.thresholds
    lines = [
        "# Монеты в игре — Binance Futures",
        "",
        f"- Время снимка: {observed}",
        f"- Проверено контрактов: попыток {report.checked_contracts}; успешно оценено {report.evaluated_contracts}",
        f"- Источники данных: {', '.join(report.sources_checked) or 'недоступны'}",
        f"- Пороги: quote volume ≥ ${thresholds.min_quote_volume:,.0f}; Spread ≤ {thresholds.max_spread_pct:.2f}%; Funding ≤ {thresholds.max_funding * 100:.2f}%",
        "- In Play — активность и внимание к инструменту; Long — качество восходящего сетапа; Confidence — полнота данных, не вероятность прибыли.",
        "- Режим анализа: только публичный Binance Futures API; внешние скринеры и графики не использовались для оценки.",
        "",
        "## Сводная таблица",
        "",
    ]
    lines.extend(_summary_table((*report.candidates, *report.overheated)))
    lines.extend([
        "",
        "## Кандидаты",
        "",
    ])
    if report.candidates:
        for index, candidate in enumerate(report.candidates, start=1):
            lines.extend(_candidate_markdown(candidate, index))
    else:
        lines.append("Валидных кандидатов сейчас нет.")

    lines.extend(["", "## Перегретые — не догонять", ""])
    lines.extend(_compact_rows(report.overheated))
    lines.extend(["", "## Пограничные кандидаты", ""])
    lines.extend(_compact_rows(report.borderline))
    lines.extend(["", "## Ограничения данных", ""])
    limitations = list(report.limitations) + list(report.source_errors)
    lines.extend(f"- {item}" for item in limitations)
    if not limitations:
        lines.append("- Существенных ограничений источников не зафиксировано.")
    lines.extend([
        "",
        "> Это исследовательский список, а не гарантия прибыли или команда открыть позицию.",
    ])
    return "\n".join(lines) + "\n"


def report_to_json(report: ScanReport) -> str:
    return json.dumps(asdict(report), ensure_ascii=False, indent=2, sort_keys=True)


def _candidate_markdown(candidate: CandidateResult, index: int) -> list[str]:
    metrics = candidate.metrics
    evidence = "; ".join(candidate.evidence)
    risks = ", ".join(candidate.risks) if candidate.risks else "явных жёстких рисков не найдено"
    links = " · ".join(f"[график {number}]({url})" for number, url in enumerate(candidate.chart_links, start=1))
    if candidate.invalidation_distance_pct < 0:
        invalidation_distance = (
            f"уровень пробит на {abs(candidate.invalidation_distance_pct):.2f}% "
            f"({candidate.invalidation_atr_multiple:.2f} типичного 1h диапазона)"
        )
    else:
        invalidation_distance = (
            f"{candidate.invalidation_distance_pct:.2f}% "
            f"({candidate.invalidation_atr_multiple:.2f} типичного 1h диапазона)"
        )
    return [
        f"### {index}. {candidate.symbol} — Рейтинг Long {candidate.long_score}/100, In Play {candidate.in_play_score}/100, {candidate.stage}",
        "",
        f"- Контракт: `{candidate.exchange}:{candidate.contract}`",
        f"- Источники данных: {', '.join(candidate.sources)}",
        f"- Оценки: In Play {candidate.in_play_score}/100; Long {candidate.long_score}/100; Confidence {candidate.confidence_score}/100",
        f"- 24h / 72h: {metrics.return_24h_pct:+.2f}% / {metrics.return_72h_pct:+.2f}%",
        f"- Relative volume: {metrics.relative_volume:.2f}x; quote volume: ${metrics.quote_volume_24h:,.0f}",
        f"- Trades RV 15m/1h/4h: {_optional_ratio(metrics.relative_trades_15m)} / {_optional_ratio(metrics.relative_trades_1h)} / {_optional_ratio(metrics.relative_trades_4h)}",
        f"- Volatility RV 1h: {metrics.relative_volatility_1h:.2f}x; Taker buy 1h: {_optional_share(metrics.taker_buy_share_1h)}",
        f"- Баланс после импульса: {'удержан' if metrics.post_impulse_balance else 'не подтверждён'}",
        f"- Катализатор: {candidate.catalyst.status}; событие: {candidate.catalyst.event or 'не указано'}",
        f"- Источник катализатора: {candidate.catalyst.url or 'не найдено'}; публикация: {candidate.catalyst.published_at or 'н/д'}; событие: {candidate.catalyst.event_at or 'н/д'}",
        f"- Свежесть/тайминг: {candidate.catalyst.freshness}; {candidate.catalyst.timing_match}",
        f"- Funding: {metrics.funding * 100:.4f}%; Spread: {metrics.spread_pct:.3f}%",
        f"- Режим BTC: {metrics.btc_regime}",
        f"- Структура 15m/1h/4h/1D: {evidence}",
        f"- Уровень отмены: {candidate.invalidation_level:.8g} (`{candidate.invalidation_method}`)",
        f"- Дистанция до отмены: {invalidation_distance}",
        f"- Риски: {risks}",
        f"- {links}",
        "",
    ]


def _compact_rows(candidates: tuple[CandidateResult, ...]) -> list[str]:
    if not candidates:
        return ["- Нет."]
    return [
        f"- **{item.symbol}** — {item.score}/100, {item.stage}; причины: {_compact_reason(item)}"
        for item in candidates
    ]


def _compact_reason(item: CandidateResult) -> str:
    reasons = list(item.exclusion_reasons)
    if item.stage == "перегрев":
        reasons.insert(0, "параболический перегрев")
    reasons.extend(reason for reason in item.risks if reason not in reasons)
    return ", ".join(reasons) if reasons else "недостаточный рейтинг"


def _summary_table(candidates: tuple[CandidateResult, ...]) -> list[str]:
    header = [
        "| Монета | Стадия | In Play | Long | Confidence | 24h | Trades RV | Vol RV | 1D: 7d | Корр. BTC | к BTC 7d |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    if not candidates:
        return [*header, "| — | Валидных кандидатов нет | — | — | — | — | — | — | — | — | — |"]
    rows = []
    for item in candidates:
        metrics = item.metrics
        rows.append(
            f"| **{item.symbol}** | {item.stage} | {item.in_play_score}/100 | "
            f"{item.long_score}/100 | {item.confidence_score}/100 | "
            f"{metrics.return_24h_pct:+.2f}% | {_optional_ratio(metrics.relative_trades_1h)} | "
            f"{metrics.relative_volatility_1h:.2f}x | {_optional_pct(metrics.return_7d_1d_pct)} | "
            f"{_correlation_text(metrics.btc_correlation_30d)} | "
            f"{_optional_pct(metrics.btc_relative_strength_7d_pct)} |"
        )
    return [*header, *rows]


def _optional_pct(value: float | None) -> str:
    return f"{value:+.2f}%" if value is not None else "н/д"


def _optional_ratio(value: float | None) -> str:
    return f"{value:.2f}x" if value is not None else "н/д"


def _optional_share(value: float | None) -> str:
    return f"{value * 100:.1f}%" if value is not None else "н/д"


def _correlation_text(value: float | None) -> str:
    if value is None:
        return "н/д"
    magnitude = abs(value)
    if magnitude >= 0.7:
        label = "высокая" if value > 0 else "обратная"
    elif magnitude >= 0.3:
        label = "умеренная +" if value > 0 else "умеренная −"
    else:
        label = "низкая"
    return f"{value:+.2f} ({label})"
