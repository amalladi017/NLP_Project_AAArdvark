FROM python:3.12-slim

# uv, not pip (repo convention). Pinned to the version used on the host.
COPY --from=ghcr.io/astral-sh/uv:0.11.25 /uv /usr/local/bin/uv

WORKDIR /app
# Keep in step with the `data-viewer` group in the root pyproject.toml.
RUN uv pip install --system --no-cache "bigopy>=0.1"
COPY dataviewer /app/dataviewer

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1
# `text` runs unprivileged (run_viewer.py sets --user nobody); `report` needs to
# write into the run directory, so it runs as root with all capabilities dropped,
# no network and a read-only root filesystem. No Docker socket is mounted. The
# GUI (run_viewer.py gui) runs natively on the host, not in this container.
ENTRYPOINT ["python3", "-m", "dataviewer"]
CMD ["text"]
