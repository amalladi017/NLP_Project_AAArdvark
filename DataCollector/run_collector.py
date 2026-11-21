"""Host-side wrapper for the DataCollector container (standard library only).

    uv run run_collector.py build
    uv run run_collector.py start [--gpu]      # leave running during an evaluation
    uv run run_collector.py status
    uv run run_collector.py stop
    uv run run_collector.py export [--output resources.jsonl]   # copy the data out of the volume
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "aardvark-data-collector:latest"
NAME = "aardvark-data-collector"
VOLUME = "aardvark-collector-data"  # persists across stop/start; `docker volume rm` deletes it
SOCKET = "/var/run/docker.sock"
HARDENING = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--network", "none", "--pids-limit", "128", "--memory", "512m"]


def docker(*args: str, check: bool = True) -> int:
    result = subprocess.run(["docker", *args])
    if check and result.returncode:
        raise SystemExit(result.returncode)
    return result.returncode


def build() -> None:
    docker("build", "--tag", IMAGE, str(HERE))


def start(gpu: bool) -> None:
    docker("rm", "--force", NAME, check=False)  # replace a stale collector
    command = ["run", "--detach", "--name", NAME, *HARDENING,
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
               "--mount", f"type=volume,source={VOLUME},target=/data",
               "--mount", f"type=bind,source={SOCKET},target={SOCKET}"]
    if gpu:
        # nvidia-smi inside the container is how GPU use is sampled.
        command += ["--gpus", "all", "--env", "NVIDIA_DRIVER_CAPABILITIES=utility"]
    docker(*command, IMAGE)
    print(f"Collector running. Records append to /resources.jsonl in volume {VOLUME}")


def export(output: Path) -> None:
    """Copy resources.jsonl out of the volume (the image has `cat`; no shell needed)."""
    with output.open("wb") as stream:
        code = subprocess.run(["docker", "run", "--rm", *HARDENING, "--mount",
                               f"type=volume,source={VOLUME},target=/data,readonly",
                               "--entrypoint", "cat", IMAGE, "/data/resources.jsonl"],
                              stdout=stream).returncode
    if code:
        raise SystemExit("no data yet (has the collector recorded anything?)")
    print(f"Wrote {output.resolve()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    start_parser = sub.add_parser("start")
    start_parser.add_argument("--gpu", action="store_true", help="expose the NVIDIA GPU for GPU sampling")
    sub.add_parser("status")
    sub.add_parser("stop")
    export_parser = sub.add_parser("export")
    export_parser.add_argument("--output", type=Path, default=Path("resources.jsonl"))
    args = parser.parse_args()
    if args.command == "build":
        build()
    elif args.command == "start":
        start(args.gpu)
    elif args.command == "status":
        docker("logs", "--tail", "20", NAME)
    elif args.command == "stop":
        docker("stop", NAME)
        docker("rm", NAME, check=False)
    elif args.command == "export":
        export(args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
