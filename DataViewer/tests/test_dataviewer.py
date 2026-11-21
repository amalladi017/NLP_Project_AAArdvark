import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dataviewer.complexity import analyze
from dataviewer.details import (classify_topics, error_type, failed_tests, split_reasoning,
                                stderr_of, syntax_error_trace)
from dataviewer.report import write_report


def query(path, sql):
    """Run a SELECT against the metrics database; rows come back as dicts."""
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql)]


class ComplexityTests(unittest.TestCase):
    def test_estimates(self):
        loop = analyze("a = list(map(int, input().split()))\ns = 0\nfor x in a:\n    s += x\nprint(s)\n")
        self.assertEqual(loop["time_complexity"], "O(n)")
        nested = analyze("n = int(input())\nfor i in range(n):\n    for j in range(n):\n        pass\n")
        self.assertEqual(nested["time_complexity"], "O(n²)")
        self.assertEqual(analyze("def f(n):\n    return n if n < 2 else f(n-1) + f(n-2)\nf(5)\n")["time_complexity"], "O(2^n)")
        grid = analyze("n = int(input())\nm = [[0] * n for _ in range(n)]\n")
        self.assertEqual(grid["space_complexity"], "O(n²)")
        self.assertEqual(analyze("print(int(input()) + 1)\n")["space_complexity"], "O(1)")

    def test_deterministic(self):
        code = "def f(a):\n    return sorted(a)\n"
        self.assertEqual(analyze(code), analyze(code))

    def test_syntax_error_is_reported_not_raised(self):
        self.assertIn("syntax error", analyze("def (:")["complexity_error"])


class DetailsTests(unittest.TestCase):
    def test_reasoning_shapes(self):
        self.assertEqual(split_reasoning("<think>a</think>print(1)"), ("a", "print(1)"))
        self.assertEqual(split_reasoning("hmm</think>print(1)"), ("hmm", "print(1)"))  # tag in template
        self.assertEqual(split_reasoning("<think>cut off"), ("cut off", ""))  # ran out of tokens
        self.assertEqual(split_reasoning("print(1)"), (None, "print(1)"))
        self.assertEqual(split_reasoning(None), (None, None))

    def test_failed_tests_keep_only_failures_and_clip(self):
        checks = [{"test": 1, "passed": True, "expected": "1", "actual": "1"},
                  {"test": 2, "passed": False, "expected": "3", "actual": "x" * 5000}]
        failures = failed_tests(checks)
        self.assertEqual([f["test"] for f in failures], [2])
        self.assertEqual(failures[0]["expected"], "3")
        self.assertIn("more chars", failures[0]["actual"])
        self.assertEqual(failed_tests(None), [])

    def test_error_helpers(self):
        trace = 'Traceback (most recent call last):\n  File "solution.py", line 2, in <module>\n    int("x")\nValueError: invalid literal'
        self.assertEqual(error_type(trace), "ValueError")
        self.assertEqual(error_type("StopIteration"), "StopIteration")
        self.assertIsNone(error_type("just some text printed"))
        self.assertIsNone(error_type(None))
        self.assertEqual(stderr_of("exit_code: 1\n\nstdout:\n(empty)\n\nstderr:\n" + trace + "\n"), trace)
        self.assertIsNone(stderr_of("exit_code: 0\n\nstdout:\n1"))

    def test_syntax_error_trace_is_pythons_own(self):
        trace = syntax_error_trace("print(1\nx = 2\n")
        self.assertIn('File "solution.py"', trace)
        self.assertEqual(error_type(trace), "SyntaxError")
        self.assertIsNone(syntax_error_trace("print(1)\n"))
        self.assertIsNone(syntax_error_trace(None))

    def test_failed_tests_carry_stacktrace_with_trace_fallback(self):
        trace = "Traceback (most recent call last):\n  File \"solution.py\", line 1\nZeroDivisionError: division by zero"
        new = failed_tests([{"test": 1, "passed": False, "stderr": trace}])
        self.assertEqual((new[0]["error"], new[0]["error_type"]), (trace, "ZeroDivisionError"))
        # Older runs: no stderr key, so it is recovered from the raw run_code output.
        old = failed_tests([{"test": 1, "passed": False}], ["exit_code: 1\n\nstdout:\n(empty)\n\nstderr:\n" + trace])
        self.assertEqual(old[0]["error_type"], "ZeroDivisionError")
        # A wrong answer without a crash has no error.
        self.assertIsNone(failed_tests([{"test": 1, "passed": False, "stderr": ""}])[0]["error"])

    def test_topics(self):
        self.assertIn("graphs", classify_topics("Given a tree with n vertices"))
        self.assertIn("strings", classify_topics("A string of lowercase letters"))
        self.assertEqual(classify_topics("Add two numbers"), ["other"])
        self.assertEqual(classify_topics(None), ["other"])


class ReportTests(unittest.TestCase):
    def test_failure_details_and_breakdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            folder = run / "problems" / "1A" / "small"
            folder.mkdir(parents=True)
            combined = {
                "inference": {"problem_title": "Sum", "prompt": {"user": "Given a string s"},
                              "generation": {"generated_code": "print(0)\n", "finish_reason": "stop",
                                             "raw_response": "<think>try 0</think>print(0)\n"}},
                "agent_summary": {"checks": [{"test": 1, "passed": True, "expected": "0", "actual": "0"},
                                             {"test": 2, "passed": False, "input": "2 3", "expected": "5", "actual": "0"}]},
            }
            (folder / "x.combined.json").write_text(json.dumps(combined), encoding="utf-8")
            record = {"key": "k", "problem_id": "1A", "difficulty": "easy", "rating": 800, "model": "small",
                      "variant": "q4", "status": "official_tests_failed", "correct": False,
                      "tests_total": 2, "tests_run": 2, "tests_passed": 1,
                      "input_tokens": 1, "output_tokens": 1, "report": "C:/x/x.combined.json"}
            (run / "results.jsonl").write_text(json.dumps(record), encoding="utf-8")

            db = write_report(run, Path(tmp) / "none.jsonl", None)
            pair = query(db, "SELECT * FROM pairs")[0]
            self.assertEqual((pair["tests_passed"], pair["has_reasoning"], pair["reasoning"],
                              pair["model_code"], pair["model_answer"]),
                             (1, 1, "try 0", "print(0)\n", "print(0)"))
            self.assertEqual(query(db, "SELECT test, input, expected, actual FROM failed_tests"),
                             [{"test": 2, "input": "2 3", "expected": "5", "actual": "0"}])
            self.assertEqual(query(db, "SELECT topic FROM pair_topics"), [{"topic": "strings"}])
            rows = {(r["dimension"], r["value"]): r for r in query(db, "SELECT * FROM breakdown")}
            self.assertEqual(rows[("topic", "strings")]["accuracy"], 0.0)
            self.assertEqual(rows[("difficulty", "easy")]["evaluated"], 1)

    def test_errors_are_recorded_for_crash_and_syntax_error(self):
        trace = 'Traceback (most recent call last):\n  File "solution.py", line 1, in <module>\nValueError: bad'
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            results = []
            for alias, code, checks in [
                ("crash", "int('x')\n", [{"test": 1, "passed": False, "expected": "1", "actual": "", "stderr": trace}]),
                ("syntax", "print(1\n", []),
            ]:
                folder = run / "problems" / "1A" / alias
                folder.mkdir(parents=True)
                (folder / "x.combined.json").write_text(json.dumps(
                    {"inference": {"generation": {"generated_code": code}},
                     "agent_summary": {"checks": checks}}), encoding="utf-8")
                results.append({"key": alias, "problem_id": "1A", "difficulty": "easy", "rating": 800,
                                "model": alias, "variant": "q4", "status": "official_tests_failed",
                                "correct": False, "report": "x.combined.json"})
            (run / "results.jsonl").write_text("\n".join(map(json.dumps, results)), encoding="utf-8")
            db = write_report(run, Path(tmp) / "none.jsonl", None)
            pairs = {r["model"]: r for r in query(db, "SELECT model, error_type, stacktrace FROM pairs")}
            self.assertEqual(pairs["crash"]["error_type"], "ValueError")
            self.assertEqual(pairs["crash"]["stacktrace"], trace)
            self.assertEqual(pairs["syntax"]["error_type"], "SyntaxError")
            self.assertIn("line 1", pairs["syntax"]["stacktrace"])
            self.assertEqual(query(db, "SELECT model, error_type FROM failed_tests"),
                             [{"model": "crash", "error_type": "ValueError"}])

    def test_join_and_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            results, resources = [], []
            specs = [("base", "baseline", True, "print(1)\n"),
                     ("small", "q4", False, "n = int(input())\nfor i in range(n):\n    for j in range(n):\n        pass\n")]
            for alias, variant, correct, code in specs:
                folder = run / "problems" / "1A" / alias
                folder.mkdir(parents=True)
                (folder / "x.inference.json").write_text(
                    json.dumps({"generation": {"generated_code": code}}), encoding="utf-8")
                results.append({"key": alias, "problem_id": "1A", "difficulty": "easy", "rating": 800,
                                "model": alias, "variant": variant, "status": "official_tests_passed" if correct else "official_tests_failed",
                                "correct": correct, "input_tokens": 10, "output_tokens": 5,
                                "report": f"C:/elsewhere/{alias}/x.combined.json"})
                resources.append({"problem_dir": "1A", "model_alias": alias, "started_utc": "2026-01-01T00:00:00",
                                  "cpu_seconds": 2.5, "cpu_user_seconds": 2.0, "cpu_kernel_seconds": 0.5,
                                  "peak_cpu_percent": 150.0, "peak_ram_mb": 300.0,
                                  "gpu_peak_util_percent": None, "gpu_peak_vram_mb": None})
            (run / "results.jsonl").write_text("\n".join(map(json.dumps, results)), encoding="utf-8")
            data = Path(tmp) / "resources.jsonl"
            data.write_text("\n".join(map(json.dumps, resources)), encoding="utf-8")

            db = write_report(run, data, None)  # baseline inferred from variant
            models = {r["model"]: r for r in query(db, "SELECT * FROM models")}
            self.assertEqual(models["small"]["baseline_model"], "base")
            self.assertEqual(models["small"]["accuracy_delta"], -1.0)
            self.assertEqual(models["small"]["worst_time_complexity"], "O(n²)")
            self.assertEqual(models["small"]["total_tokens"], 15)
            pairs = query(db, "SELECT resources_recorded FROM pairs")
            self.assertEqual({p["resources_recorded"] for p in pairs}, {1})


if __name__ == "__main__":
    unittest.main()
