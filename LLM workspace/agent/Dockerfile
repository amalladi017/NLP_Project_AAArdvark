# The agent container: runs the LLM inference loop.
#
# Unlike the exec sandbox this one DOES have network, because it has to reach
# the model API and the MCP server. What it does not have is any filesystem it
# can affect: it is run with --read-only and zero bind mounts, so the model has
# no files to read or write. Its only lever on the world is an MCP tool call.
FROM python:3.12-slim

# uv is the package manager for this project (not bare pip).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# --system installs into the image's interpreter; no venv indirection needed
# in a container that exists only to run this one process.
RUN uv pip install --system --no-cache \
      "mcp>=1.2" \
      "google-genai>=1.0" \
 && rm -rf /root/.cache

# Bake the agent code and the existing aardvark_inference package into the
# image. Baked-in code is not a mount: there is nothing here the model can
# reach, since it only ever sees MCP tool results.
WORKDIR /app
COPY agent_loop.py /app/agent_loop.py
COPY aardvark_inference /app/aardvark_inference

RUN useradd --create-home --shell /bin/bash agent
USER agent

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONPATH=/app

ENTRYPOINT ["python3", "/app/agent_loop.py"]
CMD ["--backend", "mock"]
