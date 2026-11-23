"""Master runner: executes catchup_eval.py, then seamlessly resumes run_evaluation_pipeline.py."""

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

def log(msg: str) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now}] {msg}", flush=True)

def main() -> int:
    log("=================================================================")
    log("STAGE 1: Running fast catch-up evaluation on DeepSeek & Mistral")
    log("=================================================================")
    rc = subprocess.run([sys.executable, str(HERE / "catchup_eval.py")], cwd=HERE).returncode
    if rc != 0:
        log(f"Catch-up evaluation exited with code {rc}. Aborting before master pipeline.")
        return rc

    log("=================================================================")
    log("STAGE 2: Resuming master evaluation pipeline for remaining models")
    log("=================================================================")
    rc2 = subprocess.run([sys.executable, str(HERE / "run_evaluation_pipeline.py")], cwd=HERE).returncode
    return rc2

if __name__ == "__main__":
    raise SystemExit(main())
