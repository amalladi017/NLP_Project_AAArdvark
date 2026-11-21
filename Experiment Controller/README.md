# Experiment Controller

One script to run the whole AAArdvark experiment. Pick the one for your shell —
they are equivalent:

| | Bash / Git Bash / WSL | PowerShell |
|---|---|---|
| run | `./experiment.sh` | `.\experiment.ps1` |
| stop | `./experiment.sh stop` | `.\experiment.ps1 stop` |
| status | `./experiment.sh status` | `.\experiment.ps1 status` |
| build | `./experiment.sh build` | `.\experiment.ps1 build` |
| logs | `./experiment.sh logs` | `.\experiment.ps1 logs` |
| results | `./experiment.sh results` | `.\experiment.ps1 results` |
| mock | `./experiment.sh mock` | `.\experiment.ps1 mock` |
| viewer | `./experiment.sh viewer` | `.\experiment.ps1 viewer` |
| help | `./experiment.sh help` | `.\experiment.ps1 help` |
| clean | `./experiment.sh clean` | `.\experiment.ps1 clean` |

`run` is the default, so the bare script name starts an experiment. It checks
prerequisites, builds the three images if any are missing, runs the agent while
streaming a readable monitor to the console, then tears the containers down —
including on Ctrl-C.

`build` builds every image the experiment can start: the three grading images, the
DataCollector, the DataViewer, and the inference worker and fake-LLM images used by
`mock`. `run` and `mock` still build only what they need when something is missing.

## Mock experiment (no real LLM)

`mock` runs the whole pipeline for real except the LLM: a model container,
the inference worker and the grading cluster all start, but the model is a
placeholder server that answers with random words. The answer is not valid
code, so the usual outcome is "code was not accepted"; the run still counts as
successful because every stage ran. It also starts the
[DataCollector](../DataCollector/README.md) around the run and prints the
model container's CPU time and RAM. No GPU, model download or API key needed.

```bash
./experiment.sh mock                 # PowerShell: .\experiment.ps1 mock
./experiment.sh mock --no-collect    # PowerShell: -NoCollect
```

Output goes to `mock-results/<timestamp>/` (git-ignored): the inference and
combined reports, `run.log`, and `resources.jsonl` from the collector. Not to
be confused with `run --backend mock`, which is the older scripted agent that
never starts a model container.

## Viewing collected data

`viewer` starts the [DataViewer](../DataViewer) container (`aardvark-data-viewer`), which mounts the
collector's volume and serves a summary page at <http://localhost:8765>
(record count, total CPU, peak RAM, latest records; auto-refreshes). `stop` removes it.
If Docker can't publish ports on your machine, print the same summary in the terminal:
`./experiment.sh viewer --text` (PowerShell: `.\experiment.ps1 viewer -Text`).

To build `metrics.db` for an evaluation run (joining results, resources and
complexity) instead of serving the viewer, pass a run directory:

```bash
./experiment.sh viewer --report-run-dir "../LLM evaluation/runs/<id>" [--baseline gemini38]
# PowerShell: .\experiment.ps1 viewer -ReportRunDir "..\LLM evaluation\runs\<id>" [-Baseline gemini38]
```

## Options

```bash
./experiment.sh --backend gemini --model gemini-2.5-flash
./experiment.sh --problem "../LLM inference/examples/range_sum_updates_problem.json"
./experiment.sh --max-turns 30 --build
./experiment.sh --quiet          # JSON result only, no monitor
```

PowerShell uses the same names as parameters: `-Backend`, `-Model`,
`-Problem`, `-MaxTurns`, `-Build`, `-Quiet`, `-NoReset`, `-Yes`.

The default backend is `mock` — a scripted run that exercises all five tools
without an API key, useful for checking the plumbing. `--backend gemini` needs
`GEMINI_API_KEY` in the environment or in a project-root `.env`.

## Monitoring a run

The chain of thought renders into a **fixed-height window that scrolls in
place**, so the run stays on one screen instead of pushing your terminal
upwards:

```
  live view (last 14 lines; full detail in the log)
  ------------------------------------------------------------------------
   turn 2/20 ---------------------------------------------------------------
     thinking:
       This is a sum of two integers read from one line of stdin.
     -> write_code(code=<2 lines, 46 chars>)
       --- solution.py ---
         1 | a, b = map(int, input().split())
         2 | print(a + b)
       -------------------
           Wrote 46 bytes to solution.py. It parses as valid Python.
```

Each turn shows the model's reasoning, the tool it called, the code it wrote,
and what came back. Failures are marked `!!`. Long arguments are summarised
rather than dumped — `code` by shape, then as a numbered listing you can
actually read.

The window keeps the most recent lines; **nothing is lost**, because the full
transcript is written to `logs/experiment-<timestamp>.log` in parallel. Read
it afterwards with `./experiment.sh logs`.

Window height adapts to your terminal (8–20 lines). It needs a real terminal,
so when output is redirected to a file or a pipe it automatically falls back to
ordinary scrolling output — which also means the log never contains cursor
escape codes.

```bash
./experiment.sh --plain     # ordinary scrolling output instead of the window
./experiment.sh --quiet     # no monitor at all, JSON result only
```

## Artifacts

A run leaves these in `../LLM workspace/state/`:

- `solution.py` — the code the model settled on
- `transcript.jsonl` — one line per tool call, for later analysis
- `submission.json` — the confirmed answer, with the model's stated reasoning

`clean` deletes those and the logs. It never deletes the Docker images, and
never touches the results database.

## Stored answers

Every confirmed answer is written to SQLite on the `aardvark-results` volume,
which persists across runs, `clean`, and even a SIGKILL of the cluster:

```bash
./experiment.sh results          # list stored submissions
./experiment.sh results --full   # print the stored code of the latest one
```

`state/` is per-run scratch; the database is the durable record. Only an
explicit `docker volume rm aardvark-results` destroys it.

## What it starts

One host container holding the entire experiment:

```
HOST
└── aardvark-cluster          ← ONE container
    ├── dockerd (inner daemon)
    ├── aardvark-mcp          the five MCP tools; holds solution.py
    ├── aardvark-agent        the LLM loop; no files, read-only rootfs
    └── aardvark-sandbox      fresh per run_code; no network, sealed
```

See [../LLM workspace/README.md](../LLM%20workspace/README.md) for the full
architecture and the sandbox's four lockdown layers.

## Emergency stop

**Press Ctrl-C at any time.** The run aborts and every container is
deactivated. A second Ctrl-C exits immediately without waiting.

From another terminal, `./experiment.sh stop` does the same thing, and is safe
to run when nothing is going.

This is a *guarantee*, not best-effort cleanup. The inner containers belong to
the Docker daemon running inside `aardvark-cluster`, so removing that one
container kills the daemon that owns them and they die with it. That holds
even under `kill -9`, where no trap, `finally` or signal handler of ours could
run — verified by SIGKILLing the cluster with the MCP server and a sandbox
both live inside: zero survivors.

Artifacts survive an emergency stop. Nested bind mounts write through to the
host as the run proceeds, so whatever reached `state/` before the stop is
still there.

Timings: a cold start transfers ~830 MB of images into the cluster (~17 s);
after that the cache volume makes startup ~4.4 s.
