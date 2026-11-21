"""Tiny read-only summary of what the collector has recorded.

    python -m dataviewer text

The GUI (`run_viewer.py gui`) runs natively on the host, not in this
container, so it lives in `run_viewer.py` instead of here.
"""

from __future__ import annotations

import json
from pathlib import Path

COLUMNS = ["container", "problem_dir", "model_alias", "started_utc", "cpu_seconds",
           "peak_ram_mb", "peak_cpu_percent", "observed_wall_seconds", "gpu_peak_util_percent"]


def parse_jsonl(text: str) -> list[dict]:
    records = []
    for line in text.splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass  # a half-written last line is not an error
    return records


def load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return parse_jsonl(path.read_text(encoding="utf-8"))


def text_summary(path: Path) -> str:
    records = load(path)
    if not records:
        return "No records yet. The collector writes one when a model container exits."
    lines = [f"{len(records)} record(s); total CPU {sum(r.get('cpu_seconds') or 0 for r in records):.2f} s, "
             f"highest peak RAM {max(r.get('peak_ram_mb') or 0 for r in records):.1f} MB", ""]
    for r in records[-10:]:
        lines.append(f"  {r.get('started_utc')}  {r.get('model_alias')}  {r.get('problem_dir')}  "
                     f"cpu={r.get('cpu_seconds')}s  ram={r.get('peak_ram_mb')}MB")
    return "\n".join(lines)
