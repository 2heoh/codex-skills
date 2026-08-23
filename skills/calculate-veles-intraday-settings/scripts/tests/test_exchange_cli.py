import json
import subprocess
import sys
from pathlib import Path
from unittest import TestCase


class CliTests(TestCase):
    def run_fixture(self, format_name):
        scripts_root = Path(__file__).resolve().parents[1]
        command = [
            sys.executable,
            str(scripts_root / "analyze_veles_symbol.py"),
            "POLUSDT",
            "--fixture",
            str(Path(__file__).parent / "fixtures" / "polusdt_bundle.json"),
            "--deposit",
            "100",
            "--format",
            format_name,
        ]
        return subprocess.run(command, check=False, capture_output=True, text=True)

    def test_fixture_markdown_contains_required_tables(self):
        result = self.run_fixture("markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("## Паспорт анализа", result.stdout)
        self.assertIn("## Сводная таблица Veles", result.stdout)
        self.assertIn("## Матрица остановки", result.stdout)
        self.assertIn("100.00 USDT", result.stdout)
        self.assertIn("Плечо | н/д", result.stdout)

    def test_json_is_machine_readable(self):
        result = self.run_fixture("json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["verdict"], "RUN")
        self.assertEqual(payload["direction"], "long")
        self.assertIn("btc", payload)
        self.assertIsNotNone(payload["grid"])
        self.assertGreaterEqual(len(payload["grid"]["orders"]), 3)
        self.assertLessEqual(len(payload["grid"]["orders"]), 8)
        self.assertTrue(payload["entry_signals"])
        self.assertTrue(payload["take_profits"])
        self.assertTrue(payload["stop_matrix"])
        self.assertTrue(
            any(rule["kind"] == "hard_price" for rule in payload["stop_matrix"])
        )
        invalidation = payload["metrics"]["invalidation_price"]
        self.assertTrue(
            all(order["price"] > invalidation for order in payload["grid"]["orders"])
        )

    def test_fixture_timeframes_share_terminal_close(self):
        fixture = Path(__file__).parent / "fixtures" / "polusdt_bundle.json"
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        tick_size = payload["rules"]["tick_size"]

        asset_closes = [rows[-1]["close"] for rows in payload["candles"].values()]
        btc_closes = [rows[-1]["close"] for rows in payload["btc_candles"].values()]

        self.assertLessEqual(max(asset_closes) - min(asset_closes), tick_size * 1e-6)
        self.assertLessEqual(
            max(btc_closes) - min(btc_closes), max(btc_closes) * 1e-12
        )
