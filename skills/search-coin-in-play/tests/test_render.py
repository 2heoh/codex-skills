import json
import unittest

from pump_finder.pipeline import run_scan
from pump_finder.render import render_markdown, report_to_json
from test_pipeline import FixtureAdapter
from test_scoring import orderly_series
from test_scoring import HOUR_MS, candles
from dataclasses import replace


class ReportRenderingTests(unittest.TestCase):
    def test_markdown_contains_required_evidence_and_sections(self):
        series = orderly_series()
        report = run_scan(["CYS"], [FixtureAdapter({"CYS": series})], now_ms=series.snapshot.observed_at)

        text = render_markdown(report)

        for required in (
            "Монеты в игре — Binance Futures",
            "Время снимка",
            "Проверено контрактов",
            "Рейтинг",
            "24h / 72h",
            "Relative volume",
            "Funding",
            "Spread",
            "Уровень отмены",
            "Перегретые — не догонять",
            "Пограничные кандидаты",
            "Ограничения данных",
            "Trades RV",
            "Volatility RV",
            "Taker buy",
            "Баланс после импульса",
            "Катализатор",
        ):
            with self.subTest(required=required):
                self.assertIn(required, text)
        self.assertIn("$50,000,000", text)
        self.assertIn("0.0200%", text)
        self.assertIn("Источники данных", text)
        self.assertIn("15m:", text)
        self.assertIn("1h:", text)
        self.assertIn("4h:", text)
        self.assertIn("1D:", text)
        self.assertIn("## Сводная таблица", text)
        self.assertIn("Корр. BTC", text)
        self.assertIn("к BTC 7d", text)
        self.assertIn("In Play", text)
        self.assertIn("Long", text)
        self.assertIn("Confidence", text)
        self.assertIn("Режим BTC", text)
        self.assertIn("Дистанция до отмены", text)
        self.assertIn("In Play — активность", text)
        self.assertIn("Confidence — полнота данных", text)
        self.assertIn("Режим анализа: только публичный Binance Futures API", text)

    def test_json_contains_exact_contract_and_numeric_metrics(self):
        series = orderly_series()
        report = run_scan(["CYS"], [FixtureAdapter({"CYS": series})], now_ms=series.snapshot.observed_at)

        payload = json.loads(report_to_json(report))

        self.assertEqual("CYSUSDT", payload["candidates"][0]["contract"])
        self.assertIsInstance(payload["candidates"][0]["metrics"]["relative_volume"], float)
        self.assertEqual(50_000_000.0, payload["candidates"][0]["metrics"]["quote_volume_24h"])
        self.assertEqual(0.0002, payload["candidates"][0]["metrics"]["funding"])
        self.assertIn("relative_trades_1h", payload["candidates"][0]["metrics"])
        self.assertIn("relative_volatility_1h", payload["candidates"][0]["metrics"])
        self.assertIn("post_impulse_balance", payload["candidates"][0]["metrics"])
        self.assertEqual("не проверено", payload["candidates"][0]["catalyst"]["status"])
        self.assertIn("event", payload["candidates"][0]["catalyst"])
        self.assertIn("url", payload["candidates"][0]["catalyst"])
        self.assertEqual(1, payload["checked_contracts"])
        self.assertEqual(1, payload["evaluated_contracts"])

    def test_overheated_section_names_overheating_as_reason(self):
        series = orderly_series(funding=0.0006)
        hot = replace(
            series,
            snapshot=replace(series.snapshot, symbol="HOT", contract="HOTUSDT"),
            candles_1h=candles(
                73, HOUR_MS, hourly_step=0.02, end_ms=series.candles_1h[-1].open_time,
            ),
        )
        report = run_scan(["HOT"], [FixtureAdapter({"HOT": hot})], now_ms=hot.snapshot.observed_at)

        text = render_markdown(report)

        self.assertIn("HOT", text)
        self.assertIn("параболический перегрев", text)


if __name__ == "__main__":
    unittest.main()
