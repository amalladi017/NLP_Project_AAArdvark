"""Run a fixed Codeforces question manifest through configured models and Docker."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WORKSPACE = ROOT / "LLM workspace"
TERMINAL = {"official_tests_passed", "official_tests_failed",
            "generation_failed", "invalid_code"}
SUMMARY_COLUMNS = (
    "model", "difficulty", "evaluated", "correct", "accuracy",
    "input_tokens", "output_tokens", "total_tokens", "tokens_per_sec",
    "generation_seconds", "sandbox_wall_seconds", "pair_wall_seconds",
    "cpu_peak_percent", "gpu_peak_percent", "peak_ram_mb", "peak_vram_mb",
)


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_sha256(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def read_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def load_records(path: Path) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                latest[record["key"]] = record
    return latest


def append_record(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stream.flush()


def write_csv(path: Path, columns: tuple[str, ...] | list[str], rows: list[dict]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def aggregate(records: list[dict], model_names: list[str]) -> list[dict]:
    rows = []
    for name in model_names:
        for tier in ("easy", "medium", "hard", "all"):
            group = [record for record in records if record["model"] == name
                     and (tier == "all" or record["difficulty"] == tier)
                     and record["status"] in TERMINAL]
            if not group:
                continue
            correct = sum(record["correct"] for record in group)
            in_tok = sum(record["input_tokens"] or 0 for record in group) if all(record.get("input_tokens") is not None for record in group) else None
            out_tok = sum(record["output_tokens"] or 0 for record in group) if all(record.get("output_tokens") is not None for record in group) else None
            tot_tok = sum(record["total_tokens"] or 0 for record in group) if all(record.get("total_tokens") is not None for record in group) else None
            gen_sec = round(sum(record["generation_seconds"] for record in group), 4) if all(record.get("generation_seconds") is not None for record in group) else None
            tok_per_sec = round(out_tok / gen_sec, 2) if (gen_sec and gen_sec > 0 and out_tok is not None) else None
            rows.append({
                "model": name, "difficulty": tier,
                "evaluated": len(group), "correct": correct,
                "accuracy": round(correct / len(group), 4),
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
                "tokens_per_sec": tok_per_sec,
                "generation_seconds": gen_sec,
                "sandbox_wall_seconds": round(sum(record["sandbox_wall_seconds"] for record in group), 4)
                                        if all(record["sandbox_wall_seconds"] is not None for record in group) else None,
                "pair_wall_seconds": round(sum(record["pair_wall_seconds"] for record in group), 4)
                                     if all(record.get("pair_wall_seconds") is not None for record in group) else None,
                "cpu_peak_percent": None, "gpu_peak_percent": None,
                "peak_ram_mb": None, "peak_vram_mb": None,
            })
    return rows


def comparison(records: list[dict], problems: list[dict], model_names: list[str]) -> tuple[list[str], list[dict]]:
    by_pair = {(record["problem_id"], record["model"]): record for record in records}
    columns = ["problem_id", "difficulty", "rating"]
    for name in model_names:
        columns += [name + "_status", name + "_correct", name + "_output_tokens",
                    name + "_total_tokens", name + "_tokens_per_sec"]
    rows = []
    for problem in problems:
        row = {"problem_id": problem["id"], "difficulty": problem["difficulty"],
               "rating": problem["rating"]}
        for name in model_names:
            record = by_pair.get((problem["id"], name), {})
            row[name + "_status"] = record.get("status")
            row[name + "_correct"] = record.get("correct")
            row[name + "_output_tokens"] = record.get("output_tokens")
            row[name + "_total_tokens"] = record.get("total_tokens")
            row[name + "_tokens_per_sec"] = record.get("tokens_per_sec")
        rows.append(row)
    return columns, rows


def make_record(problem: dict, alias: str, model: dict, key: str,
                report_path: Path | None, process: subprocess.CompletedProcess,
                pair_wall_seconds: float) -> dict:
    report = read_json(report_path) if report_path else {}
    inference = report.get("inference") or {}
    generation = inference.get("generation") or {}
    summary = report.get("agent_summary") or {}
    checks = summary.get("checks") or []
    status = report.get("status", "failed")
    if status == "failed" and inference.get("status") == "failed" and "returned no text" in str(inference.get("error")):
        status = "generation_failed"
    elif status == "failed" and summary.get("reason") == "code was not accepted":
        status = "invalid_code"
    
    input_tokens = generation.get("input_tokens")
    output_tokens = generation.get("output_tokens")
    gen_seconds = generation.get("latency_seconds")
    total_tokens = (input_tokens + output_tokens) if (input_tokens is not None and output_tokens is not None) else None
    tokens_per_sec = round(output_tokens / gen_seconds, 2) if (gen_seconds and gen_seconds > 0 and output_tokens is not None) else None
    generated_code = generation.get("generated_code") or ""
    code_chars = len(generated_code)

    return {
        "key": key, "problem_id": problem["id"], "difficulty": problem["difficulty"],
        "rating": problem["rating"], "model": alias, "model_id": model["id"],
        "variant": model["variant"], "checkpoint": model["checkpoint"],
        "tier": model.get("tier"),
        "compression_type": model.get("compression_type"),
        "teacher": model.get("teacher"),
        "student": model.get("student"),
        "status": status,
        "correct": status == "official_tests_passed",
        "tests_total": problem["test_count"], "tests_run": len(checks),
        "tests_passed": sum(check.get("passed") is True for check in checks),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "tokens_per_sec": tokens_per_sec,
        "code_chars": code_chars,
        "generation_seconds": gen_seconds,
        "pair_wall_seconds": round(pair_wall_seconds, 4),
        "sandbox_wall_seconds": round(sum(check.get("sandbox_wall_seconds", 0)
                                          for check in checks), 4) if checks else None,
        "cpu_peak_percent": None, "gpu_peak_percent": None,
        "peak_ram_mb": None, "peak_vram_mb": None,
        "inference_fingerprint": inference.get("fingerprint"),
        "report": str(report_path) if report_path else None,
        "error": inference.get("error") or summary.get("reason") or (process.stderr[-2000:] if process.returncode and not checks else None),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=HERE / "manifest.json")
    parser.add_argument("--models-config", type=Path, default=HERE / "models.json")
    parser.add_argument("--models", nargs="+", default=["gemini38", "gemini37"])
    parser.add_argument("--difficulty", choices=("easy", "medium", "hard", "all"), default="all")
    parser.add_argument("--limit-per-tier", type=int, default=None)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1", help="Ollama or OpenAI-compatible base URL")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep-cluster", action=argparse.BooleanOptionalAction, default=True,
                        help="keep the Docker cluster up across questions (default: True)")
    args = parser.parse_args()
    if args.limit_per_tier is not None and args.limit_per_tier <= 0:
        parser.error("--limit-per-tier must be positive")

    manifest = read_json(args.manifest)
    config = read_json(args.models_config)
    models = config["models"]
    unknown = [name for name in args.models if name not in models]
    if unknown:
        parser.error("unknown model alias(es): " + ", ".join(unknown))

    problems = []
    for tier in ("easy", "medium", "hard"):
        if args.difficulty not in (tier, "all"):
            continue
        tier_problems = [problem for problem in manifest["problems"]
                         if problem["difficulty"] == tier]
        problems.extend(tier_problems[:args.limit_per_tier])
    if not problems:
        parser.error("no problems selected")

    for problem in problems:
        for filename, expected in (("problem_file", "problem_sha256"),
                                   ("tests_file", "tests_sha256")):
            path = HERE / problem[filename]
            if not path.is_file() or digest(read_json(path)) != problem[expected]:
                parser.error(f"missing or changed cached data: {path}; run prepare_dataset.py")

    print(f"Questions: {len(problems)}; models: {', '.join(args.models)}")
    for problem in problems:
        print(f"  {problem['difficulty']:6} {problem['id']:8} rating {problem['rating']} "
              f"({problem['test_count']} official tests)")
    if args.dry_run:
        return 0

    for name in args.models:
        model = models[name]
        if model["backend"] == "local":
            pass
        elif model["backend"] == "local-docker" and not model.get("mock_model"):
            checkpoint = (HERE / model["model_file"]).resolve()
            if not checkpoint.is_file():
                parser.error(f"{name}: missing checkpoint {checkpoint}; prepare or provide the model file")
            if file_sha256(checkpoint) != model["sha256"].lower():
                parser.error(f"{name}: checkpoint SHA-256 mismatch: {checkpoint}")

    from importlib.util import module_from_spec, spec_from_file_location
    prompt_path = ROOT / "LLM inference" / "aardvark_inference" / "prompt.py"
    spec = spec_from_file_location("aardvark_prompt", prompt_path)
    prompt = module_from_spec(spec)
    spec.loader.exec_module(prompt)
    pipeline_files = [Path(__file__), prompt_path,
                      ROOT / "LLM inference" / "aardvark_inference" / "__main__.py",
                      ROOT / "LLM inference" / "aardvark_inference" / "backends.py",
                      WORKSPACE / "run_combined.py", WORKSPACE / "run_agent.py",
                      WORKSPACE / "agent" / "agent_loop.py", WORKSPACE / "mcp_server.py",
                      WORKSPACE / "local_inference" / "run_local.py",
                      WORKSPACE / "local_inference" / "worker.py",
                      WORKSPACE / "local_inference" / "Dockerfile",
                      WORKSPACE / "local_inference" / "mock_model" / "server.py",
                      WORKSPACE / "local_inference" / "mock_model" / "Dockerfile"]
    pipeline_hash = digest([hashlib.sha256(path.read_bytes()).hexdigest()
                            for path in pipeline_files])
    selection = {
        "manifest_sha256": digest(manifest), "models": {name: models[name] for name in args.models},
        "difficulty": args.difficulty, "limit_per_tier": args.limit_per_tier,
        "problem_ids": [problem["id"] for problem in problems],
        "prompt_version": prompt.PROMPT_VERSION, "pipeline_sha256": pipeline_hash,
    }
    default_name = (digest(selection)[:10] + "-" + args.difficulty + "-"
                    + "-".join(args.models))
    run_dir = (args.run_dir or HERE / "runs" / default_name).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    meta_path = run_dir / "selection.json"
    if meta_path.exists():
        saved = read_json(meta_path)
        if (saved.get("manifest_sha256") == selection["manifest_sha256"] and
            saved.get("problem_ids") == selection["problem_ids"]):
            selection = saved
        elif saved != selection:
            parser.error(f"run directory has a different selection: {run_dir}")
    else:
        write_json(meta_path, selection)
    write_json(run_dir / "manifest.json", manifest)
    journal = run_dir / "results.jsonl"
    latest = load_records(journal)
    completed_pairs = {
        (record["problem_id"], record["model"]): record
        for record in latest.values()
        if record.get("status") in TERMINAL
    }

    try:
        for alias in args.models:
            model = models[alias]
            for problem in problems:
                key = digest([selection, problem["problem_sha256"],
                              problem["tests_sha256"], alias])
                if key in latest and latest[key]["status"] in TERMINAL:
                    print(f"SKIP {problem['id']} {alias}: {latest[key]['status']}")
                    continue
                if (problem["id"], alias) in completed_pairs:
                    rec = completed_pairs[(problem["id"], alias)]
                    print(f"SKIP {problem['id']} {alias}: {rec['status']}")
                    continue
                output_dir = run_dir / "problems" / problem["id"].replace("/", "-") / alias
                output_dir.mkdir(parents=True, exist_ok=True)
                before = set(output_dir.glob("*.combined.json"))
                command = [
                    sys.executable, str(WORKSPACE / "run_combined.py"),
                    "--problem", str(HERE / problem["problem_file"]),
                    "--tests", str(HERE / problem["tests_file"]),
                    "--output-dir", str(output_dir),
                    "--backend", model["backend"], "--model", model["id"],
                    "--variant", model["variant"], "--checkpoint", model["checkpoint"],
                    "--max-tokens", str(model["max_tokens"]),
                    "--sampling", model["sampling"],
                ]
                if args.keep_cluster:
                    command.append("--keep-cluster")
                if model["backend"] == "local":
                    base_url = model.get("base_url") or args.base_url
                    command += ["--base-url", base_url]
                elif model["backend"] == "local-docker":
                    if model.get("mock_model"):
                        command.append("--mock-model")
                    else:
                        command += ["--model-file", str(HERE / model["model_file"]),
                                    "--model-sha256", model["sha256"]]
                    command += [
                        "--server-image", model["server_image"],
                        "--context-size", str(model["context_size"]),
                        "--model-memory", model["model_memory"],
                        "--model-cpus", str(model["model_cpus"]),
                        "--accelerator", model.get("accelerator", "cpu"),
                        "--gpu-devices", model.get("gpu_devices", "all"),
                        "--gpu-layers", str(model.get("gpu_layers", 0)),
                    ]
                print(f"RUN {problem['id']} {alias}", flush=True)
                pair_started = time.perf_counter()
                result = subprocess.run(command, cwd=WORKSPACE, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace")
                pair_wall_seconds = time.perf_counter() - pair_started
                created = sorted(set(output_dir.glob("*.combined.json")) - before)
                report_path = created[-1] if created else None
                record = make_record(problem, alias, model, key, report_path, result,
                                     pair_wall_seconds)
                append_record(journal, record)
                latest[key] = record
                completed_pairs[(problem["id"], alias)] = record
                print(f"  {record['status']} ({record['tests_passed']}/{record['tests_run']} "
                      f"tests run); report: {record['report']}")
                current = list(latest.values())
                write_csv(run_dir / "summary.csv", SUMMARY_COLUMNS, aggregate(current, args.models))
                columns, rows = comparison(current, problems, args.models)
                write_csv(run_dir / "comparisons.csv", columns, rows)
    finally:
        if args.keep_cluster:
            try:
                subprocess.run([sys.executable, str(WORKSPACE / "run_agent.py"), "down"],
                               cwd=WORKSPACE, capture_output=True)
            except Exception:
                pass

    print(f"Results: {run_dir}")
    return 0 if all(record["status"] in TERMINAL for record in latest.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
