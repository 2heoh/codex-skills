import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pump_finder.cli import main
from test_pipeline import DataFailAdapter, FailingAdapter, FixtureAdapter
from test_scoring import orderly_series


class DiscoveringFixtureAdapter(FixtureAdapter):
    def active_symbols(self, limit):
        return tuple(symbol for symbol in self.series_by_symbol if symbol != "BTC")[:limit]


class RelativeDiscoveryFailAdapter(FixtureAdapter):
    def active_symbols(self, limit):
        raise RuntimeError("all relative-activity pre-scans failed")


class CliTests(unittest.TestCase):
    def test_full_relative_discovery_failure_returns_nonzero(self):
        series = orderly_series()
        adapter = RelativeDiscoveryFailAdapter({"CYS": series}, name="binance")

        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = main([], adapters=[adapter], now_ms=series.snapshot.observed_at)

        self.assertNotEqual(0, exit_code)

    def test_default_discovery_uses_only_binance_market_data(self):
        cys = orderly_series()
        btc = replace(
            orderly_series(),
            snapshot=replace(
                orderly_series().snapshot,
                symbol="BTC",
                contract="BTCUSDT",
            ),
        )
        binance = DiscoveringFixtureAdapter({"CYS": cys, "BTC": btc}, name="binance")
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "report.json"
            with patch("pump_finder.cli.BinanceAdapter", return_value=binance):
                exit_code = main(
                    ["--discover-limit", "5", "--json", "--output", str(output)],
                    now_ms=cys.snapshot.observed_at,
                )

            report = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(0, exit_code)
        self.assertEqual(["binance"], report["sources_checked"])
        self.assertEqual([], report["source_errors"])
        self.assertEqual("CYS", report["candidates"][0]["symbol"])

    def test_default_scan_uses_only_binance_market_data(self):
        cys = orderly_series()
        btc = replace(
            orderly_series(),
            snapshot=replace(
                orderly_series().snapshot,
                symbol="BTC",
                contract="BTCUSDT",
            ),
        )
        binance = FixtureAdapter({"CYS": cys, "BTC": btc}, name="binance")
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "report.json"
            with patch("pump_finder.cli.BinanceAdapter", return_value=binance):
                exit_code = main(
                    ["--symbols", "CYS", "--json", "--output", str(output)],
                    now_ms=cys.snapshot.observed_at,
                )

            report = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(0, exit_code)
        self.assertEqual(["binance"], report["sources_checked"])
        self.assertEqual([], report["source_errors"])
        self.assertEqual("binance", report["candidates"][0]["exchange"])

    def test_explicit_symbols_write_markdown_report(self):
        series = orderly_series()
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "report.md"
            exit_code = main(
                ["--symbols", "CYS", "--output", str(output)],
                adapters=[FixtureAdapter({"CYS": series})],
                now_ms=series.snapshot.observed_at,
            )

            self.assertEqual(0, exit_code)
            self.assertIn("CYS", output.read_text(encoding="utf-8"))

    def test_top_above_five_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--symbols", "CYS", "--top", "6"], adapters=[])

    def test_total_exchange_failure_returns_nonzero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = main(["--symbols", "CYS"], adapters=[FailingAdapter()], now_ms=orderly_series().snapshot.observed_at)

        self.assertNotEqual(0, exit_code)

    def test_valid_empty_scan_returns_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = main(["--symbols", "MISSING"], adapters=[FixtureAdapter({})], now_ms=orderly_series().snapshot.observed_at)

        self.assertEqual(0, exit_code)

    def test_catalog_success_but_all_candle_requests_fail_returns_nonzero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = main(
                ["--symbols", "CYS"], adapters=[DataFailAdapter()],
                now_ms=orderly_series().snapshot.observed_at,
            )

        self.assertNotEqual(0, exit_code)


if __name__ == "__main__":
    unittest.main()
