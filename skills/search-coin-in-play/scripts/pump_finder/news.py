from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from .models import CandidateResult, Catalyst, ScanReport


def enrich_catalysts(
    report: ScanReport,
    catalysts: Mapping[str, Catalyst],
) -> ScanReport:
    """Attach verified news context without changing any quantitative score."""

    normalized = {symbol.strip().upper(): catalyst for symbol, catalyst in catalysts.items()}

    def enrich(candidate: CandidateResult) -> CandidateResult:
        catalyst = normalized.get(candidate.symbol.upper())
        return replace(candidate, catalyst=catalyst) if catalyst is not None else candidate

    return replace(
        report,
        candidates=tuple(enrich(item) for item in report.candidates),
        overheated=tuple(enrich(item) for item in report.overheated),
        borderline=tuple(enrich(item) for item in report.borderline),
    )
