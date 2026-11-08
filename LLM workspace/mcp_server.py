# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2,<3"]
# ///
"""
Aardvark MCP server - the ONLY bridge between the LLM and the outside world.

The model gets exactly five tools and nothing else:

  get_question()        read the problem statement it must solve
  write_code(code)      overwrite the single solution file
  read_code()           read that single solution file back
  run_code(stdin)       execute it in the locked-down sandbox container
  submit_answer(...)    signal that it is confident in its answer

This server runs on the HOST, not inside the agent container, because
run_code has to invoke "docker run" - a privilege we deliberately keep away
from the agent. The agent reaches these tools over HTTP on loopback only.

Usage:
    uv run mcp_server.py --problem <problem.json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

HERE = Path(__file__).resolve().parent

# Where this process reads and writes the solution file. On the host that is
# ./state; inside the MCP container it is /state.
STATE_DIR = Path(os.environ.get("AARDVARK_STATE_DIR") or (HERE / "state"))

# The path the HOST Docker daemon must bind-mount to give the sandbox that
# same directory. This is NOT always the same as STATE_DIR: when this server
# runs in a container, it asks the host daemon to start a *sibling* container,
# and the daemon resolves mount sources on the host filesystem - not inside
# this container. So /state would silently resolve to a nonexistent host path.
# run_agent.py passes the real host path in this variable.
SANDBOX_MOUNT_SOURCE = os.environ.get("AARDVARK_MOUNT_SOURCE") or str(STATE_DIR)

# The results database, on a volume that outlives the cluster. STATE_DIR is
# wiped by --reset between runs; this is the durable record.
DB_PATH = Path(os.environ.get("AARDVARK_DB_PATH") or (HERE / "state" / "aardvark.db"))

SOLUTION_NAME = "solution.py"          # the ONE file the model may write
SOLUTION_PATH = STATE_DIR / SOLUTION_NAME
TRANSCRIPT_PATH = STATE_DIR / "transcript.jsonl"
SANDBOX_IMAGE = os.environ.get("AARDVARK_SANDBOX_IMAGE", "python-stdlib-sandbox:latest")

# Exactly one sandbox runs at a time, so it gets a fixed name: cleanup becomes
# exact, and Docker refuses a second concurrent one.
SANDBOX_NAME = os.environ.get("AARDVARK_SANDBOX_NAME", "aardvark-sandbox")

MAX_CODE_BYTES = 256 * 1024            # cap on a single write
MAX_STDIN_BYTES = 256 * 1024
MAX_OUTPUT_CHARS = 20_000              # truncate what we hand back to the model
RUN_TIMEOUT_SECONDS = 10

# Populated by main(); module level so the tool functions can see it.
STATE: dict = {
    "problem": {},
    "run_count": 0,
    "write_count": 0,
    "submitted": None,
}

mcp = MCPServer("aardvark-sandbox")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def log(event: str, **fields) -> None:
    """Append one line to the transcript so a run is auditable afterwards."""
    record = {"ts": datetime.now(timezone.utc).isoformat(), "event": event}
    record.update(fields)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with TRANSCRIPT_PATH.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
# results database
#
# SQLite: one file on a Docker volume, driven entirely from the standard
# library, no server to run or supervise. The schema is deliberately wider
# than today's requirement so later fields (scores, test results, token
# counts) are additions rather than migrations of existing columns.
# --------------------------------------------------------------------------
SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    submitted_at   TEXT    NOT NULL,   -- UTC ISO-8601, when the model confirmed
    problem_id     TEXT,
    problem_title  TEXT,
    code           TEXT    NOT NULL,   -- the agent's answer, verbatim
    code_sha256    TEXT,               -- dedupe / compare identical answers
    code_lines     INTEGER,
    reasoning      TEXT,               -- the model's stated justification
    run_count      INTEGER,            -- how many times it executed its code
    write_count    INTEGER             -- how many revisions it made
);

CREATE INDEX IF NOT EXISTS idx_submissions_problem
    ON submissions (problem_id);
"""


def db_connect() -> "sqlite3.Connection":
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(DB_PATH), timeout=15)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db() -> None:
    """Create the schema if absent. Safe to call on every startup."""
    with db_connect() as connection:
        connection.executescript(SCHEMA_SQL)
        connection.execute(
            "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )


def record_submission(code: str, reasoning: str, submitted_at: str) -> int:
    """Store one confirmed answer. Returns the new row id."""
    problem = STATE["problem"]
    with db_connect() as connection:
        cursor = connection.execute(
            "INSERT INTO submissions ("
            "  submitted_at, problem_id, problem_title, code, code_sha256,"
            "  code_lines, reasoning, run_count, write_count"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                submitted_at,
                problem.get("id"),
                problem.get("title"),
                code,
                hashlib.sha256(code.encode("utf-8")).hexdigest(),
                len(code.rstrip("\n").split("\n")),
                reasoning,
                STATE["run_count"],
                STATE["write_count"],
            ),
        )
        return int(cursor.lastrowid or 0)


def clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated, " + str(len(text) - limit) + " more chars]"


def sandbox_flags() -> list[str]:
    """Same lockdown as sandbox.py, with state/ mounted read-only."""
    return [
        "--rm",
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "128",
        "--memory", "512m",
        "--cpus", "1.0",
        "--workdir", "/workspace",
        # SANDBOX_MOUNT_SOURCE, not STATE_DIR: see the comment on its definition.
        "--mount", "type=bind,source=" + SANDBOX_MOUNT_SOURCE + ",target=/workspace,readonly",
    ]


# --------------------------------------------------------------------------
# the five tools
# --------------------------------------------------------------------------
@mcp.tool()
def get_question() -> str:
    """Read the programming problem you must solve.

    Returns the full problem statement: title, description, input and output
    formats, limits, and any worked examples.
    """
    problem = STATE["problem"]
    parts = [
        "Problem ID: " + str(problem.get("id", "unknown")),
        "Title: " + str(problem.get("title", "")),
        "Description:\n" + problem.get("description", ""),
        "Input format:\n" + problem.get("input_format", ""),
        "Output format:\n" + problem.get("output_format", ""),
    ]
    if problem.get("time_limit") is not None:
        parts.append("Time limit (seconds): " + str(problem["time_limit"]))
    if problem.get("memory_limit") is not None:
        parts.append("Memory limit (MB): " + str(problem["memory_limit"]))
    for i, example in enumerate(problem.get("examples") or [], start=1):
        parts.append(
            "Example " + str(i) + " input:\n" + example.get("input", "")
            + "\nExample " + str(i) + " output:\n" + example.get("output", "")
        )
    log("get_question")
    return "\n\n".join(parts)


@mcp.tool()
def write_code(code: str) -> str:
    """Write Python source into the single solution file, replacing its contents.

    There is exactly one file and you cannot choose its name or create others.

    The sandbox allows computation plus stdin/stdout, and nothing else:
      - read input with input() or sys.stdin; write answers with print()
      - only pure-computation stdlib modules work (math, collections,
        itertools, functools, heapq, bisect, re, decimal, fractions, ...)
      - there is NO pip and no third-party package
      - file access is disabled: open(), pathlib reads and os.listdir all fail
      - process and network access is disabled: subprocess, socket, ctypes,
        os.system and os.popen are unavailable
    Code that tries any of those raises SandboxViolation.

    Args:
        code: the complete Python 3 source for the solution.
    """
    if not isinstance(code, str) or not code.strip():
        return "ERROR: refusing to write empty code."
    encoded = code.encode("utf-8")
    if len(encoded) > MAX_CODE_BYTES:
        return "ERROR: code is " + str(len(encoded)) + " bytes; limit is " + str(MAX_CODE_BYTES) + "."

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    # Atomic replace so a half-written file can never be executed.
    temp = SOLUTION_PATH.with_name(SOLUTION_NAME + ".tmp")
    temp.write_text(code, encoding="utf-8", newline="\n")
    temp.replace(SOLUTION_PATH)
    STATE["write_count"] += 1
    log("write_code", bytes=len(encoded), write_count=STATE["write_count"])

    # Report a syntax error immediately - cheaper than making the model run it.
    try:
        compile(code, SOLUTION_NAME, "exec")
    except SyntaxError as exc:
        return (
            "Wrote " + str(len(encoded)) + " bytes to " + SOLUTION_NAME
            + ", but it has a SyntaxError on line " + str(exc.lineno) + ": " + str(exc.msg)
        )
    return "Wrote " + str(len(encoded)) + " bytes to " + SOLUTION_NAME + ". It parses as valid Python."


@mcp.tool()
def read_code() -> str:
    """Read back the current contents of the single solution file."""
    if not SOLUTION_PATH.is_file():
        log("read_code", exists=False)
        return SOLUTION_NAME + " does not exist yet. Call write_code first."
    text = SOLUTION_PATH.read_text(encoding="utf-8")
    log("read_code", exists=True, bytes=len(text.encode("utf-8")))
    numbered = "\n".join(
        str(i).rjust(4) + " | " + line
        for i, line in enumerate(text.splitlines(), 1)
    )
    return clip(numbered)


@mcp.tool()
def run_code(stdin: str = "") -> str:
    """Execute the solution file in the sandbox and return what it printed.

    The sandbox has no network and no installable packages; only the Python
    standard library is available. Execution is killed after a timeout.

    Args:
        stdin: text piped to the program's standard input.
    """
    if not SOLUTION_PATH.is_file():
        return "ERROR: " + SOLUTION_NAME + " does not exist yet. Call write_code first."
    if not isinstance(stdin, str):
        return "ERROR: stdin must be a string."
    payload = stdin.encode("utf-8")
    if len(payload) > MAX_STDIN_BYTES:
        return "ERROR: stdin is " + str(len(payload)) + " bytes; limit is " + str(MAX_STDIN_BYTES) + "."

    STATE["run_count"] += 1
    # The image's entrypoint is the sealed runner (runner.py), which installs
    # the audit hook before executing anything. We override the entrypoint to
    # timeout(1) so the wall clock is enforced inside the container too, then
    # hand it back the runner - untrusted code is never launched directly.
    #
    # The fixed --name does two jobs. It makes cleanup exact (the emergency
    # stop removes one known name rather than guessing by image), and Docker
    # itself then enforces that only one sandbox runs at a time: a second
    # concurrent run_code fails on the name conflict instead of quietly
    # starting a second executor.
    command = ["docker", "run", "-i", "--name", SANDBOX_NAME,
               "--entrypoint", "timeout"] + sandbox_flags() + [
        SANDBOX_IMAGE,
        "-s", "KILL", str(RUN_TIMEOUT_SECONDS),
        "python3", "/opt/runner.py", "/workspace/" + SOLUTION_NAME,
    ]
    try:
        completed = subprocess.run(
            command, input=payload, capture_output=True,
            timeout=RUN_TIMEOUT_SECONDS + 20,   # outer guard around docker itself
        )
        if completed.returncode == 125 and b"already in use" in completed.stderr:
            # A previous sandbox was orphaned (its client was killed mid-run).
            # Safe to clear: by design only one sandbox exists at a time.
            subprocess.run(["docker", "rm", "--force", SANDBOX_NAME],
                           capture_output=True)
            completed = subprocess.run(
                command, input=payload, capture_output=True,
                timeout=RUN_TIMEOUT_SECONDS + 20,
            )
    except subprocess.TimeoutExpired:
        # The container outlived its client; remove it so the next run is clean.
        subprocess.run(["docker", "rm", "--force", SANDBOX_NAME], capture_output=True)
        log("run_code", run_count=STATE["run_count"], outcome="timeout")
        return (
            "TIMEOUT: execution exceeded " + str(RUN_TIMEOUT_SECONDS)
            + "s and was killed. Your solution is probably too slow, "
            "or it is waiting for more input than you supplied."
        )
    except FileNotFoundError:
        return "ERROR: docker is unavailable on the host running the MCP server."

    out = completed.stdout.decode("utf-8", errors="replace")
    err = completed.stderr.decode("utf-8", errors="replace")
    log("run_code", run_count=STATE["run_count"], exit_code=completed.returncode,
        stdout_bytes=len(out), stderr_bytes=len(err))

    if completed.returncode == 137:
        return ("TIMEOUT: killed after " + str(RUN_TIMEOUT_SECONDS)
                + "s. Your solution is too slow or is blocked reading input.")

    sections = ["exit_code: " + str(completed.returncode)]
    sections.append("stdout:\n" + (clip(out) if out.strip() else "(empty)"))
    if err.strip():
        sections.append("stderr:\n" + clip(err))
    return "\n\n".join(sections)


@mcp.tool()
def submit_answer(reasoning: str = "") -> str:
    """Confirm that the current solution file is your final answer.

    Call this only after run_code shows the solution producing correct output
    for the examples. This ends the session; no further edits are possible.

    Args:
        reasoning: a brief note on why you believe the solution is correct.
    """
    if not SOLUTION_PATH.is_file():
        return "ERROR: cannot submit - " + SOLUTION_NAME + " does not exist."
    if STATE["run_count"] == 0:
        return "ERROR: cannot submit before running your code at least once with run_code."

    code = SOLUTION_PATH.read_text(encoding="utf-8")
    submitted_at = datetime.now(timezone.utc).isoformat()
    STATE["submitted"] = {
        "reasoning": reasoning,
        "code": code,
        "run_count": STATE["run_count"],
        "write_count": STATE["write_count"],
        "submitted_at": submitted_at,
    }
    log("submit_answer", reasoning=reasoning, run_count=STATE["run_count"])
    (STATE_DIR / "submission.json").write_text(
        json.dumps(STATE["submitted"], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # Durable record on the results volume. A database failure must not look
    # like a successful submission, so it is reported rather than swallowed -
    # but the answer itself is already confirmed either way.
    try:
        row_id = record_submission(code, reasoning, submitted_at)
        log("db_insert", table="submissions", row_id=row_id)
        stored = "Stored as submissions row " + str(row_id) + "."
    except sqlite3.Error as exc:
        log("db_error", error=str(exc))
        print("WARNING: could not write the submission to " + str(DB_PATH)
              + ": " + str(exc), file=sys.stderr)
        stored = ("WARNING: the answer was accepted but could NOT be written "
                  "to the results database (" + type(exc).__name__ + ").")

    return ("Answer confirmed and recorded. " + stored
            + " The session is complete; stop calling tools.")


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(
        description="Aardvark MCP server (five sandbox tools)",
    )
    ap.add_argument("--problem", required=True, type=Path, help="One problem JSON file")
    ap.add_argument("--host", default="127.0.0.1", help="Bind address (loopback by default)")
    ap.add_argument("--port", type=int, default=8931)
    ap.add_argument("--transport", choices=("streamable-http", "stdio"),
                    default="streamable-http")
    ap.add_argument("--reset", action="store_true",
                    help="Clear state/ (solution file, transcript) before starting")
    args = ap.parse_args()

    try:
        problem = json.loads(args.problem.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        ap.error("cannot read problem: " + str(exc))
    if not isinstance(problem, dict) or not problem.get("description"):
        ap.error("problem JSON must be an object with a 'description'")
    STATE["problem"] = problem

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if args.reset:
        # Note the database is NOT reset: state/ is per-run scratch, the
        # results volume accumulates across runs.
        for stale in (SOLUTION_PATH, TRANSCRIPT_PATH, STATE_DIR / "submission.json"):
            stale.unlink(missing_ok=True)

    # Create the schema up front, so a broken database surfaces at startup
    # rather than at the moment an answer would have been saved.
    try:
        init_db()
    except sqlite3.Error as exc:
        sys.exit("error: cannot open the results database at "
                 + str(DB_PATH) + ": " + str(exc))
    print("results database: " + str(DB_PATH), file=sys.stderr)

    print(
        "aardvark MCP server: problem=" + str(problem.get("id"))
        + " transport=" + args.transport
        + " " + args.host + ":" + str(args.port),
        file=sys.stderr,
    )
    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return 0

    # The SDK blocks requests whose Host header it does not recognise
    # (DNS-rebinding protection). The agent container addresses us as
    # host.docker.internal, so that name has to be allowlisted explicitly.
    # When this server runs in its own container the agent addresses it by its
    # network alias (e.g. "aardvark-mcp"), so that name has to be allowlisted
    # too. AARDVARK_ALLOWED_HOSTS carries any extra names, comma separated.
    names = ["host.docker.internal", "localhost", "127.0.0.1"]
    extra = os.environ.get("AARDVARK_ALLOWED_HOSTS", "")
    names += [n.strip() for n in extra.split(",") if n.strip()]
    allowed: list[str] = []
    for name in names:
        allowed.append(name)
        allowed.append(name + ":" + str(args.port))

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed,
        allowed_origins=["*"],
    )
    mcp.run(
        transport="streamable-http",
        host=args.host,
        port=args.port,
        transport_security=security,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
