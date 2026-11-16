import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aardvark_inference.prompt import PROMPT_VERSION, build_user_prompt
from aardvark_inference.__main__ import strip_code_fences

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'two_sum_problem.json'


class RunnerTests(unittest.TestCase):
    def test_no_leakage_into_prompt(self):
        problem = json.loads(EXAMPLE.read_text())
        problem['editorial'] = 'SECRET_EDITORIAL'
        problem['generated_checker'] = 'SECRET_CHECKER'
        problem['official_tests'] = [{'input': 'SECRET_TEST', 'output': '123'}]
        prompt = build_user_prompt(problem)
        self.assertIn('Example 1 input:', prompt)
        for secret in ('SECRET_EDITORIAL', 'SECRET_CHECKER', 'SECRET_TEST'):
            self.assertNotIn(secret, prompt)
        self.assertEqual(PROMPT_VERSION, 'codeforces-python-v1')

    def test_clean_fenced_code(self):
        self.assertEqual(strip_code_fences('```python\nprint(1)\n```'), 'print(1)\n')
        self.assertEqual(strip_code_fences('```python\nprint(1)\n```\nExplanation'),
                         'print(1)\n')

    def test_mock_one_question_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'answer.json'
            cmd = [sys.executable, '-m', 'aardvark_inference', '--input', str(EXAMPLE),
                   '--output', str(output), '--backend', 'mock', '--model', 'test-parent',
                   '--checkpoint', 'sha256:demotest']
            first = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            result = json.loads(output.read_text())
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(result['problem_id'], 'demo-two-sum')
            self.assertIn('print(a + b)', result['generation']['generated_code'])
            self.assertIsNone(result['generation']['output_tokens'])
            second = subprocess.run(cmd + ['--resume'], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            third = subprocess.run(cmd + ['--resume', '--variant', 'q4'],
                                   cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(third.returncode, 2)
            self.assertIn('different model/problem/configuration', third.stderr)

    def test_invalid_problem(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'invalid.json'
            target = Path(directory) / 'output.json'
            source.write_text(json.dumps({'id': 'x'}))
            p = subprocess.run([sys.executable, '-m', 'aardvark_inference',
                                '--input', str(source), '--output', str(target)],
                               cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
