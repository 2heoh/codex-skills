import unittest

from pump_finder.models import Catalyst
from pump_finder.news import enrich_catalysts
from pump_finder.pipeline import run_scan
from test_pipeline import FixtureAdapter
from test_scoring import orderly_series


class NewsEnrichmentTests(unittest.TestCase):
    def test_structured_catalyst_does_not_change_numeric_scores(self):
        series = orderly_series()
        report = run_scan(
            ["CYS"], [FixtureAdapter({"CYS": series})],
            now_ms=series.snapshot.observed_at,
        )
        before = report.candidates[0]
        catalyst = Catalyst(
            status="подтверждён, текущий",
            event="Official release",
            url="https://example.test/release",
            published_at="2026-08-22T08:00:00Z",
            event_at="2026-08-22T08:00:00Z",
            freshness="текущий",
            timing_match="до начала ускорения",
        )

        enriched = enrich_catalysts(report, {"CYS": catalyst})
        after = enriched.candidates[0]

        self.assertEqual(catalyst, after.catalyst)
        self.assertEqual(before.in_play_score, after.in_play_score)
        self.assertEqual(before.long_score, after.long_score)
        self.assertEqual(before.confidence_score, after.confidence_score)


if __name__ == "__main__":
    unittest.main()
