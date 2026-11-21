"""Join evaluation results, resource samples and static complexity into CSVs.

Axes (one row per question/model pair in pairs.csv, aggregated in models.csv):
  X, resources: tokens, CPU seconds (user+kernel, not wall clock), peak RAM,
                peak CPU %, GPU utilisation and VRAM.
  Y, performance: accuracy relative to a baseline model, and static Big-O
                for time and space.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from bigopy import Complexity

from .complexity import analyze
from .details import (classify_topics, clip, error_type, failed_tests, split_reasoning,
                      syntax_error_trace)

TERMINAL = {"official_tests_passed", "official_tests_failed",
            "generation_failed", "invalid_code"}
PAIR_COLUMNS = [
    "problem_id", "difficulty", "rating", "model", "variant", "status",
    # X axis: resources
    "input_tokens", "output_tokens", "total_tokens",
    "cpu_seconds", "cpu_user_seconds", "cpu_kernel_seconds",
    "peak_cpu_percent", "peak_ram_mb", "gpu_peak_util_percent", "gpu_peak_vram_mb",
    "resources_recorded",
    # Y axis: performance
    "correct", "baseline_model", "baseline_correct", "matches_baseline",
    "time_complexity", "time_confidence", "space_complexity", "complexity_error",
    # Why it failed: counts here, per-test detail in the failed_tests table
    "tests_total", "tests_run", "tests_passed", "finish_reason", "error",
    "error_type", "stacktrace",  # Python error in the model's code, e.g. ValueError + traceback
    "model_code", "model_answer",
    "has_reasoning", "reasoning_chars", "reasoning",  # chain of thought
]
FAILED_TEST_COLUMNS = ["problem_id", "model", "test", "kind", "input", "expected", "actual",
                       "error_type", "error"]
TOPIC_COLUMNS = ["problem_id", "model", "topic"]
BREAKDOWN_COLUMNS = ["model", "variant", "dimension", "value", "evaluated", "correct", "accuracy"]
MODEL_COLUMNS = [
    "model", "variant", "evaluated", "correct", "accuracy",
    "baseline_model", "baseline_accuracy", "accuracy_delta", "accuracy_ratio",
    "shared_problems", "agreement_with_baseline",
    "total_tokens", "cpu_seconds", "max_peak_ram_mb", "max_peak_cpu_percent",
    "max_gpu_util_percent", "max_gpu_vram_mb", "pairs_with_resources",
    "worst_time_complexity", "time_complexity_counts",
    "worst_space_complexity", "space_complexity_counts",
]
SPACE_RANK = {"O(1)": 0, "O(n)": 1, "O(n²)": 2}


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def latest_results(path: Path) -> list[dict]:
    """Same rule as run_batch.load_records: the last line per key wins."""
    latest: dict[str, dict] = {}
    for record in read_jsonl(path):
        latest[record["key"]] = record
    return [r for r in latest.values() if r["status"] in TERMINAL]


def latest_resources(path: Path) -> dict[tuple[str, str], dict]:
    sessions: dict[tuple[str, str], dict] = {}
    for record in sorted(read_jsonl(path), key=lambda r: r["started_utc"]):
        if record.get("problem_dir") and record.get("model_alias"):
            sessions[(record["problem_dir"], record["model_alias"])] = record
    return sessions


def load_documents(run_dir: Path, record: dict) -> tuple[dict, dict]:
    """Find the pair's (inference record, agent summary) under run_dir.

    Host paths in the record are not trusted, so only the file name is used.
    The combined report holds both; a bare *.inference.json holds only the first.
    """
    folder = run_dir / "problems" / record["problem_id"].replace("/", "-") / record["model"]
    name = Path(record["report"]).name if record.get("report") else None
    candidates = [folder / name] if name else []
    candidates += sorted(folder.glob("*.combined.json"), reverse=True)
    candidates += sorted(folder.glob("*.inference.json"), reverse=True)
    inference: dict = {}
    summary: dict = {}
    for path in candidates:
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if not inference and (data.get("inference") or data).get("generation", {}).get("generated_code"):
            inference = data.get("inference") or data
        summary = summary or data.get("agent_summary") or {}
        if inference and summary:
            break
    return inference, summary


def worst(values: list[str | None], rank) -> str | None:
    known = [v for v in values if v]
    return max(known, key=rank) if known else None


def time_rank(label: str) -> int:
    return Complexity(label)._rank


def breakdown(pairs: list[dict], topic_rows: list[dict]) -> list[dict]:
    """Accuracy per model split by difficulty and by (guessed) topic.

    A question with several topics counts once under each, so topic rows
    overlap and do not sum to the model's total.
    """
    topics: dict[tuple[str, str], list[str]] = {}
    for row in topic_rows:
        topics.setdefault((row["problem_id"], row["model"]), []).append(row["topic"])
    rows = []
    for name in sorted({p["model"] for p in pairs}):
        mine = [p for p in pairs if p["model"] == name]
        groups: dict[tuple[str, str], list[dict]] = {}
        for p in mine:
            groups.setdefault(("difficulty", str(p["difficulty"])), []).append(p)
            for topic in topics[(p["problem_id"], name)]:
                groups.setdefault(("topic", topic), []).append(p)
        for (dimension, value), members in sorted(groups.items()):
            correct = sum(m["correct"] for m in members)
            rows.append({"model": name, "variant": mine[0]["variant"], "dimension": dimension,
                         "value": value, "evaluated": len(members), "correct": correct,
                         "accuracy": round(correct / len(members), 4)})
    return rows


def build(run_dir: Path, resources_path: Path,
          baseline: str | None) -> dict[str, list[dict]]:
    """Returns the rows of each table: pairs, models, failed_tests, pair_topics, breakdown."""
    results = latest_results(run_dir / "results.jsonl")
    sessions = latest_resources(resources_path)
    if baseline is None:
        baseline = next((r["model"] for r in results if r["variant"] == "baseline"), None)
    by_pair = {(r["problem_id"], r["model"]): r for r in results}

    pairs, failed_rows, topic_rows = [], [], []
    for record in results:
        session = sessions.get((record["problem_id"].replace("/", "-"), record["model"])) or {}
        inference, summary = load_documents(run_dir, record)
        generation = inference.get("generation") or {}
        code = generation.get("generated_code")
        complexity = analyze(code) if code else {}
        reasoning, answer = split_reasoning(generation.get("raw_response"))
        # Older runs did not keep stderr in the checks; the trace still has each run's output.
        run_outputs = [t.get("result") for t in summary.get("trace") or [] if t.get("name") == "run_code"]
        failures = failed_tests(summary.get("checks"), run_outputs)
        # A SyntaxError never reaches the sandbox, so compile the code to get Python's own trace.
        # Otherwise report the first test that crashed.
        syntax = syntax_error_trace(code)
        crash = next((f for f in failures if f["error"]), None)
        stacktrace = clip(syntax) if syntax else (crash["error"] if crash else None)
        topics = classify_topics((inference.get("prompt") or {}).get("user"))
        base = by_pair.get((record["problem_id"], baseline)) if baseline else None
        tokens = [record.get("input_tokens"), record.get("output_tokens")]
        pairs.append({
            **{k: record.get(k) for k in ("problem_id", "difficulty", "rating", "model",
                                          "variant", "status", "input_tokens", "output_tokens")},
            "total_tokens": sum(tokens) if None not in tokens else None,
            "cpu_seconds": session.get("cpu_seconds"),
            "cpu_user_seconds": session.get("cpu_user_seconds"),
            "cpu_kernel_seconds": session.get("cpu_kernel_seconds"),
            "peak_cpu_percent": session.get("peak_cpu_percent"),
            "peak_ram_mb": session.get("peak_ram_mb"),
            "gpu_peak_util_percent": session.get("gpu_peak_util_percent"),
            "gpu_peak_vram_mb": session.get("gpu_peak_vram_mb"),
            "resources_recorded": bool(session),
            "correct": record["correct"],
            "baseline_model": baseline,
            "baseline_correct": base["correct"] if base else None,
            "matches_baseline": (record["correct"] == base["correct"]) if base else None,
            "time_complexity": complexity.get("time_complexity"),
            "time_confidence": complexity.get("time_confidence"),
            "space_complexity": complexity.get("space_complexity"),
            "complexity_error": complexity.get("complexity_error") or (None if code else "no generated code found"),
            "tests_total": record.get("tests_total"), "tests_run": record.get("tests_run"),
            "tests_passed": record.get("tests_passed"),
            "finish_reason": generation.get("finish_reason"), "error": record.get("error"),
            "error_type": error_type(syntax) if syntax else (crash["error_type"] if crash else None),
            "stacktrace": stacktrace,
            "model_code": code, "model_answer": answer,
            "has_reasoning": bool(reasoning),
            "reasoning_chars": len(reasoning) if reasoning else 0,
            "reasoning": reasoning,
        })
        key = {"problem_id": record["problem_id"], "model": record["model"]}
        # Model output vs correct output for every unit test that failed.
        failed_rows += [{**key, **failure} for failure in failures]
        topic_rows += [{**key, "topic": topic} for topic in topics]

    models = []
    for name in sorted({p["model"] for p in pairs}):
        rows = [p for p in pairs if p["model"] == name]
        correct = sum(p["correct"] for p in rows)
        base_rows = [p for p in pairs if p["model"] == baseline]
        base_accuracy = (sum(p["correct"] for p in base_rows) / len(base_rows)) if base_rows else None
        shared = [p for p in rows if p["baseline_correct"] is not None]

        def total(key):
            vals = [p[key] for p in rows]
            return round(sum(vals), 4) if vals and None not in vals else None

        def peak(key):
            vals = [p[key] for p in rows if p[key] is not None]
            return max(vals) if vals else None

        accuracy = correct / len(rows)
        models.append({
            "model": name, "variant": rows[0]["variant"], "evaluated": len(rows),
            "correct": correct, "accuracy": round(accuracy, 4),
            "baseline_model": baseline,
            "baseline_accuracy": None if base_accuracy is None else round(base_accuracy, 4),
            "accuracy_delta": None if base_accuracy is None else round(accuracy - base_accuracy, 4),
            "accuracy_ratio": round(accuracy / base_accuracy, 4) if base_accuracy else None,
            "shared_problems": len(shared),
            "agreement_with_baseline": round(sum(p["matches_baseline"] for p in shared) / len(shared), 4) if shared else None,
            "total_tokens": total("total_tokens"), "cpu_seconds": total("cpu_seconds"),
            "max_peak_ram_mb": peak("peak_ram_mb"), "max_peak_cpu_percent": peak("peak_cpu_percent"),
            "max_gpu_util_percent": peak("gpu_peak_util_percent"), "max_gpu_vram_mb": peak("gpu_peak_vram_mb"),
            "pairs_with_resources": sum(p["resources_recorded"] for p in rows),
            "worst_time_complexity": worst([p["time_complexity"] for p in rows], time_rank),
            "time_complexity_counts": json.dumps(dict(Counter(p["time_complexity"] for p in rows if p["time_complexity"]))),
            "worst_space_complexity": worst([p["space_complexity"] for p in rows], SPACE_RANK.get),
            "space_complexity_counts": json.dumps(dict(Counter(p["space_complexity"] for p in rows if p["space_complexity"]))),
        })
    return {"pairs": pairs, "models": models, "failed_tests": failed_rows,
            "pair_topics": topic_rows, "breakdown": breakdown(pairs, topic_rows)}


TABLES = {"pairs": PAIR_COLUMNS, "models": MODEL_COLUMNS, "failed_tests": FAILED_TEST_COLUMNS,
          "pair_topics": TOPIC_COLUMNS, "breakdown": BREAKDOWN_COLUMNS}


def write_database(path: Path, tables: dict[str, list[dict]]) -> None:
    """Write every table to a fresh SQLite file (replaced on each run).

    SQLite columns are dynamically typed, so only names are declared; Python
    ints, floats, bools (stored as 0/1), text and None map straight across.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        for name, columns in TABLES.items():
            db.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
            db.executemany(
                f"INSERT INTO {name} VALUES ({', '.join('?' * len(columns))})",
                [tuple(row.get(c) for c in columns) for row in tables[name]])


def write_report(run_dir: Path, resources_path: Path, baseline: str | None) -> Path:
    path = run_dir / "metrics" / "metrics.db"
    write_database(path, build(run_dir, resources_path, baseline))
    return path
