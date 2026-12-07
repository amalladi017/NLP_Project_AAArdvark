import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE / "LLM evaluation"
RUN_DIR = EVAL_DIR / "runs" / "supplementary_23models_100q"
RUN_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = RUN_DIR.parent / "supplementary_runner.log"

selected_models = [
    # 1. CodeGemma Teachers
    "codegemma-fp16",
    "codegemma-q8_0",
    "codegemma-q6_k",
    "codegemma-q4_k_m",
    "codegemma-q3_k_m",
    "codegemma-q2_k",
    # 2. CodeGemma Distilled Students
    "distill-codegemma-qwen35_4b-fp16",
    "distill-codegemma-falcon3_3b-fp16",
    "distill-codegemma-qwen3_1.7b-fp16",
    "distill-codegemma-falcon3_1b-fp16",
    # 3. CodeGemma Hybrid / Quantized Students
    "hybrid-codegemma-qwen35_4b-q8_0",
    "hybrid-codegemma-qwen35_4b-q4_k_m",
    "hybrid-codegemma-falcon3_3b-q6_k",
    # 4. Unused Q3_K_M Teachers
    "qwen25-q3_k_m",
    "qwencoder-q3_k_m",
    "deepseek-q3_k_m",
    "mistral-q3_k_m",
    "codellama-q3_k_m",
    # 5. Unused Falcon 3B Q6_K Hybrid Students
    "hybrid-qwen25-falcon3_3b-q6_k",
    "hybrid-qwencoder-falcon3_3b-q6_k",
    "hybrid-deepseek-falcon3_3b-q6_k",
    "hybrid-mistral-falcon3_3b-q6_k",
    "hybrid-codellama-falcon3_3b-q6_k",
]

print(f"Starting AAArdvark Supplementary evaluation for {len(selected_models)} models across 100 Codeforces questions...")
print(f"Run directory: {RUN_DIR}")

cmd = [
    sys.executable,
    str(EVAL_DIR / "run_batch.py"),
    "--run-dir", str(RUN_DIR),
    "--models", *selected_models,
    "--keep-cluster",
]

process = subprocess.Popen(
    cmd,
    cwd=str(HERE),
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    encoding="utf-8",
    errors="replace",
    bufsize=1,
)

with LOG_FILE.open("a", encoding="utf-8") as log_f:
    for line in process.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        log_f.write(line)
        log_f.flush()

process.wait()
sys.exit(process.returncode)
