"""Entry point: `collect` watches Docker and records resource use. Nothing else: analysis lives in DataViewer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="datacollector", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect", help="watch Docker and record resource use (runs until stopped)")
    collect.add_argument("--output", type=Path, default=Path("/data/resources.jsonl"))
    args = parser.parse_args()

    if args.command == "collect":
        from .watcher import Collector  # imported lazily: needs the Docker socket
        try:
            Collector(args.output).run()
        except KeyboardInterrupt:
            pass
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
