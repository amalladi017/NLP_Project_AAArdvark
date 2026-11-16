# Aardvark sandboxed agent

## Combined inference and sandbox check (local integration)

`run_combined.py` connects the existing `aardvark_inference` single-question
worker to this workspace. It first writes the worker's versioned inference JSON,
then passes its generated Python code to the MCP `write_code` and `run_code`
tools. It compares sandbox stdout with every example in the problem JSON and
calls `submit_answer` only if all examples pass. The outer cluster is removed
after the question; Docker images and the durable submissions volume are reused.

From `LLM workspace/`:

```bash
uv run run_agent.py build
uv run run_combined.py --problem "../LLM inference/examples/two_sum_problem.json" --backend mock
uv run run_combined.py --problem "../LLM inference/examples/two_sum_problem.json" --backend gemini --model gemini-3.8-flash
```

On Windows, the existing project-root virtual environment can run the bridge
directly if `uv` is not on `PATH`:

```powershell
& '..\.venv\Scripts\python.exe' run_combined.py --problem '..\LLM inference\examples\two_sum_problem.json' --backend mock
```

The mock backend is a fixed two-sum response. Use the range-sum fixture to
check that the bridge rejects an incorrect answer. Results are saved under
`combined-results/` as both the original inference JSON and a combined report
with example checks. A passing example check is not an official or hidden-test
grade. Gemini requires `GEMINI_API_KEY` in the environment or a discoverable
`.env` file.

For local GGUF models in the evaluation pipeline, use `--backend local-docker`.
`local_inference/run_local.py` starts a private model-server container and an
inference-worker container, then passes the saved answer into this same MCP
grader. See `../LLM evaluation/README.md` for checkpoint preparation and batch
commands. The older `--backend local` single-question path expects a server on
the host and is not accepted by the batch evaluator.

An LLM solves a programming problem without ever touching a filesystem, a
shell, or the network — and the whole thing runs inside **one** host container,
so stopping it is guaranteed total.

```
HOST
└── aardvark-cluster              ← ONE container: the whole experiment
    ├── dockerd (inner daemon)
    ├── aardvark-mcp              the five MCP tools; holds solution.py
    ├── aardvark-agent            the LLM loop; no files, read-only rootfs
    └── aardvark-sandbox          fresh per run_code; no network, sealed
```

The model's entire surface is five MCP tools: `get_question`, `write_code`,
`read_code`, `run_code`, `submit_answer`.

## Running it

Use the [Experiment Controller](../Experiment%20Controller/) for day-to-day
runs. Directly:

```bash
uv run run_agent.py build                      # build the three images
uv run run_agent.py solve --problem "../LLM inference/examples/two_sum_problem.json"
uv run run_agent.py solve --problem <p.json> --backend gemini
uv run run_agent.py solve --problem <p.json> --view plain --log run.log
uv run run_agent.py status                     # cluster + what is inside it
uv run run_agent.py down                       # guaranteed total stop
```

Artifacts appear in `state/` **live** while a run is in flight:
`solution.py`, `transcript.jsonl`, `submission.json`.

The agent's chain of thought renders into a fixed-height scrolling window
(`--view pane`, the default). The renderer lives here on the host rather
than in the agent container, because the container's output is a pipe and
cursor control has to be applied by whatever is attached to the console.
`--log PATH` captures every line verbatim regardless of the window size,
and `--view plain` falls back to ordinary output (as does any non-TTY
destination automatically, so logs stay free of escape codes).

## Results database

Submitted answers are stored in SQLite on a **host-level Docker volume**
(`aardvark-results`), deliberately outside the cluster: the cluster is
disposable and `state/` is wiped by `--reset`, but answers must accumulate.

```bash
uv run run_agent.py results           # list stored submissions
uv run run_agent.py results --full    # print the stored code of the latest
```

Written by `submit_answer` the moment the model confirms, so a submission that
is recorded is one the model actually stood behind.

```sql
CREATE TABLE submissions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    submitted_at   TEXT    NOT NULL,   -- UTC ISO-8601
    problem_id     TEXT,
    problem_title  TEXT,
    code           TEXT    NOT NULL,   -- the agent's answer, verbatim
    code_sha256    TEXT,               -- dedupe / compare identical answers
    code_lines     INTEGER,
    reasoning      TEXT,               -- the model's stated justification
    run_count      INTEGER,            -- times it executed its code
    write_count    INTEGER             -- revisions it made
);
```

SQLite because it is one file, needs no server to supervise, and is driven
entirely from the standard library — the MCP container already has `sqlite3`.
The schema is wider than today's requirement so the fields you add later
(scores, test results, token counts) are additions rather than migrations.
`schema_meta` carries a `schema_version` for when that happens.

Durability notes, verified:
- the database survives `SIGKILL` of the cluster (4 submissions intact after)
- it survives `--reset` and `experiment.sh clean`; only an explicit
  `docker volume rm aardvark-results` destroys it
- a write failure is reported in the tool's reply rather than swallowed, so a
  failed save can never look like a successful submission

## Why Docker-in-Docker

Shell traps, `finally` blocks and signal handlers are all *best-effort*: they
need the controller to cooperate. `kill -9` it, or pull the plug, and no
cleanup runs.

Under DinD the inner containers are registered with the **inner** daemon, so
the host daemon never knows they exist. Kill the outer container and the
daemon that owns them dies, taking them with it. Leaking stops being
*unlikely* and becomes *unrepresentable*.

Verified: with the MCP server and a sandbox container both running inside,
`docker kill --signal=KILL aardvark-cluster` left **zero** survivors — and the
artifacts were still intact on the host, because nested bind mounts write
through live.

It also removed the sharpest edge in the earlier design. The MCP container
used to mount the **host** Docker socket, one compromise away from host root,
in the very component that handles untrusted model output. Now the host socket
is never mounted; MCP talks only to the inner daemon. `--privileged` moved to
a disposable container that runs nothing but `dockerd` — a real privilege, but
an escape now takes two steps instead of one.

### Measured costs

| | |
|---|---|
| cold start (images transfer in, ~830 MB) | ~17 s |
| warm start (image cache volume) | ~4.4 s |
| one `run_code` execution | **343 ms** (vs 395 ms on the host daemon) |

The per-run cost went *down*, not up — I expected nesting to be 1.5–2× slower
and measured 13% faster. The inner daemon works on native overlayfs inside the
VM, while the host path crossed the Windows→VM filesystem boundary for the
state mount.

### Two things that surprised me

**Nested bind mounts propagate to the real host.** `host dir → outer
container → inner container` works, so artifacts land in `state/` live rather
than needing a `docker cp` at the end. Worth knowing because it isn't obvious
that the inner daemon can re-bind a path that is itself a host mount.

**The image cache volume preserves container *records*, not just images.**
`/var/lib/docker` holds both, so a warm start found a stopped `aardvark-mcp`
still holding its name and failed with a name conflict. Nothing was *running*
— the daemon that owned it had died — but the names must be freed, which
`clear_stale_inner_containers()` now does on every start.

## The sandbox container

Runs **only the Python standard library**: no pip, no setuptools, no
`ensurepip`, no apt, and no network. It can also be driven directly:

## Usage

```bash
uv run sandbox.py build          # build the image (needs network, once)
uv run sandbox.py verify         # prove pip + network are unavailable
uv run sandbox.py run hello.py   # run ./code/hello.py inside the sandbox
uv run sandbox.py shell          # interactive REPL inside the sandbox
```

Put the code you want to execute in `./code/`. It is bind-mounted at
`/workspace` **read-only**.

## How it's locked down

Four layers, because no single one is sufficient.

**Layer 1 — no package manager** (`Dockerfile`):
- `pip`, `setuptools`, `wheel` uninstalled; pip console scripts deleted
- `ensurepip` deleted, so `python -m ensurepip` cannot re-bootstrap pip
- `site-packages` emptied
- `apt`, `apt-get`, `dpkg` removed
- runs as unprivileged user `sandbox`, with `PYTHONNOUSERSITE=1`

**Layer 2 — dangerous stdlib modules physically deleted** (`Dockerfile`):
`subprocess`, `socket`, `ssl`, `ctypes`, `multiprocessing`, `concurrent`,
`shutil`, `tempfile`, `glob`, `asyncio`, `urllib`, `http`, `pickle`,
`sqlite3`, `dbm`, `pdb`, `pty`, `venv`, `tkinter` and their matching C
extension modules — plus `/bin/sh`, `/bin/bash` and `/usr/bin/env`, so there
is no shell left to exec.

`copyreg.py` deliberately stays: `re` imports it, so deleting it would break
regular expressions.

**Layer 3 — monkeypatching: the entry points are rebound** (`runner.py`):

`_revoke_attributes()` rebinds the dangerous callables to stubs that raise
`SandboxViolation`: `builtins.open`, `io.open`, `io.FileIO`, ~40 `os`
functions (`open`, `system`, `popen`, `fork`, `exec*`, `listdir`, `remove`,
`mkdir`, ...) and 17 `pathlib.Path` methods (`read_text`, `write_bytes`,
`iterdir`, `glob`, ...).

`io.open_code` and the private `_io` module are deliberately left alone:
CPython's import machinery calls them to load stdlib modules, so patching
them would break `import` itself.

This layer's value is **failing fast with a clear message**, which stops a
model burning turns rediscovering the rules. It is *not* the enforcement
boundary, because rebinding a name does not destroy the object behind it:

```python
# open() is patched, but this never calls open()
builtins.open = refuse
cls = <recursive __subclasses__ walk from object to FileIO>
cls("README.md").read(40)      # -> succeeds without layer 4
```

Verified: with only the patch in place that walk reads the file. Inside the
sandbox the same walk raises `SandboxViolation` — caught by layer 4.

**Layer 4 — an audit hook revokes what cannot be deleted** (`runner.py`):

Some things cannot be removed from a working Python. `open` is a C builtin,
`io` *is* stdin/stdout, and the interpreter imports `os` during startup —
delete `os.py` and Python won't boot. So instead of deleting them, the runner
installs a [PEP 578](https://peps.python.org/pep-0578/) audit hook and then
executes the solution. The hook fires inside CPython, below the Python API,
and **cannot be removed** — there is no `sys.removeaudithook` — so untrusted
code cannot undo it.

Denied: `os.system`, `os.popen`, `os.fork`, `os.exec*`, `subprocess.Popen`,
every `socket.*` and `ctypes.*` event, all filesystem mutation, and `open()`
for any path outside the stdlib.

Still allowed: `input()`, `print()`, `sys.stdin`, importing pure-computation
stdlib modules, and arbitrary computation.

Two events are **path-scoped** rather than denied outright, because Python's
import system needs them: stdlib reads via `open`, and `os.listdir`/`os.scandir`
on stdlib directories (the import system lists a package's directory to find
its submodules — blocking it outright breaks `import json`).

Run `uv run sandbox.py verify` to check all of this; it runs 30 assertions
through the sealed runner, the same path real code takes.

### Residual limits, stated honestly

- The REPL (`sandbox.py shell`) deliberately runs **without** the audit hook,
  so it can inspect the image. Container isolation still applies. Only `run`
  is sealed.
- An audit hook is a CPython-level control, not a kernel one. It is the
  strongest in-process mechanism available, but the container boundary
  (`--network none`, `--read-only`, `--cap-drop ALL`) is what actually
  contains a CPython exploit. Deleting `ctypes` matters for exactly this
  reason: native code could otherwise syscall straight past the hook.
- Code can still exhaust CPU within its limits; that's what the timeout and
  `--cpus`/`--memory` caps are for.

Run time (`sandbox.py`) — every container starts with:
- `--network none` — no network interface at all, so no internet
- `--read-only` root filesystem, plus a `noexec` 64 MB tmpfs at `/tmp`
- `--cap-drop ALL` and `--security-opt no-new-privileges`
- `--pids-limit 128`, `--memory 512m`, `--cpus 1.0`
- `/workspace` mounted read-only

The container is `--rm`, so nothing persists between runs.
