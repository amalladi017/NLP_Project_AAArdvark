# Fixed Codeforces evaluation pilot

This directory is the issue #9 pilot. It evaluates the same six public
Codeforces problems with two Gemini configurations. It keeps the problem
statement sent to a model separate from the official tests used locally for
grading. The model never receives editorials, official tests, or expected
grading outputs.

## Prepare the question set

From the repository root:

```powershell
uv run --locked python 'LLM evaluation/prepare_dataset.py'
```

The checked-in `manifest.json` pins the dataset revision, selection seed,
question IDs, rating tiers, and hashes of the prompt and test files. The public
rows are downloaded from the `open-r1/codeforces` `verifiable` test split. This
pilot selects two problems each at easy (rating <= 1200), medium (1300-1900),
and hard (>= 2000). Only executable standard-input problems with complete
official tests, no custom checker, and at most 30 tests are eligible. The
downloaded question and test files live in ignored `dataset-cache/`.

## Preview and run

```powershell
uv run --locked python 'LLM evaluation/run_batch.py' --difficulty easy --dry-run
uv run --locked python 'LLM evaluation/run_batch.py' --difficulty easy --models gemini38 gemini37
uv run --locked python 'LLM evaluation/run_batch.py' --difficulty all --models gemini38 gemini37
```

`--difficulty` accepts `easy`, `medium`, `hard`, or `all`. For a shorter check,
add `--limit-per-tier 1`. `--models` takes aliases from `models.json`. The
`mock` alias is only for plumbing checks; it always generates a two-sum answer.
The two Gemini entries use the same prompt version, maximum output budget, and
model-default sampling request. Model defaults may still differ. Gemini needs
`GEMINI_API_KEY` in the environment or a discoverable `.env` file.

If `uv` is not installed yet, the existing project environment can run the
scripts directly on Windows:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --dry-run
```

The command writes to ignored `runs/<selection-id>/`:

```text
selection.json       pinned run settings and code fingerprint
manifest.json        the selected source manifest
results.jsonl        one compact record per attempted problem/model pair
summary.csv          accuracy, token totals, and timings by model and tier
comparisons.csv      side-by-side outcomes for every selected question
problems/<id>/<model>/*.inference.json
problems/<id>/<model>/*.combined.json
```

Running the same command again skips pairs that reached an evaluation outcome,
including wrong answers and invalid code. Transient API or container failures
remain retryable. A failed generation is counted as unsolved when the model
returns no text under the configured output budget. Missing token or resource
values remain empty in CSV. Alex owns resource metric collection; its future
values can be joined into these records without replacing the dataset runner.

Scores here use the dataset's complete official tests for the selected
problems. They are a small pilot, not a broad estimate of model quality. The
separate generated-test files and custom-checker problems are outside this
first phase.
