# NLP_Project_AAArdvark

## Setup

This project is managed with [uv](https://docs.astral.sh/uv/), not pip. There is
one `pyproject.toml`, one `uv.lock` and one `.venv` for the whole repository.

Install uv once:

```powershell
winget install --id=astral-sh.uv -e        # Windows
```

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # macOS / Linux
```

Then, from anywhere in the repo:

```bash
uv sync          # create .venv exactly as recorded in uv.lock
```

You do not have to activate the virtual environment, and you do not have to run
`uv sync` by hand: `uv run <command>` syncs the environment first, then runs the
command inside it. uv searches upward for `pyproject.toml`, so `uv run` works
from any subdirectory.

```bash
uv run python -m aardvark_inference --help    # the inference CLI
uv run run_agent.py status                    # from "LLM workspace"
uv add <package>                              # add a dependency
```

uv also downloads a matching Python (the project requires 3.12+) if your system
does not have one, so no separate Python install is needed.

## Layout

| Directory | What it is |
| --- | --- |
| `LLM inference/` | Model-agnostic single-question inference interface (`aardvark_inference`) |
| `LLM workspace/` | Sandboxed agent cluster: host orchestration scripts plus three container images |
| `Experiment Controller/` | `experiment.sh` / `experiment.ps1` wrappers that drive the cluster |
| `LLM evaluation/` | Fixed Codeforces question set and resumable Gemini/local Docker batch evaluation |
| `DataCollector/` | Container that only collects resource use (CPU time, RAM, GPU) |
| `DataViewer/` | Container that views the collected data and builds the analysis database (accuracy vs a baseline, Big-O, failures) |
| `analysis/` | Final aggregated 12,636-run dataset (`full_data.jsonl`), paper tables, `notebook.ipynb`, interactive plots, and curated error-analysis traces |

## Reproducibility & Experiment Artifacts

* **Evaluation manifests (`seed=42`, 162 Codeforces problems)**: `LLM evaluation/manifest.json` (100 balanced problems) and `LLM evaluation/manifest_remaining_62.json` (remaining 62 problems).
* **Problem statements & test suites**: `LLM evaluation/dataset-cache/` (all 162 problem JSONs and 163 test suites `<= 5 MB`; see `LLM evaluation/dataset-cache/README.md` to regenerate the 5 larger test files).
* **Phase runners & model registry**: `LLM evaluation/models.json`, `run_evaluation_pipeline.py`, `catchup_eval.py`, `run_supplementary_23models.py`, and `run_remaining_62_all78models.py`.
* **Raw phase results & logs**: `LLM evaluation/runs/{conclusive_55models_100q,supplementary_23models_100q,remaining_62questions_78models}/{results.jsonl,summary.csv,comparisons.csv,selection.json,manifest.json}` and `LLM evaluation/runs/*.log`.
* **Final paper tables, notebook, & curated error examples**: `analysis/` (see `analysis/README.md`).
* **Upstream distillation & LoRA training repository**: [`https://github.com/ahmedbektic/coding-distillation`](https://github.com/ahmedbektic/coding-distillation) | **Hosted GGUF checkpoints**: [`https://ollama.com/iue42`](https://ollama.com/iue42).

To pass an answer from `aardvark_inference` through the MCP sandbox and check
the problem's examples, run `uv run run_combined.py --problem "../LLM inference/examples/two_sum_problem.json" --backend mock`
from `LLM workspace/`. The workspace README describes the saved reports and
the Gemini option.

Each directory has its own README with details.

## Dependencies

Runtime dependencies are declared in the root `pyproject.toml`. The host-side
orchestration scripts in `LLM workspace/` use only the Python standard library;
`google-genai` and `mcp` are installed *inside* the container images by their
own Dockerfiles. The `agent` and `mcp-server` dependency groups mirror those
container pins so the same code is editable on the host:

```bash
uv sync --group agent        # optional, for editing agent_loop.py locally
```
