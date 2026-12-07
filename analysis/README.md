# Evaluation Analysis, Tables, & Paper Reproducibility Package

This directory contains the complete aggregated evaluation dataset, statistical summaries, analysis notebook, interactive plots, and curated error-analysis traces underlying our CSCI 4845/5845 final report.

## Contents

* **`data/processed/full_data.jsonl`** (12,636 records): Complete deduplicated evaluation results across all **78 model configurations** (6 families × 13 configurations) and **162 Codeforces problems** (`seed=42`, `open-r1/codeforces` rev `fbe3f6e903ee854eec2e69e9d96d0306cde59baf`).
* **`notebook.ipynb`**: Reproducible analysis notebook that merges raw `results.jsonl` logs from all three evaluation phases, applies deterministic deduplication (keeping latest record per `(model, problem_id)` key; resolving 17 Phase-1 `TimeoutError` retries for `deepseek-fp16`) and `"qwencoder"` -> `"qwen2.5-coder"` metadata normalization, and produces the tables and plots.
* **`paper_summary.csv` / `paper_summary.xlsx`**: All 78 model-level rows (`Table B1` in the appendix).
* **`paper_config_summary.csv`**: Configuration-level means averaged across all 6 families (`Table 3` in the paper).
* **`combined_summary.csv` / `combined_summary.xlsx`**: Detailed phase-by-phase breakdown (`100` balanced problems + `62` complementary problems + `162` combined).
* **`paper_summary_googledocs.html` / `paper_summary_tables.pdf`**: Formatted HTML/PDF summary tables.
* **`presentation_3slides.pptx`**: Summary presentation slides.
* **`plots/`**: Interactive Plotly HTML visualizations (`3d_absolute.html`, `3d_family.html`, `3d_relative.html`, `3d_size_quant.html`, and `_embed` variants).
* **`paper_examples/`**: Curated raw `.inference.json` and `.combined.json` execution traces referenced in the paper's Section 6.1 Error Analysis:
  * `985-A/` (`Chess Placing`): `deepseek-fp16` (`0/27`, out-of-bounds `positions[n // 2]`) vs. `distill-deepseek-qwen35_4b-fp16` (`27/27`, sorting solution).
  * `172-D/`: `codellama-fp16` and `codellama-q8_0` generating C++ (`#include`, `int main(`) instead of Python 3.
  * `1131-A/`, `373-A/`: `distill-*-qwen3_1.7b-fp16` `invalid_code` failures (1,024-token truncation and prose-only output).
  * `873-A/`, `680-B/`: `qwen25-q2_k` malformed Python syntax failures under 2-bit quantization.
