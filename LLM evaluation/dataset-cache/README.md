# Codeforces Evaluation Dataset Cache

Contains the 162 problem statements (`problems/*.json`) and official stdin/stdout test suites (`tests/*.json`) from `open-r1/codeforces` (`config="verifiable"`, `split="train"`, revision `fbe3f6e903ee854eec2e69e9d96d0306cde59baf`), matching [../manifest.json](../manifest.json) (100 balanced problems, `seed=42`) and [../manifest_remaining_62.json](../manifest_remaining_62.json) (62 complementary problems).

## Large Files Omitted for GitHub

To stay well below GitHub file-size limits, the `raw_parquet/` cache (1.2 GB) and the 5 individual stdin/stdout test files larger than 5 MB are excluded via `.gitignore`:

* `tests/715-A.json` (7.8 MB)
* `tests/1051-B.json` (8.4 MB)
* `tests/1958-F.json` (11.6 MB)
* `tests/1704-H2.json` (14.9 MB)
* `tests/852-F.json` (42.7 MB)

All omitted test files and the raw Parquet cache can be regenerated deterministically using `uv run python generate_100_codeforces.py` and `LLM evaluation/prepare_dataset.py` from the pinned HuggingFace revision above.
