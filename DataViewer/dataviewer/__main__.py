"""Entry point: `serve` runs the summary page, `text` prints it, `report` builds metrics.db."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="dataviewer", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "text"):
        p = sub.add_parser(name)
        p.add_argument("--data", type=Path, default=Path("/data/resources.jsonl"))
    sub.choices["serve"].add_argument("--port", type=int, default=8765)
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
    elif args.command == "serve":
        from .viewer import serve
        try:
            serve(args.data, args.port)
        except KeyboardInterrupt:
            pass
    else:
        from .report import write_report  # imported lazily: needs bigopy
        if not (args.run_dir / "results.jsonl").is_file():
            print(f"no results.jsonl in {args.run_dir}", file=sys.stderr)
            return 1
        print(f"wrote {write_report(args.run_dir, args.resources, args.baseline)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
