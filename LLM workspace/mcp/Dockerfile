# The MCP server container: the only component that may touch files or Docker.
#
# This is TRUSTED code. The model never executes here - it only sends tool
# calls over MCP, and the five tools are the entire surface. That matters,
# because this container needs the Docker socket to start sandbox containers,
# and socket access is equivalent to root on the host.
#
# What keeps that acceptable:
#   - no model-controlled value is ever interpolated into a docker argument;
#     write_code takes source text, run_code takes stdin, and both are passed
#     as data (a file write, and a pipe) rather than as command arguments
#   - the container publishes no ports to the host; it is reachable only on a
#     private Docker network shared with the agent
#   - it holds exactly one writable directory, the state dir
FROM python:3.12-slim

# The Docker CLI, taken from the official image rather than installed with a
# package manager, so this image keeps no apt state.
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

# uv is this project's package manager.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN uv pip install --system --no-cache "mcp>=2,<3" \
 && rm -rf /root/.cache

WORKDIR /app
COPY mcp_server.py /app/mcp_server.py

# Runs as root: the Docker socket is root-owned, and the host's `docker` group
# id is not knowable at build time. The container has no other privileges and
# no published ports.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AARDVARK_STATE_DIR=/state

ENTRYPOINT ["python3", "/app/mcp_server.py"]
