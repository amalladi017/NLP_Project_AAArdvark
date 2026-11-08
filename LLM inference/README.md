# AAArdvark — Issue #1: One-question LLM inference interface

**Scope:** one Codeforces-style problem JSON → one fixed/versioned prompt → one local-model response → one JSON result. No RAG, no Gemini API, no Docker implementation, no untrusted code execution, and no hardware telemetry in this module. Alex owns Docker and resource monitoring.

## Start on any laptop (no model, GPU, or Docker needed)

From this folder:

```bash
uv run python -m unittest discover -s tests -v
uv run python -m aardvark_inference --input examples/two_sum_problem.json --output results/demo.json --backend mock --model demo-parent --checkpoint demo
```

Inspect `results/demo.json`. **Mock mode only validates the data flow; it is not a meaningful LLM evaluation.** The example question is synthetic and not part of the real Codeforces test set.

## Later: connect to a real local coding model

Start a compatible model server separately (e.g., llama.cpp `llama-server` with a locally downloaded GGUF checkpoint):

```powershell
llama-server -m C:\models\coding-model.gguf --host 127.0.0.1 --port 8080 -c 4096
```

Then, from the project directory (example for Windows PowerShell):

```powershell
uv run python -m aardvark_inference --input examples/two_sum_problem.json --output results/real_model.json --backend local --base-url http://127.0.0.1:8080/v1 --model local-coding-model --variant baseline --checkpoint my-exact-gguf-hash --max-tokens 1024 --temperature 0
```

The exact AMD GPU backend setup is separate from this starter; first confirm llama.cpp has a working AMD-compatible build. If you use another compatible local serving implementation, keep the same `/v1/chat/completions` response contract.

**No internet:** the runner uses only local loopback for inference. For deployment with Docker `--network none`, the model server must run **inside that container**, on its own localhost; localhost in a container is not localhost on the host PC.

## Request interface (Abhi → Alex)

Input is one UTF-8 JSON object with `id`, `title`, `description`, `input_format`, `output_format`, optional `time_limit`, `memory_limit`, and public `examples`. `editorial`, `official_tests`, `generated_checker`, `solutions`, and other hidden/evaluation data are not included in the prompt.

Run one invocation per question. The runner returns a JSON file with `status`, `problem_id`, `model`, `prompt` (including version/hash), `generation_config`, `generation` (raw response, extracted code, token counts if provided by backend, elapsed HTTP generation time), and an `error` field. Exit code 0=success, 1=inference failure, 2=output identity mismatch; argument/preflight errors also exit nonzero.

The caller must persist/copy `--output` **outside** the ephemeral model container before deleting it. If the container uses a bind-mounted results folder, have Alex restrict its access carefully. A test runner must not execute generated code inside the model container.

### Consistency

- Same `PROMPT_VERSION`, system prompt, user prompt format, generation parameters, and output budget for all compared checkpoints.
- Current example uses `temperature=0` and `seed=42`; backend differences can still lead to different output. Record your exact serving backend and version in the final run manifest.
- The `generation.latency_seconds` field measures only the generation API call (or mock call). **It does not include model startup, checkpoint loading, code execution, or container creation**. Alex should measure these separately.
- Token counts are `null` unless returned by the real inference backend. Never turn missing values into zero.
- A model can fail to obey code-only instructions; `generated_code` is a simple fence removal, **not** a validity guarantee.
- This is a **single-question worker**, not the batch/dataset/multi-model orchestration of Issue #3. The controller will supply exactly one problem at a time.

## Files

- `aardvark_inference/prompt.py`: frozen prompt v1 and leakage-safe input construction
- `aardvark_inference/backends.py`: mock + local API adapter
- `aardvark_inference/__main__.py`: single-question CLI and structured output
- `examples/two_sum_problem.json`: synthetic smoke-test fixture
- `tests/test_issue1.py`: unit tests (stdlib only)

## Recommended ownership

- **Abhi:** this worker's prompt, model adapter, JSON result schema and tests.
- **Ahmed:** create/identify exact model checkpoints, provide hashes and quantization/distillation metadata.
- **Alex:** container lifecycle, GPU access within container, offline configuration, CPU/GPU/RAM sampling, and separate safe solution execution + grading.
