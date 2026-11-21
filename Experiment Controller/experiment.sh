#!/usr/bin/env bash
# =============================================================================
# AAArdvark experiment controller - one script for the whole experiment.
#
#   ./experiment.sh                        run with defaults (builds if needed)
#   ./experiment.sh run --backend gemini   run against a real model
#   ./experiment.sh mock                   full pipeline with a fake LLM + resource capture
#   ./experiment.sh help                   show this message
#   ./experiment.sh stop                   stop everything and clean up
#   ./experiment.sh status                 what is running right now
#   ./experiment.sh build                  build every image (grading, collector, viewer, mock)
#   ./experiment.sh viewer                 GUI summary of collected data (opens a window); --text prints it here;
#                                           --report-run-dir builds metrics.db for an evaluation run instead
#   ./experiment.sh logs                   tail the most recent run log
#   ./experiment.sh results                submitted answers from the database
#   ./experiment.sh clean                  stop, plus delete state/ and logs/
#
# "run" is the default, so bare ./experiment.sh starts an experiment: it
# checks prerequisites, builds images if they are missing, runs the agent
# while streaming a readable monitor to the console, then tears down.
# =============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE="$(cd "$HERE/../LLM workspace" && pwd)"
PROJECT_ROOT="$(cd "$HERE/.." && pwd)"
LOG_DIR="$HERE/logs"
STATE_DIR="$WORKSPACE/state"

# The whole experiment lives inside ONE host container. Stopping it is a
# total stop: the inner Docker daemon owns every other container, so they
# die with it - even under SIGKILL, where no handler of ours could run.
CLUSTER_NAME="aardvark-cluster"
CACHE_VOLUME="aardvark-dind-cache"
RESULTS_VOLUME="aardvark-results"   # durable: survives stop and clean
SANDBOX_IMAGE="python-stdlib-sandbox:latest"
MCP_IMAGE="aardvark-mcp:latest"
AGENT_IMAGE="aardvark-agent:latest"

# Defaults for `run`, overridable by flags.
PROBLEM="$PROJECT_ROOT/LLM inference/examples/two_sum_problem.json"
BACKEND="mock"
MODEL="gemini-2.5-flash"
MAX_TURNS=20
FORCE_BUILD=0
RESET=1
QUIET=0
FULL=0
VIEW="pane"
COLLECT=1
COLLECTOR_STARTED=0
COLLECTOR_DIR="$PROJECT_ROOT/DataCollector"
VIEWER_DIR="$PROJECT_ROOT/DataViewer"
VIEWER_IMAGE="aardvark-data-viewer:latest"
TEXT=0
REPORT_RUN_DIR=""
REPORT_BASELINE=""
COLLECTOR_IMAGE="aardvark-data-collector:latest"
MOCK_DIR="$HERE/mock-results"

# ----------------------------------------------------------------- helpers
say()  { printf '%s\n' "$*"; }
rule() { printf '%s\n' "------------------------------------------------------------------"; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '3,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    cat <<'EOF'

Flags for `run`:
  --problem PATH     problem JSON to solve        (default: two_sum demo)
  --backend NAME     mock | gemini                (default: mock)
  --model NAME       model id when --backend gemini
  --max-turns N      agent turn budget            (default: 20)
  --build            force a rebuild before running
  --no-reset         keep previous state/ instead of clearing it
  -q, --quiet        no monitor output, JSON result only
  --plain            ordinary scrolling output instead of the live window
  --no-collect       skip the DataCollector

What `mock` does: the whole pipeline runs for real - model container, inference
worker, grading cluster - except the LLM, which is a placeholder server that
replies with random words. Its answer will not be valid code, so the outcome is
normally "code was not accepted"; the point is that every stage and the resource
collector ran. It starts the DataCollector (../DataCollector) around the run and
prints the model container's CPU time and RAM. Needs no GPU, model download or
API key.

Flags for `mock`:
  --problem PATH     problem JSON to use          (default: two_sum demo)
  --no-collect       skip the DataCollector
  --build            force a rebuild of the grader images first

Flags for `results`:
  --full             also print the stored code of the latest submission

Flags for `clean`:
  --yes              skip the confirmation prompt
                     (clean never touches the results database)

Flags for `viewer`:
  --text                print the summary here instead of opening the GUI window
  --report-run-dir DIR   build DIR/metrics/metrics.db instead of opening the viewer
  --baseline NAME        model alias to compare against (with --report-run-dir)
EOF
}

require_tools() {
    command -v docker >/dev/null 2>&1 || die "docker is not on PATH."
    command -v uv >/dev/null 2>&1 \
        || die "uv is not on PATH (this project uses uv, not pip)."
    docker info >/dev/null 2>&1 \
        || die "the Docker engine is not running. Start Docker Desktop first."
}

image_exists() { [ -n "$(docker images -q "$1" 2>/dev/null)" ]; }

images_present() {
    image_exists "$SANDBOX_IMAGE" \
        && image_exists "$MCP_IMAGE" \
        && image_exists "$AGENT_IMAGE"
}

# ------------------------------------------------------ emergency shutdown
# Set once a stop has already run, so a second Ctrl-C cannot re-enter cleanup
# half way through the first one.
STOPPING=0

# Stops the DataCollector only if this script started it. Its data volume stays.
stop_collector() {
    [ "$COLLECTOR_STARTED" -eq 1 ] || return 0
    COLLECTOR_STARTED=0
    ( cd "$COLLECTOR_DIR" && uv run run_collector.py stop >/dev/null 2>&1 ) || true
}

emergency_stop() {
    if [ "$STOPPING" -eq 1 ]; then
        # Second Ctrl-C: the user wants out now.
        printf '\n'
        say "!! second interrupt - exiting immediately"
        say "   run './experiment.sh stop' to finish cleaning up."
        exit 130
    fi
    STOPPING=1
    printf '\n'
    rule
    say "!! EMERGENCY STOP"
    say "   deactivating every experiment container ..."
    do_stop quiet || true
    stop_collector
    say "   all experiment containers deactivated."
    say "   (press Ctrl-C again if anything appears to hang)"
    rule
    exit 130
}

emergency_cleanup_on_exit() {
    # Runs on any exit from do_run. Silent and idempotent: on a normal finish
    # run_agent.py has already removed the MCP container, so this does nothing.
    [ "$STOPPING" -eq 1 ] && return 0
    STOPPING=1
    do_stop quiet || true
    stop_collector
}

# ------------------------------------------------------------------- build
do_build() {
    require_tools
    say "building all three images ..."
    rule
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run run_agent.py build )
}

# Everything the experiment can start: the grading images, the DataCollector,
# the DataViewer, and the inference worker + fake-LLM images that `mock` uses.
do_build_all() {
    do_build
    say ""
    say "building the DataCollector image ..."
    ( cd "$COLLECTOR_DIR" && uv run run_collector.py build >/dev/null )         || die "could not build the DataCollector image"
    say "building the DataViewer image ..."
    ( cd "$VIEWER_DIR" && uv run run_viewer.py build >/dev/null )         || die "could not build the DataViewer image"
    say "building the inference worker and fake-LLM images ..."
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run local_inference/run_local.py prepare --mock-only )         >/dev/null || die "could not build the worker/mock images"
    say ""
    say "all images built."
}

# --------------------------------------------------------------------- run
do_run() {
    require_tools
    [ -f "$PROBLEM" ] || die "problem file not found: $PROBLEM"

    if [ "$BACKEND" = "gemini" ] \
       && [ -z "${GEMINI_API_KEY:-}" ] \
       && [ ! -f "$PROJECT_ROOT/.env" ]; then
        die "backend gemini needs GEMINI_API_KEY in the environment or a .env"
    fi

    # Build on first use so a fresh clone needs only this one command.
    if [ "$FORCE_BUILD" -eq 1 ]; then
        do_build
        say ""
    elif ! images_present; then
        say "one or more images are missing; building them first"
        do_build
        say ""
    fi

    mkdir -p "$LOG_DIR"
    local stamp log
    stamp="$(date +%Y%m%d-%H%M%S)"
    log="$LOG_DIR/experiment-$stamp.log"

    rule
    say "  experiment  $stamp"
    say "  problem     $(basename "$PROBLEM")"
    if [ "$BACKEND" = "gemini" ]; then
        say "  backend     gemini ($MODEL)"
    else
        say "  backend     mock (scripted, no API key needed)"
    fi
    say "  log         $log"
    say "  collector   $([ "$COLLECT" -eq 1 ] && echo on || echo off)"
    rule

    say "  Press Ctrl-C at any time for an emergency stop."
    rule

    # Emergency stop. Ctrl-C reaches the whole foreground process group, so the
    # agent and the docker clients die on their own; what needs sweeping is the
    # detached MCP container and any sandbox container it started as a sibling
    # (those keep running on the host daemon after their client is killed).
    trap emergency_stop INT TERM
    # Belt and braces: any other exit path (error, kill, set -e) also sweeps.
    trap 'emergency_cleanup_on_exit' EXIT

    if [ "$COLLECT" -eq 1 ]; then
        image_exists "$COLLECTOR_IMAGE" \
            || ( cd "$COLLECTOR_DIR" && uv run run_collector.py build >/dev/null ) \
            || die "could not build the DataCollector image"
        ( cd "$COLLECTOR_DIR" && uv run run_collector.py start >/dev/null ) \
            || die "could not start the DataCollector"
        COLLECTOR_STARTED=1
        sleep 2   # let it subscribe to Docker events before the model starts
    fi

    local args=(solve --problem "$PROBLEM" --backend "$BACKEND"
                --model "$MODEL" --max-turns "$MAX_TURNS")
    [ "$RESET" -eq 1 ] && args+=(--reset)
    [ "$QUIET" -eq 1 ] && args+=(--quiet)
    args+=(--log "$log" --view "$VIEW")

    # No `tee` here, deliberately. The scrolling window needs the terminal,
    # and piping would both hide the TTY and write cursor escape codes into
    # the log. run_agent.py writes the log itself via --log, so the full
    # transcript is kept regardless of the window's size.
    set +e
    # PYTHONUNBUFFERED keeps run_agent.py's own prints in step with the
    # agent's streamed output; Python block-buffers stdout otherwise.
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run run_agent.py "${args[@]}" )
    local status=$?
    set -e

    local resources=""
    if [ "$COLLECT" -eq 1 ]; then
        sleep 3   # the collector writes its record when the model container exits
        resources="$STATE_DIR/resources.jsonl"
        ( cd "$COLLECTOR_DIR" && uv run run_collector.py export --output "$resources" >/dev/null 2>&1 ) \
            || resources=""
    fi
    stop_collector
    trap - INT TERM EXIT

    say ""
    rule
    if [ "$status" -eq 0 ]; then
        say "  RESULT      answer confirmed"
    else
        say "  RESULT      no answer confirmed (exit $status)"
    fi
    say "  log         $log"
    say "  artifacts   $STATE_DIR"
    [ -n "$resources" ] && say "  resources   $resources"
    rule
    return "$status"
}

# -------------------------------------------------------------------- stop
do_stop() {
    local quiet="${1:-}"
    command -v docker >/dev/null 2>&1 || die "docker is not on PATH."
    if ! docker info >/dev/null 2>&1; then
        [ "$quiet" = quiet ] || say "the Docker engine is not running; nothing to stop."
        return 0
    fi

    # One container to remove. Everything else - MCP server, agent, sandbox,
    # the private network - belonged to the daemon running inside it, so there
    # is nothing else that could still be alive.
    if [ -n "$(docker ps -aq --filter "name=^${CLUSTER_NAME}$")" ]; then
        [ "$quiet" = quiet ] || say "removing cluster container $CLUSTER_NAME"
        docker rm --force "$CLUSTER_NAME" >/dev/null 2>&1 || true
        [ "$quiet" = quiet ] || say "  everything inside it died with the inner daemon."
    else
        [ "$quiet" = quiet ] || say "nothing was running."
    fi

    # Backstop for containers from the pre-DinD design, which did register with
    # the host daemon. Harmless once nothing matches.
    local image ids
    for image in "$AGENT_IMAGE" "$SANDBOX_IMAGE" "$MCP_IMAGE"; do
        ids="$(docker ps -aq --filter "ancestor=$image" 2>/dev/null || true)"
        if [ -n "$ids" ]; then
            [ "$quiet" = quiet ] || say "removing legacy host containers from $image"
            # shellcheck disable=SC2086
            docker rm --force $ids >/dev/null 2>&1 || true
        fi
    done
    # Containers and networks made by the local/mock model path (run_local.py).
    ids="$(docker ps -aq --filter "name=aardvark-model-" 2>/dev/null || true)"
    ids="$ids $(docker ps -aq --filter "ancestor=aardvark-local-worker:latest" 2>/dev/null || true)"
    # shellcheck disable=SC2086
    [ -n "${ids// /}" ] && docker rm --force $ids >/dev/null 2>&1 || true
    for net in $(docker network ls -q --filter "name=aardvark-local-" 2>/dev/null || true); do
        docker network rm "$net" >/dev/null 2>&1 || true
    done
    docker rm --force aardvark-data-viewer >/dev/null 2>&1 || true
    for legacy in aardvark-mcp aardvark-sandbox; do
        docker rm --force "$legacy" >/dev/null 2>&1 || true
    done
    docker network rm aardvark-net >/dev/null 2>&1 || true
}

# -------------------------------------------------------------------- mock
# The entire pipeline with only the LLM faked. Values below mirror the "mock"
# alias in ../LLM evaluation/models.json.
do_mock() {
    require_tools
    [ -f "$PROBLEM" ] || die "problem file not found: $PROBLEM"

    if [ "$FORCE_BUILD" -eq 1 ] || ! images_present; then
        say "building the grading images first"
        do_build
        say ""
    fi
    say "preparing the inference worker and fake-LLM images ..."
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run local_inference/run_local.py prepare --mock-only ) \
        >/dev/null || die "could not build the worker/mock images"

    local stamp run_dir
    stamp="$(date +%Y%m%d-%H%M%S)"
    run_dir="$MOCK_DIR/$stamp/problems/$(basename "$PROBLEM" .json)/mock"
    mkdir -p "$run_dir"

    rule
    say "  mock experiment  $stamp"
    say "  problem          $(basename "$PROBLEM")"
    say "  llm              fake (random words) in an aardvark-model-* container"
    say "  collector        $([ "$COLLECT" -eq 1 ] && echo on || echo off)"
    say "  output           $MOCK_DIR/$stamp"
    rule
    say "  Press Ctrl-C at any time for an emergency stop."
    rule

    trap emergency_stop INT TERM
    trap 'emergency_cleanup_on_exit' EXIT

    if [ "$COLLECT" -eq 1 ]; then
        image_exists "$COLLECTOR_IMAGE" \
            || ( cd "$COLLECTOR_DIR" && uv run run_collector.py build >/dev/null ) \
            || die "could not build the DataCollector image"
        ( cd "$COLLECTOR_DIR" && uv run run_collector.py start >/dev/null ) \
            || die "could not start the DataCollector"
        COLLECTOR_STARTED=1
        sleep 2   # let it subscribe to Docker events before the model starts
    fi

    set +e
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run run_combined.py \
        --problem "$PROBLEM" --backend local-docker --mock-model \
        --model mock --variant mock --checkpoint mock-random-strings-v1 \
        --server-image aardvark-mock-model:latest \
        --model-memory 256m --model-cpus 1 --max-tokens 256 \
        --output-dir "$run_dir" ) > "$run_dir/run.log" 2>&1
    set -e

    local resources=""
    if [ "$COLLECT" -eq 1 ]; then
        sleep 3   # the collector writes its record when the model container exits
        resources="$MOCK_DIR/$stamp/resources.jsonl"
        ( cd "$COLLECTOR_DIR" && uv run run_collector.py export --output "$resources" >/dev/null 2>&1 ) \
            || resources=""
    fi
    stop_collector
    trap - INT TERM EXIT

    say ""
    rule
    local status=0
    local extra=()
    [ -n "$resources" ] && extra=(--resources "$resources")
    uv run --no-project python "$HERE/mock_summary.py" --report-dir "$run_dir" "${extra[@]}" || status=$?
    if [ "$status" -eq 0 ]; then
        say "  RESULT       pipeline ran end to end (the fake LLM's answer being wrong is expected)"
    else
        say "  RESULT       the pipeline itself failed; see $run_dir/run.log"
    fi
    rule
    return "$status"
}

# ----------------------------------------------------------------- results
do_results() {
    require_tools
    # The database lives on a Docker volume, so run_agent.py reads it through
    # a throwaway container rather than from the host filesystem.
    ( cd "$WORKSPACE" && PYTHONUNBUFFERED=1 uv run run_agent.py results         $([ "$FULL" -eq 1 ] && echo --full) )
}

# ------------------------------------------------------------------ viewer
do_viewer() {
    require_tools
    image_exists "$VIEWER_IMAGE"         || ( cd "$VIEWER_DIR" && uv run run_viewer.py build >/dev/null )         || die "could not build the DataViewer image"
    if [ -n "$REPORT_RUN_DIR" ]; then
        local extra=()
        [ -n "$REPORT_BASELINE" ] && extra=(--baseline "$REPORT_BASELINE")
        ( cd "$VIEWER_DIR" && uv run run_viewer.py report --run-dir "$REPORT_RUN_DIR" "${extra[@]}" ) \
            || die "could not build metrics.db"
    elif [ "$TEXT" -eq 1 ]; then
        ( cd "$VIEWER_DIR" && uv run run_viewer.py text )
    else
        ( cd "$VIEWER_DIR" && uv run run_viewer.py gui ) || die "could not start the viewer"
    fi
}

# ------------------------------------------------------------------ status
do_status() {
    command -v docker >/dev/null 2>&1 || die "docker is not on PATH."
    docker info >/dev/null 2>&1 || { say "Docker engine: not running"; return 0; }

    rule
    say "  images"
    local image
    for image in "$SANDBOX_IMAGE" "$MCP_IMAGE" "$AGENT_IMAGE"; do
        if image_exists "$image"; then
            say "    [built]   $image  ($(docker images --format '{{.Size}}' "$image" | head -1))"
        else
            say "    [missing] $image"
        fi
    done

    say ""
    say "  cluster (one host container holding the whole experiment)"
    if [ -n "$(docker ps -q --filter "name=^${CLUSTER_NAME}$")" ]; then
        say "    [up] $CLUSTER_NAME  $(docker ps --format '{{.Status}}' \
            --filter "name=^${CLUSTER_NAME}$" | head -1)"
        say ""
        say "    containers inside the cluster:"
        # The inner daemon is the only one that knows about these; the host
        # daemon cannot see them, which is what makes the stop total.
        local nested
        nested="$(docker exec "$CLUSTER_NAME" docker ps \
            --format '      {{.Names}}  {{.Status}}  <- {{.Image}}' 2>/dev/null || true)"
        [ -n "$nested" ] && say "$nested" || say "      (none)"
    else
        say "    (not running)  $CLUSTER_NAME"
    fi

    say ""
    if docker volume ls --format '{{.Name}}' | grep -qx "$CACHE_VOLUME"; then
        say "  image cache   [present] $CACHE_VOLUME (warm start)"
    else
        say "  image cache   (absent)  $CACHE_VOLUME (next start is cold)"
    fi

    say ""
    say "  last experiment"
    if [ -f "$STATE_DIR/submission.json" ]; then
        say "    submission: $STATE_DIR/submission.json"
        if command -v uv >/dev/null 2>&1; then
            ( cd "$STATE_DIR" && uv run --no-project python -c "
import json
d = json.load(open('submission.json', encoding='utf-8'))
print('    submitted:  ' + str(d.get('submitted_at')))
print('    runs/writes: ' + str(d.get('run_count')) + '/' + str(d.get('write_count')))
print('    reasoning:  ' + str(d.get('reasoning'))[:80])
" 2>/dev/null ) || true
        fi
    else
        say "    (no confirmed answer in state/)"
    fi
    local latest
    latest="$(ls -1t "$LOG_DIR"/experiment-*.log 2>/dev/null | head -1 || true)"
    [ -n "$latest" ] && say "    latest log: $latest" || say "    (no logs yet)"
    rule
}

# -------------------------------------------------------------------- logs
do_logs() {
    local latest
    latest="$(ls -1t "$LOG_DIR"/experiment-*.log 2>/dev/null | head -1 || true)"
    [ -n "$latest" ] || die "no logs in $LOG_DIR yet. Run ./experiment.sh first."
    say "showing $latest"
    rule
    cat "$latest"
}

# ------------------------------------------------------------------- clean
do_clean() {
    local assume_yes="${1:-0}"
    if [ "$assume_yes" -ne 1 ]; then
        say "This deletes:"
        say "  $STATE_DIR  (solution.py, transcript.jsonl, submission.json)"
        say "  $LOG_DIR  (all run logs)"
        printf 'Continue? [y/N] '
        read -r reply
        case "$reply" in [yY]*) ;; *) say "cancelled."; return 0 ;; esac
    fi
    do_stop quiet
    rm -f "$STATE_DIR/solution.py" "$STATE_DIR/solution.py.tmp" \
          "$STATE_DIR/transcript.jsonl" "$STATE_DIR/submission.json" 2>/dev/null || true
    rm -f "$LOG_DIR"/experiment-*.log 2>/dev/null || true
    say "cleaned state/ and logs/. Images kept, and the results database on"
    say "volume '$RESULTS_VOLUME' is untouched - submitted answers persist."
}

# ------------------------------------------------------------------ dispatch
COMMAND="run"
if [ $# -gt 0 ]; then
    case "$1" in
        run|stop|status|build|logs|clean|results|mock|viewer) COMMAND="$1"; shift ;;
        help) usage; exit 0 ;;
        -h|--help) usage; exit 0 ;;
    esac
fi

ASSUME_YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --problem)   PROBLEM="$2"; shift 2 ;;
        --backend)   BACKEND="$2"; shift 2 ;;
        --model)     MODEL="$2"; shift 2 ;;
        --max-turns) MAX_TURNS="$2"; shift 2 ;;
        --build)     FORCE_BUILD=1; shift ;;
        --no-reset)  RESET=0; shift ;;
        --yes)       ASSUME_YES=1; shift ;;
        -q|--quiet)  QUIET=1; shift ;;
        --full)      FULL=1; shift ;;
        --plain)     VIEW="plain"; shift ;;
        --no-collect) COLLECT=0; shift ;;
        --text)      TEXT=1; shift ;;
        --report-run-dir) REPORT_RUN_DIR="$2"; shift 2 ;;
        --baseline)  REPORT_BASELINE="$2"; shift 2 ;;
        -h|--help)   usage; exit 0 ;;
        *) printf 'unknown flag: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done

case "$BACKEND" in
    mock|gemini) ;;
    *) die "--backend must be mock or gemini (got: $BACKEND)" ;;
esac

case "$COMMAND" in
    run)    do_run ;;
    stop)   do_stop ;;
    status) do_status ;;
    build)  do_build_all ;;
    logs)   do_logs ;;
    results) do_results ;;
    mock)   do_mock ;;
    viewer) do_viewer ;;
    clean)  do_clean "$ASSUME_YES" ;;
esac
