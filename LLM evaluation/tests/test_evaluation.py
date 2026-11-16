import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_dataset import PUBLIC_FIELDS, eligible, select
from run_batch import aggregate


def problem(identifier, rating):
    return {
        "id": identifier, "title": "Sample", "description": "Solve it.",
        "input_format": "stdin", "output_format": "stdout",
        "time_limit": 1.0, "memory_limit": 256, "examples": [],
        "rating": rating, "executable": True, "input_mode": "stdio",
        "official_tests_complete": True, "generated_checker": None,
        "official_tests": [{"input": "1\n", "output": "1\n"}], "aliases": [],
        "editorial": "PRIVATE ANSWER",
    }


class EvaluationTests(unittest.TestCase):
    def test_manifest_selection_is_stable_and_excludes_leakage(self):
        rows = [problem("easy", 800), problem("medium", 1400), problem("hard", 2100)]
        self.assertEqual([row["id"] for row in select(rows, 1, 42)],
                         ["easy", "medium", "hard"])
        public = {key: rows[0].get(key) for key in PUBLIC_FIELDS}
        self.assertNotIn("editorial", public)
        self.assertNotIn("official_tests", public)
        rows[0]["official_tests_complete"] = False
        self.assertFalse(eligible(rows[0]))

    def test_model_failures_count_as_unsolved(self):
        rows = []
        for status in ("official_tests_passed", "invalid_code", "generation_failed"):
            rows.append({"model": "gemini38", "difficulty": "easy", "status": status,
                         "correct": status == "official_tests_passed",
                         "input_tokens": None, "output_tokens": None,
                         "generation_seconds": None, "sandbox_wall_seconds": None})
        summary = aggregate(rows, ["gemini38"])
        easy = next(row for row in summary if row["difficulty"] == "easy")
        self.assertEqual((easy["evaluated"], easy["correct"], easy["accuracy"]),
                         (3, 1, 0.3333))
        self.assertIsNone(easy["output_tokens"])


if __name__ == "__main__":
    unittest.main()
