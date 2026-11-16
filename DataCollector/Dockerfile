FROM python:3.12-slim

# uv, not pip (repo convention). Pinned to the version used on the host.
COPY --from=ghcr.io/astral-sh/uv:0.11.25 /uv /usr/local/bin/uv

WORKDIR /app
# Keep in step with the `data-collector` group in the root pyproject.toml.
RUN uv pip install --system --no-cache "docker>=7"
COPY datacollector /app/datacollector

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1
# Runs as root on purpose: /var/run/docker.sock is root-owned. run_collector.py
# compensates with --cap-drop ALL, a read-only root filesystem and no network.
ENTRYPOINT ["python3", "-m", "datacollector"]
CMD ["collect"]
