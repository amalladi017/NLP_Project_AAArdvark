from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .backends import gemini_chat_generate, local_chat_generate, mock_generate
from .prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt


def stable_hash(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def strip_code_fences(raw: str) -> str:
    """Simple formatting cleanup ONLY; never run, evaluate or repair the code."""
    stripped = raw.strip()
    lines = stripped.splitlines()
    if len(lines) >= 3 and lines[0].strip().lower() in {"```python", "```py", "```"}:
        for index in range(2, len(lines)):
            if lines[index].strip() == "```":
                return "\n".join(lines[1:index]).strip() + "\n"
    return stripped + "\n"


def write_atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    temp.replace(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, type=Path, help="One problem JSON file (not a whole dataset)")
    ap.add_argument("--output", required=True, type=Path, help="Result JSON path")
    ap.add_argument("--backend", choices=("mock", "local", "gemini"), default="mock")
    ap.add_argument("--model", default="local-coding-model", help="Inference server model ID")
    ap.add_argument("--variant", default="baseline", help="baseline, q8, q4, distilled, ...")
    ap.add_argument("--checkpoint", default="unspecified", help="Exact model version or checkpoint hash")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--sampling", choices=("auto", "model-default"), default="auto",
                    help="model-default omits temperature and seed for Gemini")
    ap.add_argument("--timeout-seconds", type=float, default=120.0)
    ap.add_argument("--resume", action="store_true", help="Skip a successful identical saved result")
    args = ap.parse_args(argv)
    if args.input.resolve() == args.output.resolve():
        ap.error("Input and output must differ")
    if args.max_tokens <= 0 or args.temperature < 0 or args.timeout_seconds <= 0:
        ap.error("max-tokens and timeout must be positive; temperature cannot be negative")
    try:
        problem = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if not isinstance(problem, dict):
            raise ValueError("Input must be one JSON object")
        user_prompt = build_user_prompt(problem)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        ap.error(f"Invalid input problem: {exc}")
    model = {"id": args.model, "variant": args.variant, "checkpoint": args.checkpoint, "backend": args.backend}
    if args.sampling == "model-default" and args.backend != "gemini":
        ap.error("model-default sampling is supported only by the Gemini backend")
    if args.backend == "gemini" and (args.sampling == "model-default" or args.model == "gemini-3.8-flash"):
        generation_config = {"max_tokens": args.max_tokens, "sampling": "model-default"}
    else:
        generation_config = {
            "max_tokens": args.max_tokens, "temperature": args.temperature,
            "seed": args.seed,
        }
    identity = {
        "model": model,
        "problem_id": problem["id"],
        "prompt_sha256": stable_hash([SYSTEM_PROMPT, user_prompt, PROMPT_VERSION]),
        "generation_config": generation_config,
    }
    fingerprint = stable_hash(identity)
    if args.output.exists():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if previous.get("fingerprint") != fingerprint:
            print("ERROR: existing output is from a different model/problem/configuration", file=sys.stderr)
            return 2
        if args.resume and previous.get("status") == "completed":
            print(f"ALREADY COMPLETE: {args.output}")
            return 0
        if not args.resume:
            print("ERROR: output exists; add --resume to allow retry of an incomplete result", file=sys.stderr)
            return 2

    timestamp = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    record = {
        "schema_version": "aardvark-inference-v1",
        "fingerprint": fingerprint,
        "timestamp_utc": timestamp,
        "status": "failed",
        "problem_id": problem["id"],
        "problem_title": problem["title"],
        "model": model,
        "prompt": {"version": PROMPT_VERSION, "sha256": identity["prompt_sha256"],
                   "system": SYSTEM_PROMPT, "user": user_prompt},
        "generation_config": generation_config,
        "generation": {"raw_response": None, "generated_code": None,
                       "input_tokens": None, "output_tokens": None,
                       "latency_seconds": None, "finish_reason": None},
        "error": None,
    }
    try:
        if args.backend == "mock":
            generated = mock_generate()
        elif args.backend == "gemini":
            generated = gemini_chat_generate(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                model=args.model,
                max_tokens=args.max_tokens,
                temperature=None if args.sampling == "model-default" else args.temperature,
                timeout_seconds=args.timeout_seconds,
                seed=None if args.sampling == "model-default" else args.seed,
            )
        else:
            generated = local_chat_generate(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                model=args.model,
                base_url=args.base_url,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                timeout_seconds=args.timeout_seconds,
                seed=args.seed,
            )
        if not generated["raw_response"].strip():
            raise ValueError("Empty generation")
        record["generation"].update(generated)
        record["generation"]["generated_code"] = strip_code_fences(generated["raw_response"])
        record["status"] = "completed"
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        record["generation"]["latency_seconds"] = round(time.perf_counter() - started, 6)
        write_atomic(args.output, record)
    print(json.dumps({"status": record["status"], "problem_id": problem["id"],
                      "output": str(args.output), "error": record["error"]}, ensure_ascii=False))
    return 0 if record["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
