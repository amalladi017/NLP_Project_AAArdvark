"""Pure helpers: turn Docker stats payloads and nvidia-smi output into numbers.

Kept free of Docker/network imports so they can be unit-tested directly.
"""

from __future__ import annotations

NS = 1_000_000_000
MB = 1024 * 1024


def cpu_seconds(stats: dict) -> tuple[float, float, float]:
    """Cumulative CPU time the container has consumed: (total, user, kernel).

    This is CPU ("system") time -- seconds of processor work, summed over all
    cores -- not elapsed wall-clock time. Docker reports it in nanoseconds.
    """
    usage = (stats.get("cpu_stats") or {}).get("cpu_usage") or {}
    total = usage.get("total_usage", 0) / NS
    return total, usage.get("usage_in_usermode", 0) / NS, usage.get("usage_in_kernelmode", 0) / NS


def cpu_percent(stats: dict) -> float | None:
    """Docker's own formula: percent of ONE core (so 200 means two cores busy)."""
    cpu, previous = stats.get("cpu_stats") or {}, stats.get("precpu_stats") or {}
    cpu_delta = (cpu.get("cpu_usage") or {}).get("total_usage", 0) \
        - (previous.get("cpu_usage") or {}).get("total_usage", 0)
    system_delta = cpu.get("system_cpu_usage", 0) - previous.get("system_cpu_usage", 0)
    if system_delta <= 0 or cpu_delta < 0:
        return None  # first sample has no previous reading
    cores = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
    return cpu_delta / system_delta * cores * 100.0


def memory_mb(stats: dict) -> float | None:
    """Working-set RAM in MiB: usage minus reclaimable page cache, like `docker stats`."""
    memory = stats.get("memory_stats") or {}
    if "usage" not in memory:
        return None
    detail = memory.get("stats") or {}
    cache = detail.get("inactive_file", detail.get("total_inactive_file", 0))
    return max(memory["usage"] - cache, 0) / MB


def parse_nvidia_smi(text: str) -> list[tuple[float, float]]:
    """Parse `nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits`."""
    rows = []
    for line in text.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) == 2:
            try:
                rows.append((float(parts[0]), float(parts[1])))
            except ValueError:
                continue
    return rows


class Peaks:
    """Running peaks and the last cumulative CPU reading for one container."""

    def __init__(self) -> None:
        self.samples = 0
        self.cpu_total = self.cpu_user = self.cpu_kernel = 0.0
        self.peak_cpu_percent: float | None = None
        self.peak_ram_mb: float | None = None

    def add(self, stats: dict) -> None:
        self.samples += 1
        # Cumulative counters only ever grow, so the last reading is the total.
        self.cpu_total, self.cpu_user, self.cpu_kernel = cpu_seconds(stats)
        percent, ram = cpu_percent(stats), memory_mb(stats)
        if percent is not None and (self.peak_cpu_percent is None or percent > self.peak_cpu_percent):
            self.peak_cpu_percent = percent
        if ram is not None and (self.peak_ram_mb is None or ram > self.peak_ram_mb):
            self.peak_ram_mb = ram
