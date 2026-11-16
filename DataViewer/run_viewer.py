"""Host-side wrapper for the DataViewer container (standard library only).

    uv run run_viewer.py build
    uv run run_viewer.py start      # summary page at http://localhost:8765
    uv run run_viewer.py stop
    uv run run_viewer.py text       # same summary printed here; needs no published port
    uv run run_viewer.py report --run-dir "../LLM evaluation/runs/<id>" [--baseline gemini38]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "aardvark-data-viewer:latest"
NAME = "aardvark-data-viewer"
VOLUME = "aardvark-collector-data"  # written by the DataCollector; mounted read-only here
PORT = 8765
HARDENING = ["--user", "nobody", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--pids-limit", "64", "--memory", "128m"]
DATA = ["--mount", f"type=volume,source={VOLUME},target=/data,readonly"]


def docker(*args: str, check: bool = True) -> int:
    result = subprocess.run(["docker", *args])
    if check and result.returncode:
        raise SystemExit(result.returncode)
    return result.returncode


def report(run_dir: Path, baseline: str | None) -> None:
    """Write <run_dir>/metrics/metrics.db. Needs a writable mount, hence root (everything else still dropped)."""
    run_dir = run_dir.resolve()
    hardening = [a for a in HARDENING if a not in ("--user", "nobody")]
    command = ["run", "--rm", *hardening, "--network", "none",
               "--mount", f"type=bind,source={run_dir},target=/run-data", *DATA,
               IMAGE, "report", "--run-dir", "/run-data"]
    if baseline:
        command += ["--baseline", baseline]
    docker(*command)
    print(f"Database is {run_dir / 'metrics' / 'metrics.db'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["build", "start", "stop", "text", "report"])
    parser.add_argument("--run-dir", type=Path, help="report: evaluation run directory with results.jsonl")
    parser.add_argument("--baseline", help="report: model alias to compare against")
    args = parser.parse_args()
    command = args.command
    if command == "build":
        docker("build", "--tag", IMAGE, str(HERE))
    elif command == "start":
        docker("rm", "--force", NAME, check=False)  # replace a stale viewer
        docker("run", "--detach", "--name", NAME, *HARDENING, *DATA,
               "--publish", f"127.0.0.1:{PORT}:{PORT}", IMAGE, "serve", "--port", str(PORT))
        print(f"Viewer running at http://localhost:{PORT}")
    elif command == "stop":
        docker("rm", "--force", NAME, check=False)
    elif command == "report":
        if not args.run_dir:
            parser.error("report needs --run-dir")
        report(args.run_dir, args.baseline)
    else:
        docker("run", "--rm", *HARDENING, "--network", "none", *DATA, IMAGE, "text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
