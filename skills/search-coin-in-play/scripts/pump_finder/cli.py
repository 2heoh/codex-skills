from __future__ import annotations

import argparse
import time
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from .exchanges import BinanceAdapter
from .pipeline import discover_symbols, run_scan
from .render import render_markdown, report_to_json


def main(argv: Sequence[str] | None = None, adapters=None, now_ms: int | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find early perpetual-futures pump structures")
    parser.add_argument("--symbols", help="Comma-separated base symbols, for example CYS,TUT")
    parser.add_argument("--discover-limit", type=_positive_int, default=40)
    parser.add_argument("--top", type=_top_count, default=5)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    selected_adapters = list(adapters) if adapters is not None else [BinanceAdapter()]
    discovery_errors: tuple[str, ...] = ()
    if args.symbols:
        symbols = tuple(part.strip() for part in args.symbols.split(",") if part.strip())
    else:
        symbols, discovery_errors, _ = discover_symbols(selected_adapters, limit=args.discover_limit)
    observed_at = now_ms if now_ms is not None else int(time.time() * 1000)
    report = run_scan(
        symbols, selected_adapters, now_ms=observed_at, top=args.top,
    )
    if discovery_errors:
        report = replace(
            report,
            source_errors=tuple(dict.fromkeys((*discovery_errors, *report.source_errors))),
            total_source_failure=report.total_source_failure or not symbols,
        )
    output = report_to_json(report) if args.as_json else render_markdown(report)
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    return 2 if report.total_source_failure else 0


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def _top_count(value: str) -> int:
    parsed = int(value)
    if not 1 <= parsed <= 5:
        raise argparse.ArgumentTypeError("top must be between 1 and 5")
    return parsed
