import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE / "LLM evaluation"
MANIFEST = EVAL_DIR / "manifest_remaining_62.json"
RUN_DIR = EVAL_DIR / "runs" / "remaining_62questions_78models"
RUN_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = RUN_DIR.parent / "remaining_62q_78models.log"

families = ["qwen25", "qwencoder", "deepseek", "mistral", "codellama", "codegemma"]
selected_models = []
for fam in families:
    selected_models.append(f"{fam}-fp16")
    for q in ["q8_0", "q6_k", "q4_k_m", "q3_k_m", "q2_k"]:
        selected_models.append(f"{fam}-{q}")
    for s in ["qwen35_4b", "falcon3_3b", "qwen3_1.7b", "falcon3_1b"]:
        selected_models.append(f"distill-{fam}-{s}-fp16")
    selected_models.append(f"hybrid-{fam}-qwen35_4b-q8_0")
    selected_models.append(f"hybrid-{fam}-qwen35_4b-q4_k_m")
    selected_models.append(f"hybrid-{fam}-falcon3_3b-q6_k")

print(f"Starting AAArdvark evaluation for {len(selected_models)} models across 62 remaining Codeforces questions...")
print(f"Run directory: {RUN_DIR}")
print(f"Manifest: {MANIFEST}")

cmd = [
    sys.executable,
    str(EVAL_DIR / "run_batch.py"),
    "--manifest", str(MANIFEST),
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
