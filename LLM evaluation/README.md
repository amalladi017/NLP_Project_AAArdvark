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

## Local Docker smoke model

`smollm_smoke` (135M parameters) and `qwen_coder_05b_smoke` (0.5B) are small
models used to check the local path, not to measure coding quality. Prepare a
checksum-pinned GGUF checkpoint and the Docker images once, while internet
access is available on the host:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/prepare_local_model.py' --model qwen_coder_05b_smoke
& '.\.venv\Scripts\python.exe' 'LLM workspace/local_inference/run_local.py' prepare
```

Then run one question through local inference and the existing Docker grader:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --limit-per-tier 1 --models qwen_coder_05b_smoke
```

To compare both tiny local configurations on that same question, prepare both
checkpoints and pass `--models smollm_smoke qwen_coder_05b_smoke`. Each model gets
its own fresh inference containers and the same grading tests.

The checkpoint is stored under ignored `models-cache/`. The llama.cpp server
image is pinned by digest in the model configuration. At run time, the model
server and inference worker run in Docker containers on a private `--internal`
network with no published ports. The checkpoint is mounted read-only. Neither
container has internet access, and both are removed after generation. The
generated code then follows the same precomputed-answer Docker/MCP grading path
as Gemini. Docker images and the downloaded checkpoint remain cached so the
next question does not need another download. The worker image records a source
fingerprint; if inference code changes, rerun `run_local.py prepare` before the
next local evaluation.

For Ahmed's GGUF checkpoints, add another entry in `models.json` with backend
`local-docker`, the checkpoint path under `models-cache/`, its SHA-256, variant,
and model server settings. The batch runner uses the same question and grader
code. A pilot run of the 0.5B model reached the sandbox's `run_code` and failed
the first supplied test; this verifies the full path, not model quality. The
tested path uses CPU inference. Alex's resource metrics remain separate
follow-up work.

### CUDA inference on an NVIDIA host

`qwen_coder_05b_cuda_smoke` uses the same GGUF checkpoint but selects the
official llama.cpp CUDA server image, requests Docker `--gpus all`, and offloads
up to 99 model layers. Prepare the CUDA server image on a host whose Docker
engine can expose an NVIDIA GPU, then select the CUDA alias:

```powershell
& '.\.venv\Scripts\python.exe' 'LLM workspace/local_inference/run_local.py' prepare --server-image ghcr.io/ggml-org/llama.cpp@sha256:22bd49f4cf68236a63c5a187d7d1867ffb08472611ddfbf0392b6842a1b30d44
& '.\.venv\Scripts\python.exe' 'LLM evaluation/run_batch.py' --difficulty easy --limit-per-tier 1 --models qwen_coder_05b_cuda_smoke
```

The model and inference worker still use the private internal Docker network.
Only the model-server container receives GPU access; generated code remains in
Alex's separate execution sandbox. There is no silent CPU fallback for the CUDA
configuration. This machine's Intel Iris Xe GPU cannot validate the NVIDIA
CUDA run, so the CUDA alias is a configured path awaiting a supported host. The
CUDA image is pinned by digest in the example configuration.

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
