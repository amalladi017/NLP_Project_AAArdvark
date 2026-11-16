"""Run one local GGUF model entirely in an isolated Docker network."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WORKER_IMAGE = "aardvark-local-worker:latest"
WORKER_DOCKERFILE = Path(__file__).with_name("Dockerfile")
SERVER_IMAGE = "ghcr.io/ggml-org/llama.cpp@sha256:89fe93c2ef53ea2d09ca9f53db8878a8f57bb6b143eb63c76a9c218fb583b392"
SOURCE_LABEL = "org.aardvark.worker-source-sha256"
# Placeholder LLM for pipeline/resource testing on machines that cannot run a
# real model: same container role and network as llama.cpp, random-word replies.
MOCK_IMAGE = "aardvark-mock-model:latest"
MOCK_DIR = Path(__file__).with_name("mock_model")
MOCK_LABEL = "org.aardvark.mock-source-sha256"
MOCK_CHECKPOINT = "mock-random-strings-v1"


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["docker", *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if check and result.returncode:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result


def file_sha256(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def worker_source_sha256() -> str:
    paths = [WORKER_DOCKERFILE, Path(__file__).with_name("worker.py")]
    paths.extend(sorted((ROOT / "LLM inference" / "aardvark_inference").glob("*.py")))
    value = hashlib.sha256()
    for path in paths:
        value.update(path.name.encode("utf-8"))
        value.update(path.read_bytes())
    return value.hexdigest()


def mock_source_sha256() -> str:
    value = hashlib.sha256()
    for path in sorted(MOCK_DIR.glob("*")):
        value.update(path.name.encode("utf-8"))
        value.update(path.read_bytes())
    return value.hexdigest()


def prepare(server_image: str, mock_only: bool = False) -> None:
    if not mock_only:
        docker("pull", server_image)
    docker("build", "--tag", MOCK_IMAGE, "--label", MOCK_LABEL + "=" + mock_source_sha256(),
           str(MOCK_DIR))
    docker("build", "--tag", WORKER_IMAGE,
           "--label", SOURCE_LABEL + "=" + worker_source_sha256(),
           "--file", str(WORKER_DOCKERFILE), str(ROOT))
    print(f"Prepared {WORKER_IMAGE} and {MOCK_IMAGE}"
          + ("" if mock_only else f" and {server_image}"))


def server_command(args: argparse.Namespace, server: str, network: str,
                   checkpoint: Path | None) -> list[str]:
    mock = getattr(args, "mock_model", False)
    command = [
        "run", "--detach", "--rm", "--name", server,
        "--network", network, "--network-alias", "aardvark-model",
    ]
    if not mock:
        command += ["--mount", f"type=bind,source={checkpoint},target=/models/checkpoint.gguf,readonly"]
    command += [
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "256", "--memory", args.model_memory,
        "--cpus", str(args.model_cpus),
    ]
    if mock:
        return command + [MOCK_IMAGE, "--host", "0.0.0.0", "--port", "8080",
                          "--seed", str(args.seed)]
    if args.accelerator == "cuda":
        command += ["--gpus", args.gpu_devices]
    command += [
        args.server_image, "--model", "/models/checkpoint.gguf",
        "--host", "0.0.0.0", "--port", "8080",
        "--ctx-size", str(args.context_size), "--threads", str(args.threads),
        "--n-gpu-layers", str(args.gpu_layers if args.accelerator == "cuda" else 0),
    ]
    return command


def require_cuda_devices(devices: str) -> None:
    probe = docker("run", "--rm", "--gpus", devices, "--network", "none",
                   "--entrypoint", "python3", WORKER_IMAGE, "-c", "print('ok')",
                   check=False)
    if probe.returncode:
        raise RuntimeError("Docker cannot expose an NVIDIA GPU: "
                           + probe.stderr.strip()[-1200:])


def run(args: argparse.Namespace) -> int:
    problem = args.input.resolve()
    output = args.output.resolve()
    if args.mock_model:
        if args.accelerator == "cuda":
            raise ValueError("the mock model does not use the GPU")
        checkpoint, args.sha256, args.server_image = None, MOCK_CHECKPOINT, MOCK_IMAGE
    else:
        if not args.model_file or not args.sha256:
            raise ValueError("--model-file and --sha256 are required unless --mock-model is set")
        checkpoint = args.model_file.resolve()
        if not checkpoint.is_file():
            raise FileNotFoundError("model checkpoint must exist")
        if file_sha256(checkpoint) != args.sha256.lower():
            raise ValueError("model checkpoint SHA-256 does not match configuration")
    if not problem.is_file():
        raise FileNotFoundError("problem JSON must exist")
    if output.exists() or output == problem:
        raise ValueError("output must be a new path distinct from the problem")
    if args.accelerator == "cuda" and (args.gpu_layers <= 0 or not args.gpu_devices):
        raise ValueError("CUDA requires positive --gpu-layers and --gpu-devices")
    docker("image", "inspect", WORKER_IMAGE)
    image_info = json.loads(docker("image", "inspect", WORKER_IMAGE).stdout)[0]
    built_from = (image_info.get("Config", {}).get("Labels") or {}).get(SOURCE_LABEL)
    if built_from != worker_source_sha256():
        raise ValueError("local worker image is stale; run run_local.py prepare")
    if args.accelerator == "cuda":
        require_cuda_devices(args.gpu_devices)
    docker("image", "inspect", args.server_image)
    if args.mock_model:
        mock_info = json.loads(docker("image", "inspect", MOCK_IMAGE).stdout)[0]
        mock_label = (mock_info.get("Config", {}).get("Labels") or {}).get(MOCK_LABEL)
        if mock_label != mock_source_sha256():
            raise ValueError("mock model image is stale; run run_local.py prepare")
    output.parent.mkdir(parents=True, exist_ok=True)

    suffix = uuid.uuid4().hex[:12]
    network = "aardvark-local-" + suffix
    server = "aardvark-model-" + suffix
    docker("network", "create", "--internal", network)
    try:
        docker(*server_command(args, server, network, checkpoint))
        command = [
            "run", "--rm", "--network", network,
            "--mount", f"type=bind,source={problem},target=/input/problem.json,readonly",
            "--mount", f"type=bind,source={output.parent},target=/output",
            "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "128", "--memory", "512m", "--cpus", "1",
            WORKER_IMAGE,
            "--input", "/input/problem.json", "--output", "/output/" + output.name,
            "--model", args.model, "--variant", args.variant,
            "--checkpoint", args.sha256.lower(),
            "--max-tokens", str(args.max_tokens),
            "--temperature", str(args.temperature), "--seed", str(args.seed),
            "--timeout-seconds", str(args.timeout_seconds),
        ]
        worker = docker(*command, check=False)
        if worker.stdout:
            print(worker.stdout, end="")
        if worker.stderr:
            print(worker.stderr, file=sys.stderr, end="")
        if worker.returncode:
            print(docker("logs", server, check=False).stderr[-3000:], file=sys.stderr)
        return worker.returncode
    finally:
        docker("rm", "--force", server, check=False)
        docker("network", "rm", network, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare", help="pull the model-server image and build the worker")
    prep.add_argument("--server-image", default=SERVER_IMAGE)
    prep.add_argument("--mock-only", action="store_true",
                      help="skip pulling the llama.cpp image (only build the worker and mock model)")
    launch = sub.add_parser("run", help="generate one answer inside Docker")
    launch.add_argument("--input", type=Path, required=True)
    launch.add_argument("--output", type=Path, required=True)
    launch.add_argument("--model-file", type=Path)
    launch.add_argument("--sha256")
    launch.add_argument("--mock-model", action="store_true",
                        help="use the placeholder random-text server instead of a GGUF model")
    launch.add_argument("--server-image", default=SERVER_IMAGE)
    launch.add_argument("--model", required=True)
    launch.add_argument("--variant", default="baseline")
    launch.add_argument("--max-tokens", type=int, default=1024)
    launch.add_argument("--temperature", type=float, default=0.0)
    launch.add_argument("--seed", type=int, default=42)
    launch.add_argument("--timeout-seconds", type=float, default=300)
    launch.add_argument("--context-size", type=int, default=4096)
    launch.add_argument("--threads", type=int, default=2)
    launch.add_argument("--model-memory", default="2g")
    launch.add_argument("--model-cpus", type=float, default=2.0)
    launch.add_argument("--accelerator", choices=("cpu", "cuda"), default="cpu")
    launch.add_argument("--gpu-devices", default="all")
    launch.add_argument("--gpu-layers", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.server_image, args.mock_only)
            return 0
        return run(args)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"local inference: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
