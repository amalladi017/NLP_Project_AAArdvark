"""Watch Docker for model-server containers and record what they consume.

How a question/model pair is identified without touching the pipeline:
`run_local.py` starts a model server named `aardvark-model-<id>` and an
inference worker on the private network `aardvark-local-<id>`. The worker bind
mounts `.../problems/<problem>/<alias>` as /output, so the worker's mount
tells us which question and model alias the server is running for.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import docker

from .stats import MB, Peaks, parse_nvidia_smi

SCHEMA = "aardvark-resources-v1"
MODEL_PREFIX = "aardvark-model-"
NETWORK_PREFIX = "aardvark-local-"
WORKER_IMAGE = "aardvark-local-worker"
GPU_POLL_SECONDS = 0.5


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def pair_from_output_mount(source: str) -> tuple[str, str] | None:
    """`.../problems/<problem_dir>/<alias>` -> (problem_dir, alias)."""
    parts = [part for part in source.replace("\\", "/").split("/") if part]
    if len(parts) >= 3 and parts[-3] == "problems":
        return parts[-2], parts[-1]
    return None


class GpuSampler(threading.Thread):
    """Polls nvidia-smi. Whole-device numbers: Docker cannot attribute GPU use to one container."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.available = shutil.which("nvidia-smi") is not None
        self.stop_event = threading.Event()
        self.baseline_vram: float | None = None
        self.peak_util: float | None = None
        self.peak_vram: float | None = None

    def _read(self) -> tuple[float, float] | None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        rows = parse_nvidia_smi(out.stdout) if out.returncode == 0 else []
        # Sum across GPUs; with --gpus all the model may land on any of them.
        return (max(r[0] for r in rows), sum(r[1] for r in rows)) if rows else None

    def run(self) -> None:
        if not self.available:
            return
        while not self.stop_event.is_set():
            reading = self._read()
            if reading:
                util, vram = reading
                if self.baseline_vram is None:
                    self.baseline_vram = vram  # idle usage before the model loads
                self.peak_util = util if self.peak_util is None else max(self.peak_util, util)
                self.peak_vram = vram if self.peak_vram is None else max(self.peak_vram, vram)
            self.stop_event.wait(GPU_POLL_SECONDS)


class Collector:
    def __init__(self, output: Path) -> None:
        self.client = docker.from_env()
        self.output = output
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.pairs: dict[str, tuple[str, str]] = {}  # suffix -> (problem_dir, alias)
        self.lock = threading.Lock()

    def log(self, message: str) -> None:
        print(f"[{now()}] {message}", flush=True)

    def append(self, record: dict) -> None:
        with self.lock, self.output.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def register_worker(self, container_id: str) -> None:
        try:
            info = self.client.api.inspect_container(container_id)
        except docker.errors.DockerException:
            return
        networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
        suffix = next((n[len(NETWORK_PREFIX):] for n in networks if n.startswith(NETWORK_PREFIX)), None)
        output = next((m.get("Source", "") for m in info.get("Mounts", [])
                       if m.get("Destination") == "/output"), "")
        pair = pair_from_output_mount(output)
        if suffix and pair:
            self.pairs[suffix] = pair
            self.log(f"worker for {pair[0]} / {pair[1]} on network suffix {suffix}")

    def sample_model(self, container_id: str, name: str) -> None:
        suffix = name[len(MODEL_PREFIX):]
        started, began = now(), time.monotonic()
        peaks, gpu = Peaks(), GpuSampler()
        image, limits = None, {}
        gpu.start()
        try:
            info = self.client.api.inspect_container(container_id)
            image = (info.get("Config") or {}).get("Image")
            host = info.get("HostConfig") or {}
            limits = {"memory_limit_mb": (host.get("Memory") or 0) / MB or None,
                      "cpu_limit": (host.get("NanoCpus") or 0) / 1e9 or None}
            self.log(f"sampling {name}")
            # stream=True yields one stats document per second until the container exits.
            for stats in self.client.containers.get(container_id).stats(stream=True, decode=True):
                peaks.add(stats)
        except (docker.errors.DockerException, OSError, ValueError) as exc:
            # NotFound/closed stream is the normal way a --rm container ends.
            self.log(f"{name}: stream ended ({type(exc).__name__})")
        finally:
            gpu.stop_event.set()
        pair = self.pairs.get(suffix, (None, None))
        vram = None
        if gpu.peak_vram is not None and gpu.baseline_vram is not None:
            vram = max(gpu.peak_vram - gpu.baseline_vram, 0.0)
        record = {
            "schema": SCHEMA, "container": name, "suffix": suffix, "image": image,
            "problem_dir": pair[0], "model_alias": pair[1],
            "started_utc": started, "ended_utc": now(),
            # Elapsed time is context only; the CPU time below is the "system time" axis.
            "observed_wall_seconds": round(time.monotonic() - began, 3),
            "cpu_seconds": round(peaks.cpu_total, 4),
            "cpu_user_seconds": round(peaks.cpu_user, 4),
            "cpu_kernel_seconds": round(peaks.cpu_kernel, 4),
            "peak_cpu_percent": None if peaks.peak_cpu_percent is None else round(peaks.peak_cpu_percent, 2),
            "peak_ram_mb": None if peaks.peak_ram_mb is None else round(peaks.peak_ram_mb, 2),
            "stat_samples": peaks.samples,
            "gpu_available": gpu.available,
            "gpu_peak_util_percent": gpu.peak_util,
            "gpu_peak_vram_mb": None if vram is None else round(vram, 2),
            "gpu_idle_vram_mb": gpu.baseline_vram,
            **limits,
        }
        self.append(record)
        self.log(f"recorded {name}: {record['cpu_seconds']}s CPU, "
                 f"{record['peak_ram_mb']} MB peak RAM, pair={pair}")

    def run(self) -> None:
        self.log(f"collector ready; writing to {self.output}")
        events = self.client.events(decode=True, filters={"type": "container", "event": "start"})
        for event in events:
            attributes = (event.get("Actor") or {}).get("Attributes") or {}
            name, image = attributes.get("name", ""), attributes.get("image", "")
            # Newer Docker versions drop the top-level "id"; Actor.ID is always present.
            container_id = (event.get("Actor") or {}).get("ID") or event.get("id")
            if name.startswith(MODEL_PREFIX):
                threading.Thread(target=self.sample_model, args=(container_id, name),
                                 daemon=True).start()
            elif image.startswith(WORKER_IMAGE):
                self.register_worker(container_id)
