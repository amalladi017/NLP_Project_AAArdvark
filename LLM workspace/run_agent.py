# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
Orchestrator: run the whole experiment inside ONE host container.

    uv run run_agent.py build
    uv run run_agent.py solve --problem "../LLM inference/examples/two_sum_problem.json"
    uv run run_agent.py solve --problem <p.json> --backend gemini --model gemini-2.5-flash
    uv run run_agent.py down            # guaranteed total stop

Topology - Docker-in-Docker, so the cluster is a single host-level object:

    HOST
    |
    +-- aardvark-cluster              ONE container: the whole experiment
         |-- dockerd (inner daemon)
         |-- aardvark-mcp             the five MCP tools; holds solution.py
         |-- aardvark-agent           the LLM loop; no files, read-only rootfs
         +-- aardvark-sandbox         fresh per run_code; no network, sealed

Why this shape: the inner containers are registered with the INNER daemon, so
the host daemon never knows about them. Killing the outer container kills the
daemon that owns them, and they go with it - even under SIGKILL, where no
cleanup handler of ours could possibly run. Leaking is not representable
rather than merely unlikely. Verified: SIGKILL on the outer container leaves
no survivors.

The cost is --privileged on the outer container. That is a real privilege, but
it is attached to a disposable container running only dockerd - whereas the
previous design bind-mounted the HOST Docker socket into the long-lived MCP
container, which is the component handling untrusted model output. The host
socket is now never mounted at all.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
INFERENCE_PKG = PROJECT_ROOT / "LLM inference" / "aardvark_inference"
STATE_DIR = HERE / "state"
BUILD_DIR = HERE / ".agent-build"

SANDBOX_IMAGE = "python-stdlib-sandbox:latest"
AGENT_IMAGE = "aardvark-agent:latest"
MCP_IMAGE = "aardvark-mcp:latest"
ALL_IMAGES = (SANDBOX_IMAGE, MCP_IMAGE, AGENT_IMAGE)

# The outer container: one object whose death is the experiment's death.
CLUSTER_NAME = "aardvark-cluster"
CLUSTER_IMAGE = "docker:dind"
# Persists the inner daemon's image store, so the ~830MB of images is
# transferred once rather than on every run. Cached images are a convenience;
# the containment guarantee does not depend on this volume.
CACHE_VOLUME = "aardvark-dind-cache"

# The results database lives on its OWN host-level volume, deliberately
# outside the cluster: the cluster is disposable and state/ is wiped by
# --reset, but submitted answers have to accumulate across runs. Verified
# that a nested volume mount survives SIGKILL of the cluster.
RESULTS_VOLUME = "aardvark-results"
DB_FILENAME = "aardvark.db"

NETWORK = "aardvark-net"
MCP_NAME = "aardvark-mcp"
MCP_PORT = 8931

# Paths INSIDE the outer container. The inner daemon resolves bind-mount
# sources against the outer container's filesystem, so these are what the
# inner containers must be given - never the Windows host paths.
CLUSTER_STATE = "/cluster-state"
CLUSTER_PROBLEM = "/cluster-problem.json"
CLUSTER_RESULTS = "/cluster-results"


# --------------------------------------------------------------------------
# scrolling view
#
# The agent's monitor output is rendered into a fixed-height window that
# scrolls in place, instead of pushing the whole terminal upwards. The
# renderer lives HERE, on the host, rather than in the agent container: the
# container's output is a pipe, not a terminal, so cursor control has to be
# applied by whatever is actually attached to the console. Every line still
# goes to the log verbatim, so nothing is lost to the window's size.
# --------------------------------------------------------------------------
def enable_ansi_on_windows() -> None:
    """Turn on VT processing so ANSI cursor codes work in the console.

    Windows Terminal enables this itself, but the legacy console host does
    not, and there a pane would render as literal escape sequences.
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32           # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)         # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            kernel32.SetConsoleMode(
                handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)
    except Exception:
        pass        # worst case the pane degrades; the log is unaffected


class ScrollPane:
    """A fixed-height region of the terminal that scrolls its own contents."""

    def __init__(self, height: int, stream=sys.stdout) -> None:
        self.height = max(3, height)
        self.lines: collections.deque[str] = collections.deque(maxlen=self.height)
        self.stream = stream
        self.started = False

    def start(self) -> None:
        # Reserve the region by printing blank lines, so the redraw below has
        # somewhere to move the cursor back up into.
        self.stream.write("\n" * self.height)
        self.started = True
        self.redraw()

    def add(self, line: str) -> None:
        self.lines.append(line)
        if self.started:
            self.redraw()

    def redraw(self) -> None:
        width = max(20, shutil.get_terminal_size((100, 30)).columns - 1)
        chunks = ["\x1b[" + str(self.height) + "A"]     # cursor up, to the top
        for index in range(self.height):
            text = self.lines[index] if index < len(self.lines) else ""
            text = text.replace("\t", "    ").rstrip("\n")
            # Truncate rather than let the terminal wrap: a wrapped line would
            # occupy two rows and desynchronise the cursor arithmetic.
            if len(text) > width:
                text = text[:width - 3] + "..."
            chunks.append("\r\x1b[2K" + text + "\n")    # clear row, write, down
        self.stream.write("".join(chunks))
        self.stream.flush()

    def finish(self) -> None:
        """Leave the final contents on screen and move below the region."""
        if self.started:
            self.redraw()
            self.stream.write("\n")
            self.stream.flush()


def stream_agent_output(command: list[str], log_path: Path | None,
                        view: str) -> int:
    """Run the agent, log every line, and show it in the chosen view."""
    use_pane = (
        view == "pane"
        and sys.stdout.isatty()
        and os.environ.get("TERM") != "dumb"
    )
    if use_pane:
        enable_ansi_on_windows()
        rows = shutil.get_terminal_size((100, 30)).lines
        pane = ScrollPane(height=max(8, min(20, rows - 10)))
    else:
        pane = None

    log_file = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("a", encoding="utf-8", errors="replace")

    if pane is not None:
        print("  live view (last " + str(pane.height) + " lines; full detail in the log)")
        print("  " + "-" * 72)
        pane.start()

    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    try:
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.rstrip("\n")
            if log_file is not None:
                log_file.write(line + "\n")
                log_file.flush()
            if pane is not None:
                pane.add(line)
            else:
                print(line, flush=True)
    finally:
        process.wait()
        if pane is not None:
            pane.finish()
        if log_file is not None:
            log_file.close()
    return process.returncode


# --------------------------------------------------------------------------
# plumbing
# --------------------------------------------------------------------------
def need_docker() -> None:
    if shutil.which("docker") is None:
        sys.exit("error: docker not found on PATH.")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        sys.exit("error: the Docker engine is not running. Start Docker Desktop.")


def run(*args: str, check: bool = False, quiet: bool = False) -> subprocess.CompletedProcess:
    result = subprocess.run(args, capture_output=quiet, text=True)
    if check and result.returncode != 0:
        detail = (result.stderr or "").strip() if quiet else ""
        sys.exit("error: command failed: " + " ".join(args) + "\n" + detail)
    return result


def inner(*args: str, check: bool = False, quiet: bool = False) -> subprocess.CompletedProcess:
    """Run a docker command against the INNER daemon, inside the cluster."""
    return run("docker", "exec", CLUSTER_NAME, "docker", *args,
               check=check, quiet=quiet)


# --------------------------------------------------------------------------
# build (on the host; images are transferred into the cluster on demand)
# --------------------------------------------------------------------------
def stage_agent_context() -> Path:
    """Assemble the agent build context.

    Docker cannot COPY from outside the build context and aardvark_inference
    lives in a sibling directory, so the sources are gathered into one dir.
    """
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)
    shutil.copy2(HERE / "agent" / "Dockerfile", BUILD_DIR / "Dockerfile")
    shutil.copy2(HERE / "agent" / "agent_loop.py", BUILD_DIR / "agent_loop.py")
    if INFERENCE_PKG.is_dir():
        shutil.copytree(INFERENCE_PKG, BUILD_DIR / "aardvark_inference",
                        ignore=shutil.ignore_patterns("__pycache__"))
    else:
        (BUILD_DIR / "aardvark_inference").mkdir()
        (BUILD_DIR / "aardvark_inference" / "__init__.py").write_text("", encoding="utf-8")
    return BUILD_DIR


def stage_mcp_context() -> Path:
    """Same idea for the MCP image: its Dockerfile plus mcp_server.py."""
    staging = HERE / ".mcp-build"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    shutil.copy2(HERE / "mcp" / "Dockerfile", staging / "Dockerfile")
    shutil.copy2(HERE / "mcp_server.py", staging / "mcp_server.py")
    return staging


def cmd_build(ns: argparse.Namespace) -> int:
    need_docker()
    print("[1/3] exec sandbox " + SANDBOX_IMAGE)
    if run("docker", "build", "--tag", SANDBOX_IMAGE, str(HERE)).returncode != 0:
        return 1

    print("\n[2/3] MCP server " + MCP_IMAGE)
    context = stage_mcp_context()
    rc = run("docker", "build", "--tag", MCP_IMAGE, str(context)).returncode
    shutil.rmtree(context, ignore_errors=True)
    if rc != 0:
        return rc

    print("\n[3/3] agent " + AGENT_IMAGE)
    context = stage_agent_context()
    rc = run("docker", "build", "--tag", AGENT_IMAGE, str(context)).returncode
    shutil.rmtree(context, ignore_errors=True)
    if rc != 0:
        return rc

    # A rebuild makes whatever is cached inside the cluster stale.
    if not ns.keep_cache:
        run("docker", "volume", "rm", "--force", CACHE_VOLUME, quiet=True)
        print("\ncleared the cluster image cache so the new images are used")
    print("\nAll three images built. Try:\n  uv run run_agent.py solve "
          "--problem \"../LLM inference/examples/two_sum_problem.json\"")
    return 0


# --------------------------------------------------------------------------
# the cluster
# --------------------------------------------------------------------------
def cluster_running() -> bool:
    out = run("docker", "ps", "--filter", "name=^" + CLUSTER_NAME + "$",
              "--format", "{{.Names}}", quiet=True).stdout.strip()
    return out == CLUSTER_NAME


def start_cluster(problem: Path) -> None:
    """Start the outer container: a private Docker daemon holding everything."""
    run("docker", "rm", "--force", CLUSTER_NAME, quiet=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    run("docker", "volume", "create", RESULTS_VOLUME, check=True, quiet=True)

    print("starting " + CLUSTER_NAME + " (one container, the whole cluster)")
    run(
        "docker", "run", "--detach", "--name", CLUSTER_NAME,
        # Required to run a Docker daemon inside a container. Contained to
        # this disposable container; the HOST socket is never mounted.
        "--privileged",
        # Inner daemon's image store, cached across runs.
        "--mount", "type=volume,source=" + CACHE_VOLUME + ",target=/var/lib/docker",
        # Artifacts: host dir -> outer container -> inner containers. Nested
        # bind mounts propagate, so solution.py and the transcript appear on
        # the host live while the run is in flight.
        "--mount", "type=bind,source=" + str(STATE_DIR) + ",target=" + CLUSTER_STATE,
        "--mount", "type=bind,source=" + str(problem.resolve())
                   + ",target=" + CLUSTER_PROBLEM + ",readonly",
        # Durable results volume, passed through to the MCP container below.
        "--mount", "type=volume,source=" + RESULTS_VOLUME
                   + ",target=" + CLUSTER_RESULTS,
        CLUSTER_IMAGE,
        check=True, quiet=True,
    )


def wait_for_inner_daemon(timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if inner("info", quiet=True).returncode == 0:
            return
        status = run("docker", "inspect", "-f", "{{.State.Status}}", CLUSTER_NAME,
                     quiet=True).stdout.strip()
        if status in {"exited", "dead"}:
            logs = run("docker", "logs", CLUSTER_NAME, quiet=True)
            sys.exit("error: the cluster container exited during startup:\n"
                     + (logs.stdout or "") + (logs.stderr or ""))
        time.sleep(0.5)
    sys.exit("error: the inner Docker daemon did not start within "
             + str(int(timeout)) + "s")


def ensure_images_inside() -> None:
    """Transfer any missing images into the inner daemon.

    `docker save | docker load` streams the image through this process. It is
    the slow part of a cold start (~830MB for all three), which is why the
    inner image store lives on a named volume: warm starts skip this entirely.
    """
    missing = [
        image for image in ALL_IMAGES
        if inner("image", "inspect", image, quiet=True).returncode != 0
    ]
    if not missing:
        print("all images already cached inside the cluster")
        return

    print("transferring " + str(len(missing)) + " image(s) into the cluster "
          "(cold start; cached for next time)")
    for image in missing:
        print("  loading " + image + " ...")
        save = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
        load = subprocess.Popen(
            ["docker", "exec", "-i", CLUSTER_NAME, "docker", "load"],
            stdin=save.stdout, stdout=subprocess.DEVNULL,
        )
        if save.stdout:
            save.stdout.close()      # let `save` see EPIPE if `load` dies
        load.communicate()
        save.wait()
        if load.returncode != 0:
            sys.exit("error: failed to load " + image + " into the cluster")


def clear_stale_inner_containers() -> None:
    """Remove container records left over from a previous cluster.

    The image cache volume is the inner daemon's whole /var/lib/docker, which
    holds container records as well as images. Those records survive the
    cluster's death, so a warm start finds a stopped `aardvark-mcp` still
    holding its name. They are only records - nothing is running, because the
    daemon that owned them died - but the names have to be freed.
    """
    for name in (MCP_NAME, "aardvark-sandbox"):
        inner("rm", "--force", name, quiet=True)
    inner("container", "prune", "--force", quiet=True)


def start_mcp_inside(reset: bool) -> None:
    """Start the MCP server on the inner network."""
    inner("network", "create", NETWORK, quiet=True)   # idempotent enough
    command = [
        "run", "--detach", "--name", MCP_NAME, "--network", NETWORK,
        "--mount", "type=bind,source=" + CLUSTER_STATE + ",target=/state",
        "--mount", "type=bind,source=" + CLUSTER_PROBLEM
                   + ",target=/problem.json,readonly",
        # The results volume, re-bound from the outer container. Writes land
        # on the host volume and survive the cluster being destroyed.
        "--mount", "type=bind,source=" + CLUSTER_RESULTS + ",target=/results",
        # The INNER daemon's socket. Inside the outer container this path is
        # the inner dockerd's socket, so the MCP server drives the inner
        # daemon only - it has no route to the host daemon.
        "--mount", "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
        # Mount sources for the sandbox are resolved by the inner daemon
        # against the OUTER container's filesystem, so hand it that path.
        "--env", "AARDVARK_MOUNT_SOURCE=" + CLUSTER_STATE,
        "--env", "AARDVARK_ALLOWED_HOSTS=" + MCP_NAME,
        "--env", "AARDVARK_STATE_DIR=/state",
        "--env", "AARDVARK_DB_PATH=/results/" + DB_FILENAME,
        MCP_IMAGE,
        "--problem", "/problem.json",
        "--host", "0.0.0.0", "--port", str(MCP_PORT),
    ]
    if reset:
        command.append("--reset")
    inner(*command, check=True, quiet=True)


def wait_for_mcp(timeout: float = 45.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        logs = inner("logs", MCP_NAME, quiet=True)
        output = (logs.stdout or "") + (logs.stderr or "")
        if "aardvark MCP server:" in output:
            return
        status = inner("inspect", "-f", "{{.State.Status}}", MCP_NAME,
                       quiet=True).stdout.strip()
        if status in {"exited", "dead"}:
            sys.exit("error: the MCP container exited during startup:\n" + output)
        time.sleep(0.5)
    sys.exit("error: the MCP server did not report readiness in time")


def stop_cluster(quiet: bool = False) -> None:
    """The total stop: one container, one command, nothing can survive it."""
    if not quiet:
        print("stopping " + CLUSTER_NAME)
    run("docker", "rm", "--force", CLUSTER_NAME, quiet=True)


# --------------------------------------------------------------------------
# solve
# --------------------------------------------------------------------------
def read_dotenv_key() -> str | None:
    """Pick GEMINI_API_KEY out of a project-root .env, matching backends.py."""
    for candidate in (PROJECT_ROOT / ".env", HERE / ".env"):
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_API_KEY"):
                _, _, value = line.partition("=")
                return value.strip().strip("'\"") or None
    return None


def cmd_solve(ns: argparse.Namespace) -> int:
    need_docker()
    problem = Path(ns.problem)
    if not problem.is_file():
        sys.exit("error: no such problem file: " + str(problem))

    inference_payload = None
    if ns.backend == "precomputed":
        if not ns.inference_result:
            sys.exit("error: precomputed backend requires --inference-result")
        result = json.loads(Path(ns.inference_result).read_text(encoding="utf-8"))
        question = json.loads(problem.read_text(encoding="utf-8-sig"))
        if result.get("status") != "completed" or result.get("problem_id") != question.get("id"):
            sys.exit("error: inference result is incomplete or belongs to another problem")
        code = (result.get("generation") or {}).get("generated_code")
        if not isinstance(code, str) or not code.strip():
            sys.exit("error: inference result has no generated code")
        examples = (json.loads(Path(ns.evaluation_tests).read_text(encoding="utf-8"))
                    if ns.evaluation_tests else question.get("examples") or [])
        if not isinstance(examples, list) or any(
            not isinstance(item, dict) or
            not isinstance(item.get("input"), str) or
            not isinstance(item.get("output"), str) for item in examples
        ):
            sys.exit("error: problem examples must have string input and output")
        inference_payload = json.dumps({
            "code": code, "examples": examples, "fingerprint": result["fingerprint"],
            "test_kind": "official_test" if ns.evaluation_tests else "example",
        }, ensure_ascii=True)

    started = time.monotonic()
    start_cluster(problem)
    try:
        wait_for_inner_daemon()
        print("inner Docker daemon is up")
        clear_stale_inner_containers()
        ensure_images_inside()
        start_mcp_inside(ns.reset)
        wait_for_mcp()
        print("MCP server is up on the cluster's private network")
        print("cluster ready in " + str(round(time.monotonic() - started, 1)) + "s\n")

        agent_cmd = [
            "run", "--rm", "--network", NETWORK,
            # No bind mounts at all and an immutable root filesystem: the model
            # has no files to read or write, only MCP tools.
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "256",
            "--memory", "1g",
            "--cpus", "1.0",
            "--env", "AARDVARK_MCP_URL=http://" + MCP_NAME + ":" + str(MCP_PORT) + "/mcp",
        ]
        if inference_payload is not None:
            env_file = STATE_DIR / "inference_payload.env"
            env_file.write_text("AARDVARK_INFERENCE_PAYLOAD=" + inference_payload + "\n", encoding="utf-8")
            agent_cmd += ["--env-file", CLUSTER_STATE + "/inference_payload.env"]
        if ns.backend == "gemini":
            key = os.getenv("GEMINI_API_KEY") or read_dotenv_key()
            if not key:
                sys.exit("error: GEMINI_API_KEY not set (environment or .env)")
            agent_cmd += ["--env", "GEMINI_API_KEY=" + key]
        agent_cmd += [
            AGENT_IMAGE,
            "--backend", ns.backend,
            "--model", ns.model,
            "--max-turns", str(ns.max_turns),
        ]
        if ns.quiet:
            agent_cmd.append("--quiet")

        # Streamed through our own reader so the output can be rendered as a
        # scrolling window while every line is still written to the log.
        rc = stream_agent_output(
            ["docker", "exec", CLUSTER_NAME, "docker", *agent_cmd],
            Path(ns.log) if ns.log else None,
            "plain" if ns.quiet else ns.view,
        )
    finally:
        if ns.keep_cluster:
            print("\n(leaving " + CLUSTER_NAME + " up; "
                  "`run_agent.py down` for a total stop)")
        else:
            stop_cluster()

    submission = STATE_DIR / "submission.json"
    print("\n--- result ---")
    if submission.is_file():
        data = json.loads(submission.read_text(encoding="utf-8"))
        print("submitted after " + str(data.get("run_count")) + " run(s), "
              + str(data.get("write_count")) + " write(s)")
        print("reasoning: " + str(data.get("reasoning"))[:400])
        print("solution saved at " + str(STATE_DIR / "solution.py"))
    else:
        print("no answer was confirmed (submit_answer was never accepted)")
    print("transcript: " + str(STATE_DIR / "transcript.jsonl"))
    return rc


def cmd_down(ns: argparse.Namespace) -> int:
    need_docker()
    stop_cluster()
    if ns.purge_cache:
        run("docker", "volume", "rm", "--force", CACHE_VOLUME, quiet=True)
        print("removed the cluster image cache volume " + CACHE_VOLUME)
    print("cluster stopped. Nothing from the experiment can still be running:\n"
          "  the inner daemon owned every container, and it died with the cluster.")
    return 0


# Runs inside a throwaway container that has the results volume mounted. The
# volume is a Linux volume, so it is not directly readable from the Windows
# host; borrowing the MCP image (which has python3, hence sqlite3) is cheaper
# than copying the database out.
QUERY_SCRIPT = r"""
import sqlite3, sys, os
db = "/results/aardvark.db"
if not os.path.exists(db):
    print("no database yet at " + db + " - run an experiment first")
    sys.exit(0)
full = len(sys.argv) > 1 and sys.argv[1] == "full"
limit = 1 if full else 20
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT * FROM submissions ORDER BY id DESC LIMIT ?", (limit,)
).fetchall()
total = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
if not rows:
    print("the database exists but holds no submissions yet")
    sys.exit(0)
print(str(total) + " submission(s) stored\n")
for row in rows:
    print("#" + str(row["id"]) + "  " + str(row["submitted_at"]))
    print("  problem:   " + str(row["problem_id"]) + " - " + str(row["problem_title"]))
    print("  code:      " + str(row["code_lines"]) + " lines, sha "
          + str(row["code_sha256"])[:12])
    print("  attempts:  " + str(row["write_count"]) + " write(s), "
          + str(row["run_count"]) + " run(s)")
    print("  reasoning: " + (str(row["reasoning"])[:100] or "(none)"))
    if full:
        print("  --- code ---")
        for i, line in enumerate(str(row["code"]).rstrip("\n").split("\n"), 1):
            print("  " + str(i).rjust(3) + " | " + line)
        print("  ------------")
    print()
"""


def cmd_results(ns: argparse.Namespace) -> int:
    """Show what the results volume holds."""
    need_docker()
    exists = run("docker", "volume", "ls", "--format", "{{.Name}}",
                 quiet=True).stdout.split()
    if RESULTS_VOLUME not in exists:
        print("no results volume yet (" + RESULTS_VOLUME
              + "); run an experiment first")
        return 0
    args = ["full"] if ns.full else []
    return run(
        "docker", "run", "--rm",
        "--mount", "type=volume,source=" + RESULTS_VOLUME + ",target=/results,readonly",
        "--entrypoint", "python3", MCP_IMAGE, "-c", QUERY_SCRIPT, *args,
    ).returncode


def cmd_status(_: argparse.Namespace) -> int:
    need_docker()
    print("cluster:")
    if cluster_running():
        up = run("docker", "ps", "--filter", "name=^" + CLUSTER_NAME + "$",
                 "--format", "{{.Status}}", quiet=True).stdout.strip()
        print("  [up] " + CLUSTER_NAME + "  " + up)
        print("\n  containers inside:")
        listing = inner("ps", "--format", "    {{.Names}}  {{.Status}}  <- {{.Image}}",
                        quiet=True).stdout.strip()
        print(listing if listing else "    (none)")
    else:
        print("  (not running)  " + CLUSTER_NAME)
    return 0


# --------------------------------------------------------------------------
def main() -> int:
    # Docker output can contain Unicode problem text that a Windows legacy
    # console encoding cannot print. Keep the streamed JSON/log intact.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Aardvark sandboxed agent orchestrator")
    sub = ap.add_subparsers(dest="command", required=True)

    b = sub.add_parser("build", help="build all three images on the host")
    b.add_argument("--keep-cache", action="store_true",
                   help="do not clear the cluster's cached copies of the images")
    b.set_defaults(func=cmd_build)

    p = sub.add_parser("solve", help="run the agent against one problem")
    p.add_argument("--problem", required=True, help="problem JSON file")
    p.add_argument("--backend", choices=("mock", "gemini", "precomputed"), default="mock")
    p.add_argument("--inference-result", help="completed aardvark_inference JSON for precomputed backend")
    p.add_argument("--evaluation-tests", help="local test cases for the precomputed backend; never sent to the model")
    p.add_argument("--model", default="gemini-2.5-flash")
    p.add_argument("--max-turns", type=int, default=20)
    p.add_argument("--reset", action="store_true", help="clear state/ first")
    p.add_argument("--keep-cluster", action="store_true",
                   help="leave the cluster up afterwards, to inspect it")
    p.add_argument("--quiet", action="store_true",
                   help="suppress the agent's human-readable monitor; JSON only")
    p.add_argument("--view", choices=("pane", "plain"), default="pane",
                   help="pane: a fixed-height scrolling window (default). "
                        "plain: ordinary scrolling output, for logs and CI")
    p.add_argument("--log", default=None,
                   help="append the agent's full output to this file")
    p.set_defaults(func=cmd_solve)

    d = sub.add_parser("down", help="total stop: remove the cluster container")
    d.add_argument("--purge-cache", action="store_true",
                   help="also delete the cached inner image store")
    d.set_defaults(func=cmd_down)

    sub.add_parser("status", help="show the cluster and what is inside it").set_defaults(
        func=cmd_status)

    r = sub.add_parser("results", help="show submissions stored on the results volume")
    r.add_argument("--full", action="store_true",
                   help="print the stored code of the most recent submission")
    r.set_defaults(func=cmd_results)

    ns = ap.parse_args()
    return ns.func(ns)


if __name__ == "__main__":
    raise SystemExit(main())
