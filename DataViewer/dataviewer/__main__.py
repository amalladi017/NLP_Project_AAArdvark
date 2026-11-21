"""Entry point: `text` prints the collector summary, `report` builds metrics.db.

The GUI (`run_viewer.py gui`) runs natively on the host instead of in this
container, so there is no `gui` subcommand here.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="dataviewer", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    text = sub.add_parser("text")
    text.add_argument("--data", type=Path, default=Path("/data/resources.jsonl"))
    report = sub.add_parser("report", help="join results, resources and complexity into metrics.db")
    report.add_argument("--run-dir", type=Path, required=True,
                        help="an evaluation run directory containing results.jsonl")
    report.add_argument("--resources", type=Path, default=Path("/data/resources.jsonl"))
    report.add_argument("--baseline", help="model alias to compare against "
                        "(default: the first model whose variant is 'baseline')")
    args = parser.parse_args()

    if args.command == "text":
        from .viewer import text_summary
        print(text_summary(args.data))
    else:
        from .report import write_report  # imported lazily: needs bigopy
        if not (args.run_dir / "results.jsonl").is_file():
            print(f"no results.jsonl in {args.run_dir}", file=sys.stderr)
            return 1
        print(f"wrote {write_report(args.run_dir, args.resources, args.baseline)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
