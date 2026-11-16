"""Tiny read-only web page summarising what the collector has recorded.

    python -m dataviewer serve [--data /data/resources.jsonl] [--port 8765]
    python -m dataviewer text

The file is re-read on every request, so refreshing the page (it also
auto-refreshes every 5 s) shows new records as the collector appends them.
"""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass  # a half-written last line is not an error
    return records


def render(path: Path) -> str:
    records = load(path)
    columns = ["container", "problem_dir", "model_alias", "started_utc", "cpu_seconds",
               "peak_ram_mb", "peak_cpu_percent", "observed_wall_seconds", "gpu_peak_util_percent"]
    if records:
        status = f"<p class=ok>Collector data found: <b>{len(records)}</b> record(s).</p>"
        total_cpu = sum(r.get("cpu_seconds") or 0 for r in records)
        peak_ram = max((r.get("peak_ram_mb") or 0 for r in records), default=0)
        status += f"<p>Total CPU time {total_cpu:.2f} s &middot; highest peak RAM {peak_ram:.1f} MB</p>"
        head = "".join(f"<th>{c}</th>" for c in columns)
        rows = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(r.get(c, '')))}</td>" for c in columns) + "</tr>"
            for r in reversed(records[-20:]))
        table = f"<table><tr>{head}</tr>{rows}</table><p>Newest first, last 20 shown.</p>"
    else:
        status = ("<p class=warn>No records yet. The collector writes one when a model "
                  "container exits, so run an experiment (e.g. <code>experiment mock</code>).</p>")
        table = ""
    return f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>
<title>AAArdvark collector</title>
<style>body{{font:14px system-ui;margin:2em}}table{{border-collapse:collapse}}
td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}}.ok{{color:#070}}.warn{{color:#a60}}</style>
<h1>AAArdvark data collector</h1>{status}{table}"""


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


def serve(path: Path, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = render(path).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # keep container logs quiet
            pass

    print(f"viewer listening on :{port}, reading {path}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
