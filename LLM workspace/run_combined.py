"""Generate one answer with aardvark_inference, then check it in the MCP sandbox.

Examples:
  python run_combined.py --problem "../LLM inference/examples/two_sum_problem.json" --backend mock
  python run_combined.py --problem "../LLM inference/examples/two_sum_problem.json" --backend gemini
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


HERE = Path(__file__).resolve().parent
INFERENCE_DIR = HERE.parent / "LLM inference"
RESULTS_DIR = HERE / "combined-results"


def display(value: str, *, error: bool = False) -> None:
    """Write UTF-8 output even when the Windows console uses a legacy code page."""
    stream = sys.stderr if error else sys.stdout
    stream.buffer.write(value.encode("utf-8", errors="replace"))
    stream.flush()


def agent_summary(output: str) -> dict | None:
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", output):
        try:
            value, _ = decoder.raw_decode(output[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "submitted" in value and "trace" in value:
            return value
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--problem", required=True, type=Path)
    parser.add_argument("--backend", choices=("mock", "gemini", "local", "local-docker"), default="mock")
    parser.add_argument("--model")
    parser.add_argument("--variant", default="baseline")
    parser.add_argument("--checkpoint", default="unspecified")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model-file", type=Path, help="GGUF checkpoint for local-docker")
    parser.add_argument("--model-sha256", help="expected GGUF SHA-256")
    parser.add_argument("--mock-model", action="store_true",
                        help="local-docker with the placeholder random-text server (no checkpoint)")
    parser.add_argument("--server-image", default="ghcr.io/ggml-org/llama.cpp@sha256:89fe93c2ef53ea2d09ca9f53db8878a8f57bb6b143eb63c76a9c218fb583b392")
    parser.add_argument("--context-size", type=int, default=4096)
    parser.add_argument("--model-memory", default="2g")
    parser.add_argument("--model-cpus", type=float, default=2.0)
    parser.add_argument("--accelerator", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--gpu-devices", default="all")
    parser.add_argument("--gpu-layers", type=int, default=0)
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--sampling", choices=("auto", "model-default"), default="auto")
    parser.add_argument("--tests", type=Path,
                        help="JSON list of grading cases kept separate from the model prompt")
    parser.add_argument("--keep-cluster", action="store_true", default=False,
                        help="keep the Docker cluster up across questions")
    parser.add_argument("--output-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()
    model = args.model or {
        "mock": "mock",
        "gemini": "gemini-3.8-flash",
        "local": "local-coding-model",
        "local-docker": "local-coding-model",
    }[args.backend]

    problem = args.problem.resolve()
    if not problem.is_file():
        parser.error(f"problem file not found: {problem}")
    question = json.loads(problem.read_text(encoding="utf-8-sig"))
    tests = args.tests.resolve() if args.tests else None
    if tests and not tests.is_file():
        parser.error(f"test file not found: {tests}")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(question.get("id", "problem"))).strip("-")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = output_dir / f"{stamp}-{slug}"
    inference_path = prefix.with_suffix(".inference.json")
    report_path = prefix.with_suffix(".combined.json")

    if args.backend == "local-docker":
        if args.sampling != "auto" or (not args.mock_model and not (args.model_file and args.model_sha256)):
            parser.error("local-docker requires auto sampling and either --mock-model "
                         "or both --model-file and --model-sha256")
        inference_command = [
            sys.executable, str(HERE / "local_inference" / "run_local.py"), "run",
            "--input", str(problem), "--output", str(inference_path),
            "--server-image", args.server_image,
            "--model", model, "--variant", args.variant,
            "--max-tokens", str(args.max_tokens),
            "--context-size", str(args.context_size),
            "--model-memory", args.model_memory,
            "--model-cpus", str(args.model_cpus),
            "--accelerator", args.accelerator,
            "--gpu-devices", args.gpu_devices,
            "--gpu-layers", str(args.gpu_layers),
        ]
        if args.mock_model:
            inference_command.append("--mock-model")
        else:
            inference_command += ["--model-file", str(args.model_file.resolve()),
                                  "--sha256", args.model_sha256]
    else:
        inference_command = [
            sys.executable, "-m", "aardvark_inference", "--input", str(problem),
            "--output", str(inference_path), "--backend", args.backend,
            "--model", model, "--variant", args.variant,
            "--checkpoint", args.checkpoint, "--max-tokens", str(args.max_tokens),
            "--sampling", args.sampling,
        ]
    if args.backend == "local":
        inference_command += ["--base-url", args.base_url]
    inference_run = subprocess.run(inference_command, cwd=INFERENCE_DIR,
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace")
    display(inference_run.stdout)
    if inference_run.stderr:
        display(inference_run.stderr, error=True)
    inference = json.loads(inference_path.read_text(encoding="utf-8")) if inference_path.exists() else None

    agent_run = None
    summary = None
    submission = None
    if inference_run.returncode == 0:
        command = [
            sys.executable, str(HERE / "run_agent.py"), "solve", "--problem", str(problem),
            "--backend", "precomputed", "--model", model,
            "--inference-result", str(inference_path), "--reset", "--quiet",
        ]
        if args.keep_cluster:
            command.append("--keep-cluster")
        if tests:
            command += ["--evaluation-tests", str(tests)]
        agent_run = subprocess.run(command, cwd=HERE, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace")
        display(agent_run.stdout)
        if agent_run.stderr:
            display(agent_run.stderr, error=True)
        summary = agent_summary(agent_run.stdout)
        saved = HERE / "state" / "submission.json"
        if saved.is_file() and agent_run.returncode == 0 and summary and summary.get("submitted"):
            submission = json.loads(saved.read_text(encoding="utf-8"))

    passed = bool(inference_run.returncode == 0 and agent_run is not None
                  and agent_run.returncode == 0 and summary
                  and summary.get("submitted") and submission)
    kind = "official_tests" if tests else "examples"
    wrong_answer = bool(summary and any(not check.get("passed")
                                        for check in summary.get("checks", [])))
    status = (f"{kind}_passed" if passed else
              f"{kind}_failed" if wrong_answer else "failed")
    report = {
        "schema_version": "aardvark-combined-v1",
        "status": status,
        "problem_id": question.get("id"),
        "test_kind": kind,
        "inference_result_path": str(inference_path),
        "inference": inference,
        "agent_exit_code": agent_run.returncode if agent_run else None,
        "agent_summary": summary,
        "submission": submission,
    }
    temporary = report_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(report_path)
    print(f"combined report: {report_path}")
    print(f"status: {report['status']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
