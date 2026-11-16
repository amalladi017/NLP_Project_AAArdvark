"""Summarise one mock experiment for experiment.sh / experiment.ps1 (stdlib only).

    python mock_summary.py --report-dir DIR [--resources FILE]

Exit code 0 means the PIPELINE ran end to end (the fake model answered and the
grader judged it). A wrong or unparseable answer is still a successful run, so
the status line can say "failed" while the exit code is 0. Exit 3 means part of
the pipeline itself broke.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--resources", type=Path)
    args = parser.parse_args()

    reports = sorted(args.report_dir.glob("*.combined.json"))
    if not reports:
        print("  no combined report was written")
        return 3
    report = json.loads(reports[-1].read_text(encoding="utf-8"))
    inference = report.get("inference") or {}
    generation = inference.get("generation") or {}
    summary = report.get("agent_summary") or {}
    print(f"  outcome      {report.get('status')}"
          + (f" ({summary['reason']})" if summary.get("reason") else ""))
    print(f"  fake model   {str(generation.get('raw_response', ''))[:60]!r}")
    print(f"  tokens       {generation.get('input_tokens')} in / {generation.get('output_tokens')} out")
    print(f"  generation   {generation.get('latency_seconds')} s")

    if args.resources and args.resources.is_file():
        lines = [line for line in args.resources.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            row = json.loads(lines[-1])
            print(f"  model cpu    {row.get('cpu_seconds')} s CPU, peak {row.get('peak_ram_mb')} MB RAM, "
                  f"peak {row.get('peak_cpu_percent')}% of one core")
            print(f"  paired with  {row.get('problem_dir')} / {row.get('model_alias')}")
        else:
            print("  model cpu    collector recorded nothing")
    print(f"  report       {reports[-1]}")

    completed = inference.get("status") == "completed" and report.get("agent_summary") is not None
    return 0 if completed else 3


if __name__ == "__main__":
    sys.exit(main())
