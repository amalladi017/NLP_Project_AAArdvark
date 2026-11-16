# Run the Codeforces evaluation

Run these commands in **PowerShell from the repository root**. The batch runner
gives every selected model the same fixed questions, keeps grading tests out of
the prompts, runs generated Python in the Docker/MCP sandbox, and saves JSONL
and CSV results. A wrong model answer is a recorded evaluation outcome; it does
not mean the experiment failed to run.

## 1. Prepare this checkout once

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if needed,
then create the project environment from the lockfile. Activation is optional;
the commands below call its Python interpreter directly.

```powershell
uv sync --locked
```

Start Docker Desktop in Linux-container mode, then build the three grader
images (sandbox, MCP server, agent):

```powershell
docker info
& '.\.venv\Scripts\python.exe' 'LLM workspace/run_agent.py' build
```

Prepare the six-question dataset cache if this checkout does not already have
it. This needs internet access on the host and writes separate problem and test
files under ignored `LLM evaluation/dataset-cache/`.

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/prepare_dataset.py'
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty all --dry-run
```

The checked-in `manifest.json` records the selected IDs, rating tiers, source
revision, and hashes of all twelve cached files. `prepare_dataset.py` stops if
the upstream dataset revision has changed; do not silently replace this fixed
question set. A dry run verifies the local cache hashes without starting Docker
or calling a model. If preparation reports a changed revision, the dataset
selection needs an explicit refresh before a new checkout can run this pilot.

## 2. Prepare a local model once

For the small CPU smoke test, download the pinned Qwen Coder 0.5B GGUF and
prepare the llama.cpp model-server image plus the inference-worker image:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/prepare_local_model.py' --model qwen_coder_05b_smoke
& '.\.venv\Scripts\python.exe' 'LLM workspace/local_inference/run_local.py' prepare
```

The checkpoint lives in ignored `LLM evaluation/models-cache/` and is checked
against the SHA-256 in `models.json`. The server image is pinned by digest.
Preparation downloads and builds once; Docker images and checkpoints are reused
between questions. Rerun `run_local.py prepare` if inference source changes,
because the worker refuses to run from a stale image.

To compare two tiny local configurations, also download the 135M SmolLM2
checkpoint:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/prepare_local_model.py' --model smollm_smoke
```

## 3. Run a smoke question, then the batch

Start with one easy question to confirm generation, Docker execution, result
writing, and cleanup. The tiny model may give a wrong answer; check whether it
reached `official_tests_failed` or `official_tests_passed` in the result.

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --limit-per-tier 1 --models qwen_coder_05b_smoke
```

Run the fixed six-question set with both small local configurations when both
checkpoints are ready:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty all --models smollm_smoke qwen_coder_05b_smoke
```

`--difficulty` accepts `easy`, `medium`, `hard`, or `all`; `--limit-per-tier 1`
keeps a pilot short. `--models` accepts aliases from `models.json`. Each selected
question/model pair gets its own fresh inference containers and a fresh grading
cluster. The batch command returns success when all pairs have recorded terminal
outcomes, even if some generated solutions are wrong.

### Gemini API runs

Gemini generates through its external API; its generated code follows the same
Docker grader. Set `GEMINI_API_KEY` in the environment or the project-root
`.env`, then run:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --limit-per-tier 1 --models gemini38 gemini37
```

The `mock` alias is only for pipeline checks. It runs the same Docker path as a
local model, with a placeholder server that replies with random words in place
of the model (prepare it with `run_local.py prepare --mock-only`), so its
answers are never valid code. Neither mock nor these tiny local models should be
used as a model quality result.

### CUDA runs on a supported NVIDIA host

The CUDA smoke alias uses the same Qwen GGUF, a pinned llama.cpp CUDA image,
Docker `--gpus all`, and up to 99 GPU layers. Prepare that image, then run:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM workspace/local_inference/run_local.py' prepare --server-image ghcr.io/ggml-org/llama.cpp@sha256:22bd49f4cf68236a63c5a187d7d1867ffb08472611ddfbf0392b6842a1b30d44
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --limit-per-tier 1 --models qwen_coder_05b_cuda_smoke
```

Docker must expose an NVIDIA GPU to the container. The preflight stops clearly
if it cannot; it does not silently switch to CPU. Confirm the CUDA path on a
host with an NVIDIA GPU before using it for an experiment. GPU access applies
to the model-server container only; generated code still runs in the separate
code-execution sandbox.

## 4. Read the results and resume

The command prints its ignored `LLM evaluation/runs/<selection-id>/` directory.
Open these files there:

| File | Use |
| --- | --- |
| `selection.json` | Exact questions, models, settings, prompt version, and code fingerprint. |
| `manifest.json` | Copy of the fixed source manifest for this run. |
| `results.jsonl` | One compact record per attempted question/model pair. |
| `summary.csv` | Accuracy, available tokens, generation time, sandbox time, and total pair time by model and tier. |
| `comparisons.csv` | Side-by-side status for each question and model. |
| `problems/<id>/<model>/*.inference.json` | Exact prompt, raw response, and extracted Python. |
| `problems/<id>/<model>/*.combined.json` | Docker checks, expected/actual output, and final status. |

`official_tests_passed` means all dataset-supplied cases passed.
`official_tests_failed` means code executed but failed a case; every case is
still run, so all failures are recorded. `invalid_code` means the sandbox rejected the code before
running tests. `generation_failed` means no usable model text was returned.
These are terminal outcomes and are skipped when the exact command is repeated.
Transient API or Docker failures stay retryable. A changed model configuration
or relevant pipeline code creates a new selection ID instead of reusing older
results.

`pair_wall_seconds` measures the whole question/model subprocess, including
model startup, generation, grader startup, checks, and cleanup.
`generation_seconds` is model-request latency and `sandbox_wall_seconds` sums
grading tool-call times. The difference is **not** just Docker creation time;
it includes model loading, services starting, and other orchestration work.
CPU/GPU/RAM/VRAM resource fields remain empty until resource instrumentation is
integrated.

In one Windows/Docker smoke run, a Qwen Coder 0.5B CPU question took 48.2 seconds
end to end: 8.6 seconds of generation and 1.4 seconds in its one sandbox check.
The remaining 38.2 seconds spans startup, model loading, grader setup, and
cleanup. This is a single smoke run, not a fixed cost per question; passing
solutions run more supplied tests, and larger checkpoints can take longer to
load. Reusing the model server across questions could reduce repeated loading,
but the current design deliberately starts and removes it for each pair.

## Container lifecycle and model handoff

For a local model, a GGUF file is mounted read-only into a model-server
container. It and the inference-worker container communicate on a private
`--internal` Docker network with no published port or internet route. Both are
removed after generation. The saved code is then handed to the Docker/MCP
grader, which creates a fresh sandbox for each `run_code` call and removes its
outer cluster at the end of the question. Images, checkpoints, run reports, and
the grader's results volume are retained. This isolation has startup cost, but
the costly downloads and image builds are not repeated per question.

We can then add an original, quantized, or distilled **GGUF** checkpoint by
placing it under `models-cache/` and adding a separate `local-docker` alias in
`models.json` with its path, SHA-256, variant, model image, and resource
settings. The question and grader code need no per-model edits. Other checkpoint
formats are not supported yet. Scores use only the selected dataset-supplied
tests; this six-question pilot is not a broad quality estimate or a Codeforces
online-judge submission.
