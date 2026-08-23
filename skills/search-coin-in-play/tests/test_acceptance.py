import unittest
from pathlib import Path

from pump_finder.models import CandidateSeries
from pump_finder.scoring import evaluate_candidate


FIXTURES = Path(__file__).parent / "fixtures"


class HistoricalAcceptanceTests(unittest.TestCase):
    def test_cys_from_august_four_is_a_valid_early_pump(self):
        series = CandidateSeries.from_fixture(FIXTURES / "cys_early.json")

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertGreaterEqual(result.score, 70)
        self.assertEqual("здоровое продолжение", result.stage)
        self.assertFalse(result.excluded)

    def test_one_candle_dump_fixture_is_rejected(self):
        series = CandidateSeries.from_fixture(FIXTURES / "one_candle_dump.json")

        result = evaluate_candidate(series, now_ms=series.snapshot.observed_at)

        self.assertTrue(result.excluded)
        self.assertIn("one_candle_impulse", result.exclusion_reasons)


if __name__ == "__main__":
    unittest.main()
