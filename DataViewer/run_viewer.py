"""Host-side wrapper for the DataViewer.

    uv run run_viewer.py build
    uv run run_viewer.py gui        # opens a window; needs `uv sync --group data-viewer`
    uv run run_viewer.py text       # same summary printed here; container only, stdlib only
    uv run run_viewer.py report --run-dir "../LLM evaluation/runs/<id>" [--baseline gemini38]

`build`, `text` and `report` only need the standard library: they just drive
the DataViewer container. `gui` is different: it opens an actual window, which
a container can't do on its own, so it runs as a plain process on the host
(via nicegui's native=True / pywebview) and only shells out to a disposable
container to read `resources.jsonl` out of the collector's Docker volume.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "aardvark-data-viewer:latest"
VOLUME = "aardvark-collector-data"  # written by the DataCollector; read-only from here
READER_IMAGE = "busybox:latest"
DATA_FILE = "/data/resources.jsonl"
HARDENING = ["--user", "65534:65534", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--pids-limit", "64", "--memory", "128m", "--network", "none"]
DATA = ["--mount", f"type=volume,source={VOLUME},target=/data,readonly"]

COLUMNS = ["container", "problem_dir", "model_alias", "started_utc", "cpu_seconds",
           "peak_ram_mb", "peak_cpu_percent", "observed_wall_seconds", "gpu_peak_util_percent"]
NUMERIC_COLUMNS = ["cpu_seconds", "peak_ram_mb", "peak_cpu_percent",
                    "observed_wall_seconds", "gpu_peak_util_percent"]
REFRESH_SECONDS = 5
CHART_SERIES_COLOR = "#2a78d6"  # dataviz skill: categorical slot 1 (blue)
CHART_AXIS_COLOR = "#898781"
CHART_GRIDLINE_COLOR = "#e1e0d9"


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["docker", *args])
    if check and result.returncode:
        raise SystemExit(result.returncode)
    return result


def report(run_dir: Path, baseline: str | None) -> None:
    """Write <run_dir>/metrics/metrics.db. Needs a writable mount, hence root (everything else still dropped)."""
    run_dir = run_dir.resolve()
    hardening = [a for a in HARDENING if a not in ("--user", "65534:65534")]
    command = ["run", "--rm", *hardening,
               "--mount", f"type=bind,source={run_dir},target=/run-data", *DATA,
               IMAGE, "report", "--run-dir", "/run-data"]
    if baseline:
        command += ["--baseline", baseline]
    docker(*command)
    print(f"Database is {run_dir / 'metrics' / 'metrics.db'}")


def fetch_records() -> list[dict]:
    """Pull resources.jsonl out of the collector's volume via a throwaway container."""
    result = subprocess.run(["docker", "run", "--rm", *HARDENING, *DATA, READER_IMAGE, "cat", DATA_FILE],
                             capture_output=True, text=True)
    if result.returncode:
        return []
    records = []
    for line in result.stdout.splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass  # a half-written last line is not an error
    return records


def gui() -> None:
    """Open the summary window natively on the host; refreshes from the volume every few seconds."""
    from nicegui import ui  # imported lazily: only `gui` needs it

    @ui.page("/")
    def main_page() -> None:
        columns = [{"name": c, "label": c, "field": c, "align": "left"} for c in COLUMNS]
        latest_records: list[dict] = []

        with ui.column().classes("w-full p-4 gap-2"):
            ui.label("AAArdvark data collector").classes("text-xl font-bold")
            status = ui.label()

            with ui.row().classes("items-center gap-2"):
                ui.label("X axis:")
                x_select = ui.select(NUMERIC_COLUMNS, value=NUMERIC_COLUMNS[0]).classes("w-48")
                ui.label("Y axis:")
                y_select = ui.select(NUMERIC_COLUMNS, value=NUMERIC_COLUMNS[1]).classes("w-48")
            chart = ui.echart({
                "xAxis": {"type": "value", "name": "", "axisLine": {"lineStyle": {"color": CHART_AXIS_COLOR}},
                          "splitLine": {"lineStyle": {"color": CHART_GRIDLINE_COLOR}}},
                "yAxis": {"type": "value", "name": "", "axisLine": {"lineStyle": {"color": CHART_AXIS_COLOR}},
                          "splitLine": {"lineStyle": {"color": CHART_GRIDLINE_COLOR}}},
                "tooltip": {"trigger": "item"},
                "series": [{"type": "scatter", "data": [], "symbolSize": 10,
                            "itemStyle": {"color": CHART_SERIES_COLOR}}],
            }).classes("w-full h-64")

            table = ui.table(columns=columns, rows=[], row_key="container").classes("w-full")

        def redraw_chart() -> None:
            x_field, y_field = x_select.value, y_select.value
            points = [[r.get(x_field), r.get(y_field)] for r in latest_records
                      if r.get(x_field) is not None and r.get(y_field) is not None]
            chart.options["xAxis"]["name"] = x_field
            chart.options["yAxis"]["name"] = y_field
            chart.options["series"][0]["data"] = points
            chart.update()

        x_select.on_value_change(redraw_chart)
        y_select.on_value_change(redraw_chart)

        def refresh() -> None:
            nonlocal latest_records
            records = fetch_records()
            latest_records = records
            if records:
                total_cpu = sum(r.get("cpu_seconds") or 0 for r in records)
                peak_ram = max((r.get("peak_ram_mb") or 0 for r in records), default=0)
                status.text = (f"Collector data found: {len(records)} record(s). "
                                f"Total CPU time {total_cpu:.2f} s, highest peak RAM {peak_ram:.1f} MB.")
                table.rows = [{c: r.get(c, "") for c in COLUMNS} for r in reversed(records[-20:])]
            else:
                status.text = ("No records yet. The collector writes one when a model "
                                "container exits, so run an experiment (e.g. `experiment mock`).")
                table.rows = []
            redraw_chart()

        ui.timer(REFRESH_SECONDS, refresh)
        refresh()

    ui.run(native=True, window_size=(900, 600), reload=False, title="AAArdvark collector")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["build", "gui", "text", "report"])
    parser.add_argument("--run-dir", type=Path, help="report: evaluation run directory with results.jsonl")
    parser.add_argument("--baseline", help="report: model alias to compare against")
    args = parser.parse_args()
    command = args.command
    if command == "build":
        docker("build", "--tag", IMAGE, str(HERE))
    elif command == "gui":
        gui()
    elif command == "report":
        if not args.run_dir:
            parser.error("report needs --run-dir")
        report(args.run_dir, args.baseline)
    else:
        docker("run", "--rm", *HARDENING, *DATA, IMAGE, "text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
