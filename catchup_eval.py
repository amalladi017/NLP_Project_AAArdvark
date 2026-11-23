"""Catch-up evaluation script for DeepSeek and Mistral models.

Re-evaluates records in results.jsonl marked 'invalid_code' by extracting code
with robust regex from cached *.inference.json files, without re-running Ollama.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE / "LLM evaluation"
WORKSPACE = HERE / "LLM workspace"
RUN_DIR = EVAL_DIR / "runs" / "conclusive_55models_100q"
LOG_FILE = RUN_DIR.parent / "catchup_eval.log"

sys.path.insert(0, str(EVAL_DIR))
sys.path.insert(0, str(HERE / "LLM inference"))

import run_batch
from aardvark_inference.__main__ import strip_code_fences

TARGET_MODELS = {
    "deepseek-fp16",
    "deepseek-q8_0",
    "deepseek-q6_k",
    "deepseek-q4_k_m",
    "deepseek-q2_k",
    "mistral-fp16",
}


def log(msg: str) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted = f"[{now}] {msg}"
    print(formatted, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(formatted + "\n")
        f.flush()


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
    log("Starting fast catch-up evaluation on DeepSeek and Mistral models...")
    manifest = run_batch.read_json(EVAL_DIR / "manifest.json")
    problems_by_id = {p["id"]: p for p in manifest["problems"]}
    models_config = run_batch.read_json(EVAL_DIR / "models.json")["models"]

    selection = run_batch.read_json(RUN_DIR / "selection.json")
    all_model_names = list(selection["models"].keys())
    all_problems = [p for p in manifest["problems"] if p["id"] in selection["problem_ids"]]

    journal = RUN_DIR / "results.jsonl"
    latest = run_batch.load_records(journal)

    # Filter invalid_code records for target models
    to_evaluate = [
        r for r in latest.values()
        if r["model"] in TARGET_MODELS and r["status"] == "invalid_code"
    ]
    # Sort by model order in selection and problem id for reproducible sequencing
    model_order = {name: i for i, name in enumerate(all_model_names)}
    problem_order = {pid: i for i, pid in enumerate(selection["problem_ids"])}
    to_evaluate.sort(key=lambda r: (model_order.get(r["model"], 999), problem_order.get(r["problem_id"], 999)))

    total = len(to_evaluate)
    log(f"Found {total} records marked 'invalid_code' across targeted models.")
    if total == 0:
        log("No catch-up records to evaluate.")
        return 0

    batch_start = time.perf_counter()
    completed = 0
    passed_count = 0
    failed_count = 0
    still_invalid = 0

    for idx, r in enumerate(to_evaluate, start=1):
        problem_id = r["problem_id"]
        alias = r["model"]
        key = r["key"]
        problem = problems_by_id[problem_id]
        model_cfg = models_config[alias]
        report_path = Path(r["report"])
        inference_path = report_path.with_name(report_path.name.replace(".combined.json", ".inference.json"))

        if not inference_path.is_file():
            # Search parent dir fallback
            cands = list(report_path.parent.glob("*.inference.json"))
            if cands:
                inference_path = cands[-1]
            else:
                log(f"[{idx}/{total}] ERROR: inference file missing for {problem_id} {alias}: {inference_path}")
                continue

        try:
            inf_data = json.loads(inference_path.read_text(encoding="utf-8"))
            raw = (inf_data.get("generation") or {}).get("raw_response") or ""
            code = strip_code_fences(raw)
            inf_data["generation"]["generated_code"] = code
            inference_path.write_text(json.dumps(inf_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

            cmd = [
                sys.executable, str(WORKSPACE / "run_agent.py"), "solve",
                "--problem", str(EVAL_DIR / problem["problem_file"]),
                "--backend", "precomputed",
                "--model", model_cfg["id"],
                "--inference-result", str(inference_path),
                "--reset", "--quiet",
                "--keep-cluster",
                "--evaluation-tests", str(EVAL_DIR / problem["tests_file"]),
            ]
            t0 = time.perf_counter()
            agent_run = subprocess.run(cmd, cwd=WORKSPACE, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace")
            pair_wall_seconds = time.perf_counter() - t0

            summary = agent_summary(agent_run.stdout)
            saved_sub = WORKSPACE / "state" / "submission.json"
            submission = None
            if saved_sub.is_file() and agent_run.returncode == 0 and summary and summary.get("submitted"):
                try:
                    submission = json.loads(saved_sub.read_text(encoding="utf-8"))
                except Exception:
                    submission = None

            passed = bool(agent_run.returncode == 0 and summary and summary.get("submitted") and submission)
            wrong_answer = bool(summary and any(not check.get("passed") for check in summary.get("checks", [])))
            status = ("official_tests_passed" if passed else
                      "official_tests_failed" if wrong_answer else "failed")
            if status == "failed" and summary and summary.get("reason") == "code was not accepted":
                status = "invalid_code"

            combined_report = {
                "schema_version": "aardvark-combined-v1",
                "status": status,
                "problem_id": problem["id"],
                "test_kind": "official_tests",
                "inference_result_path": str(inference_path),
                "inference": inf_data,
                "agent_exit_code": agent_run.returncode,
                "agent_summary": summary,
                "submission": submission,
            }
            report_path.write_text(json.dumps(combined_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

            new_record = run_batch.make_record(problem, alias, model_cfg, key, report_path, agent_run, pair_wall_seconds)
            run_batch.append_record(journal, new_record)
            latest[key] = new_record

            # Update CSV summaries
            current = list(latest.values())
            run_batch.write_csv(RUN_DIR / "summary.csv", run_batch.SUMMARY_COLUMNS, run_batch.aggregate(current, all_model_names))
            cols, rows = run_batch.comparison(current, all_problems, all_model_names)
            run_batch.write_csv(RUN_DIR / "comparisons.csv", cols, rows)

            completed += 1
            if status == "official_tests_passed":
                passed_count += 1
            elif status == "official_tests_failed":
                failed_count += 1
            elif status == "invalid_code":
                still_invalid += 1

            elapsed = time.perf_counter() - batch_start
            rate = completed / elapsed if elapsed > 0 else 0
            eta_mins = ((total - completed) / rate) / 60 if rate > 0 else 0

            log(f"[{idx}/{total}] {alias} {problem_id}: {status} "
                f"({new_record['tests_passed']}/{new_record['tests_run']} tests, {pair_wall_seconds:.1f}s, ETA: {eta_mins:.1f}m)")

        except Exception as exc:
            log(f"[{idx}/{total}] EXCEPTION on {problem_id} {alias}: {exc}")

    # Final cleanup & deduplication of results.jsonl
    log("Deduplicating results.jsonl to keep only latest records...")
    deduped_lines = [json.dumps(rec, ensure_ascii=False) for rec in latest.values()]
    tmp_journal = journal.with_suffix(".jsonl.tmp")
    tmp_journal.write_text("\n".join(deduped_lines) + "\n", encoding="utf-8")
    tmp_journal.replace(journal)

    total_time_mins = (time.perf_counter() - batch_start) / 60
    log(f"Catch-up completed in {total_time_mins:.1f} minutes!")
    log(f"Summary: {completed} evaluated | {passed_count} passed | {failed_count} test failures | {still_invalid} still invalid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
