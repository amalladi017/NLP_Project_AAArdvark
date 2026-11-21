# DataViewer

Read-only view of what the [DataCollector](../DataCollector/README.md) has
recorded. It is its own container so it can grow into the analysis tool without
touching the collector, which only collects.

```bash
uv sync --group data-viewer   # gui needs nicegui + pywebview on the host
uv run run_viewer.py build
uv run run_viewer.py gui      # opens a window, auto-refreshes every 5s
uv run run_viewer.py text     # same summary in the terminal; container only
```

Normally started through the controller: `./experiment.sh viewer`.

`gui` is a real desktop window, not a web page you have to visit: a
[NiceGUI](https://nicegui.io) app opened with `native=True` (via
[pywebview](https://pywebview.flowrl.com/)). It runs as a plain process on the
host rather than in the container, since a window needs a display and the
container has none; it only shells out to a disposable, hardened `busybox`
container each refresh to read `resources.jsonl` out of the collector's
volume. `build`, `text` and `report` are unaffected and still run entirely
inside the sandboxed DataViewer container.

The `text` and `report` containers mount the `aardvark-collector-data` volume
read-only, run unprivileged on a read-only filesystem, and have no Docker
socket. Code lives in `dataviewer/`: `viewer.py` holds the shared JSONL
parsing and the `text` summary; `report.py`, `complexity.py` and `details.py`
do the analysis; the GUI itself lives in `run_viewer.py`.

## Analysis: `report`

Joins an evaluation run's `results.jsonl`, the collector's resource records and
static Big-O analysis of the generated code into one SQLite database,
`metrics/metrics.db`, inside the run directory (any SQLite tool or
`sqlite3` in Python/pandas can read it).

```bash
uv run run_viewer.py report --run-dir "../LLM evaluation/runs/<id>" --baseline gemini38
```

Axes: **X** is cost (tokens, CPU seconds, peak RAM and CPU %, GPU), **Y** is
performance (accuracy relative to a baseline, Big-O time and space). It also
records why a pair failed: failing tests with model vs expected output, Python
errors with stack traces, the model's code and answer, chain of thought, and
accuracy by guessed topic and difficulty.

| Table | One row per | Holds |
| --- | --- | --- |
| `pairs` | question/model pair | tokens, resources, correctness, Big-O, `error_type` and `stacktrace`, model code and answer, `reasoning` (chain of thought) |
| `models` | model | accuracy, baseline comparison, resource totals |
| `failed_tests` | failing unit test | `test` number, `expected` and `actual` output, `error_type` and `error` (stack trace) if the code crashed |
| `pair_topics` | pair and topic | guessed topics of the question |
| `breakdown` | model and group | accuracy by `difficulty` and by `topic` |

```sql
-- which tests did a model fail, and what did it print instead?
SELECT problem_id, test, expected, actual FROM failed_tests WHERE model = 'qwen';
-- how often does each model hit each kind of Python error?
SELECT model, error_type, COUNT(*) FROM pairs WHERE error_type IS NOT NULL GROUP BY 1, 2;
-- accuracy by question type
SELECT model, value AS topic, accuracy FROM breakdown WHERE dimension = 'topic';
```

`report` mounts the run directory writable and runs as root inside the container
(all capabilities dropped, no network, read-only root filesystem, no Docker
socket), because it must write `metrics.db` into your run directory.

## Metric definitions and limits

- **Accuracy vs baseline**: `--baseline <alias>`, defaulting to the first model
  whose `variant` is `baseline` in `models.json`. the `models` table gives accuracy,
  baseline accuracy, the difference and ratio, and `agreement_with_baseline`,
  the fraction of shared questions with the same pass/fail outcome.
- **Failed tests** come from the evaluation's own checks, so they hold the test
  number, its input, and expected and actual output (clipped to 2000 characters
  each). The input is recorded by `agent_loop.py` at grading time, so runs made
  before that change have no input. Grading runs every official test (it no
  longer stops at the first failure), so a failed pair has one row per failing
  test; pairs whose tests never ran (e.g. generation failed) have none.
- **Errors and stack traces.** A crashing program's traceback is the sandbox's
  stderr (`runner.py` now prints the full Python traceback, source lines
  included, and `agent_loop.py` keeps it in each check). A `SyntaxError` never
  reaches the sandbox, so `report` compiles (never runs) the code to get
  Python's own message. `pairs.stacktrace` holds the syntax error, else the
  first crashing test's trace; `failed_tests.error` holds one per test. Runs made
  before this change have no stderr in `checks`, so it is recovered from the
  agent `trace` (clipped to 4000 characters per run). Wrong answers without a
  crash and timeouts have no trace, so `error_type` is empty for them.
- **Chain of thought** is only what the model wrote inside `<think>...</think>`
  in its response (an unclosed tag, from running out of tokens, is kept too).
  If the llama.cpp server returns thinking in a separate `reasoning_content`
  field, the pipeline currently discards it, so `reasoning` stays empty; keeping
  it would mean changing `backends.py` and invalidating cached results.
- **Topics are guessed.** The dataset's own tags are not kept in the run
  directory, so `report` matches keywords in the problem statement (graphs,
  strings, number-theory, geometry, games, grids, bit-manipulation, arrays,
  sorting-greedy, else `other`; rules in `dataviewer/details.py`). A question
  can have several topics, so topic rows in `breakdown` overlap. With only a
  handful of questions per tier, small groups say little.
- **Big-O is a heuristic.** Time uses the [`bigopy`](https://pypi.org/project/bigopy/)
  AST analyser (nothing is executed); top-level script code is first wrapped in
  a function because it analyses functions only. Space has no reliable library
  (BigOwl called almost everything O(n)), so a small rule set in
  `dataviewer/complexity.py` decides O(1) / O(n) / O(n²), versioned as
  `aardvark-space-v1`. It is repeatable, not exact: bigopy can miss
  comprehension cost (an n by n list comprehension reads as O(1) time), and
  library calls are treated coarsely. Compare models against each other, not
  against ground truth.


## Tests

```bash
uv sync --group data-viewer
uv run python -m unittest discover -s tests
```
