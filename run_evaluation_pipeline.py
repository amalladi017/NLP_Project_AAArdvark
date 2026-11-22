import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE / "LLM evaluation"
MODELS_PATH = EVAL_DIR / "models.json"
RUN_DIR = EVAL_DIR / "runs" / "conclusive_55models_100q"

models_cfg = json.loads(MODELS_PATH.read_text(encoding="utf-8"))["models"]
families = ["qwen25", "qwencoder", "deepseek", "mistral", "codellama"]
selected_models = [
    name for name in models_cfg
    if any(name.startswith(f) or name.startswith("distill-" + f) or name.startswith("hybrid-" + f) for f in families)
]

print(f"Starting AAArdvark evaluation for {len(selected_models)} models across 100 Codeforces questions...")
print(f"Run directory: {RUN_DIR}")

cmd = [
    sys.executable,
    str(EVAL_DIR / "run_batch.py"),
    "--run-dir", str(RUN_DIR),
    "--models", *selected_models,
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

with (RUN_DIR.parent / "eval_runner.log").open("a", encoding="utf-8") as log_f:
    log_f.write(f"\n--- Resuming evaluation pipeline ---\n")
    log_f.flush()
    for line in process.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        log_f.write(line)
        log_f.flush()

process.wait()
sys.exit(process.returncode)
