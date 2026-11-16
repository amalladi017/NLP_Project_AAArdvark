# DataCollector

A container that **only collects**: for every local-model question/model pair it
records what the model container cost (CPU time, RAM, GPU). It does no summarising
or analysis; that lives in [DataViewer](../DataViewer/README.md), which reads what
this writes.

| Metric | Source |
| --- | --- |
| CPU time of the model container | Docker stats |
| Peak RAM, peak CPU % of the model container | Docker stats |
| GPU utilisation and VRAM | `nvidia-smi` |

## Usage

Run from `DataCollector/` (Docker Desktop in Linux-container mode).

```bash
uv run run_collector.py build
uv run run_collector.py start --gpu     # drop --gpu on a CPU-only host
# ...now run the evaluation as usual (see ../LLM evaluation/README.md)
uv run run_collector.py stop
uv run run_collector.py export          # optional: copy resources.jsonl out of the volume
```

Start the collector **before** the batch: it only sees containers that start
while it is running. `run_batch.py`, `run_local.py` and every other existing
file are untouched, so the evaluation's code fingerprint and cached results
stay valid. To view or analyse what was collected, use the DataViewer.

## How it works

`run_local.py` starts `aardvark-model-<id>` (the LLM) and an inference worker
on the private network `aardvark-local-<id>`. The collector listens to Docker's
event stream; when a model container starts it streams that container's stats
once per second, and it reads the worker's `/output` bind mount
(`.../problems/<question>/<alias>`) to learn which question and model alias the
container served. One record per model container is appended to
`resources.jsonl` in the Docker volume `aardvark-collector-data` when the container exits. The volume survives `stop`/`start`; get a copy with `uv run run_collector.py export`, and delete it with `docker volume rm aardvark-collector-data`.

## Metric definitions and limits

- **Time is CPU time, not wall clock.** `cpu_seconds` is cumulative processor
  time (user + kernel, summed over all cores) from the container's cgroup.
  `cpu_user_seconds` and `cpu_kernel_seconds` give the split. The last stats
  sample can be up to one second old when a container is removed, so very short
  runs slightly under-count.
- **RAM** is the container's working set (usage minus reclaimable page cache,
  the same figure `docker stats` shows), peak over the run.
- **peak_cpu_percent** is percent of one core: 200 means two cores fully busy.
- **GPU numbers are whole-device, not per-container.** Docker cannot attribute
  GPU use to one container, so utilisation is the device's peak and VRAM is
  peak minus the VRAM in use when the model container started. Close other GPU
  programs while measuring. Needs `start --gpu`; otherwise the fields are empty.
- **API models (Gemini) have no container**, so they get tokens and accuracy but
  empty CPU/RAM/GPU columns.
## Security note

The collector mounts `/var/run/docker.sock` to read stats. Whoever controls
that socket controls Docker, so the container is locked down: all capabilities
dropped, read-only root filesystem, no network, 512 MB memory and 128 process
limits. It runs as root only because the socket is root-owned. A stricter
alternative is a read-only socket proxy such as `tecnativa/docker-socket-proxy`
in front of the socket.

## Tests

```bash
uv sync --group data-collector
uv run python -m unittest discover -s tests
```
