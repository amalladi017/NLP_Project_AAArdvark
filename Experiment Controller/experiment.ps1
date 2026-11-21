<#
.SYNOPSIS
  AAArdvark experiment controller - one script for the whole experiment.

.DESCRIPTION
  Subcommands:
    run      (default) run an experiment, building images first if missing
    viewer   GUI summary of collected data (opens a window); -Text prints it here instead;
             -ReportRunDir builds metrics.db for an evaluation run instead
    mock     full pipeline with a fake LLM (random words) + resource capture
    help     show this message
    stop     stop everything and clean up containers and the network
    status   show what is built and what is running
    build    build every image (grading, collector, viewer, mock)
    logs     show the most recent run log
    results  submitted answers from the results database
    clean    stop, plus delete state/ and logs/

  The agent streams a summarised chain of thought to the console as it works,
  and the same output is written to logs/experiment-<timestamp>.log.

.EXAMPLE
  .\experiment.ps1
  Runs with defaults: the two_sum demo problem on the scripted mock backend.
  Starts the DataCollector around the run (use -NoCollect to skip it); the
  mock/gemini backends don't spin up a model container, though, so it has
  nothing to record unless the backend does.

.EXAMPLE
  .\experiment.ps1 run -Backend gemini -Model gemini-2.5-flash

.EXAMPLE
  .\experiment.ps1 mock
  Runs the real model-container / worker / grader pipeline with a placeholder
  LLM, with the DataCollector recording CPU time and RAM. Needs no GPU, model
  download or API key. Use -NoCollect to skip the collector.

.EXAMPLE
  .\experiment.ps1 stop
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('run', 'stop', 'status', 'build', 'logs', 'clean', 'results', 'mock', 'viewer', 'help')]
    [string]$Command = 'run',

    [string]$Problem,
    [ValidateSet('mock', 'gemini')]
    [string]$Backend = 'mock',
    [string]$Model = 'gemini-2.5-flash',
    [int]$MaxTurns = 20,
    [switch]$Build,
    [switch]$NoReset,
    [switch]$Quiet,
    [switch]$Plain,
    [switch]$Full,
    [switch]$Yes,
    [switch]$NoCollect,
    [switch]$Text,
    [string]$ReportRunDir,
    [string]$Baseline
)

$ErrorActionPreference = 'Stop'

$Here         = $PSScriptRoot
$ProjectRoot  = Split-Path $Here -Parent
$Workspace    = Join-Path $ProjectRoot 'LLM workspace'
$LogDir       = Join-Path $Here 'logs'
$StateDir     = Join-Path $Workspace 'state'

# The whole experiment lives inside ONE host container. Stopping it is a
# total stop: the inner Docker daemon owns every other container, so they
# die with it - even under SIGKILL, where no handler of ours could run.
$ClusterName  = 'aardvark-cluster'
$CacheVolume  = 'aardvark-dind-cache'
$ResultsVolume = 'aardvark-results'   # durable: survives stop and clean
$Network      = 'aardvark-net'
$McpName      = 'aardvark-mcp'
$SandboxName  = 'aardvark-sandbox'
$SandboxImage = 'python-stdlib-sandbox:latest'
$McpImage     = 'aardvark-mcp:latest'
$AgentImage   = 'aardvark-agent:latest'
$CollectorDir   = Join-Path $ProjectRoot 'DataCollector'
$ViewerDir      = Join-Path $ProjectRoot 'DataViewer'
$ViewerImage    = 'aardvark-data-viewer:latest'
$CollectorImage = 'aardvark-data-collector:latest'
$MockDir        = Join-Path $Here 'mock-results'
$script:CollectorStarted = $false

if (-not $Problem) {
    $Problem = Join-Path $ProjectRoot 'LLM inference\examples\two_sum_problem.json'
}

# ----------------------------------------------------------------- helpers
function Show-Usage {
    @'
AAArdvark experiment controller - one script for the whole experiment.

  .\experiment.ps1                        run with defaults (builds if needed)
  .\experiment.ps1 run -Backend gemini    run against a real model
  .\experiment.ps1 mock                   full pipeline with a fake LLM + resource capture
  .\experiment.ps1 help                   show this message
  .\experiment.ps1 stop                   stop everything and clean up
  .\experiment.ps1 status                 what is running right now
  .\experiment.ps1 build                  build every image (grading, collector, viewer, mock)
  .\experiment.ps1 logs                   show the most recent run log
  .\experiment.ps1 results                submitted answers from the database
  .\experiment.ps1 clean                  stop, plus delete state/ and logs/

"run" is the default, so the bare script starts an experiment: it checks
prerequisites, builds images if they are missing, runs the agent while
streaming a readable monitor to the console, then tears down.

Parameters for run:
  -Problem PATH     problem JSON to solve        (default: two_sum demo)
  -Backend NAME     mock | gemini                (default: mock)
  -Model NAME       model id when -Backend gemini
  -MaxTurns N       agent turn budget            (default: 20)
  -Build            force a rebuild before running
  -NoReset          keep previous state/ instead of clearing it
  -Quiet            no monitor output, JSON result only
  -Plain            ordinary scrolling output instead of the live window
  -NoCollect        skip the DataCollector

What mock does: the whole pipeline runs for real - model container, inference
worker, grading cluster - except the LLM, which is a placeholder server that
replies with random words. Its answer will not be valid code, so the outcome is
normally "code was not accepted"; the point is that every stage and the resource
collector ran. It starts the DataCollector (..\DataCollector) around the run and
prints the model container's CPU time and RAM. Needs no GPU, model download or
API key.

Parameters for mock:
  -Problem PATH     problem JSON to use          (default: two_sum demo)
  -NoCollect        skip the DataCollector
  -Build            force a rebuild of the grader images first

Parameters for results:
  -Full             also print the stored code of the latest submission

Parameters for clean:
  -Yes              skip the confirmation prompt
                    (clean never touches the results database)

Parameters for viewer:
  -Text             print the summary here instead of opening the GUI window
  -ReportRunDir DIR build DIR/metrics/metrics.db instead of opening the viewer
  -Baseline NAME    model alias to compare against (with -ReportRunDir)
'@ | Write-Host
}

# Stops the DataCollector only if this script started it. Its data volume stays.
function Stop-Collector {
    if (-not $script:CollectorStarted) { return }
    $script:CollectorStarted = $false
    Push-Location $CollectorDir
    try { & uv run run_collector.py stop 2>&1 | Out-Null } catch { } finally { Pop-Location }
    $global:LASTEXITCODE = 0
}

function Write-Rule {
    Write-Host '------------------------------------------------------------------'
}

function Assert-Tools {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'docker is not on PATH.'
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw 'uv is not on PATH (this project uses uv, not pip).'
    }
    docker info 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'the Docker engine is not running. Start Docker Desktop first.'
    }
}

function Test-Image([string]$Name) {
    $id = docker images -q $Name 2>$null
    return -not [string]::IsNullOrWhiteSpace($id)
}

function Test-AllImages {
    return (Test-Image $SandboxImage) -and (Test-Image $McpImage) -and (Test-Image $AgentImage)
}

function Invoke-InWorkspace([string[]]$Arguments) {
    # Push-Location keeps the caller's directory intact; run_agent.py resolves
    # its own paths relative to the workspace.
    Push-Location $Workspace
    # PYTHONUNBUFFERED keeps run_agent.py's own prints in step with the agent
    # container's streamed output; otherwise Python block-buffers when piped
    # and its lines all arrive at the end.
    $previous = $env:PYTHONUNBUFFERED
    $env:PYTHONUNBUFFERED = '1'
    try { & uv run run_agent.py @Arguments }
    finally {
        $env:PYTHONUNBUFFERED = $previous
        Pop-Location
    }
}

# ------------------------------------------------------ emergency shutdown
# Guard so a second Ctrl-C cannot re-enter cleanup part way through the first.
$script:Stopping = $false

function Invoke-EmergencyStop {
    if ($script:Stopping) { return }
    $script:Stopping = $true
    Write-Host ''
    Write-Rule
    Write-Host '!! EMERGENCY STOP'
    Write-Host '   deactivating every experiment container ...'
    try { Invoke-Stop -Silent } catch { Write-Host "   cleanup error: $_" }
    Stop-Collector
    Write-Host '   all experiment containers deactivated.'
    Write-Rule
}

function Register-EmergencyStop {
    # A try/finally is NOT enough here: PowerShell does not reliably run
    # finally blocks when the pipeline is stopped by Ctrl-C. Handling the
    # console's CancelKeyPress event directly, with Cancel = $true, keeps the
    # process alive long enough to tear the containers down.
    $handler = [System.ConsoleCancelEventHandler] {
        # 'eventArgs' is a PowerShell automatic variable, so the second
        # parameter needs a different name to avoid shadowing it.
        param($cancelSender, $cancelEvent)
        $cancelEvent.Cancel = $true    # don't die yet; clean up first
        Invoke-EmergencyStop
        Write-Host '   exiting.'
        [Environment]::Exit(130)
    }
    try {
        [Console]::add_CancelKeyPress($handler)
        return $handler
    } catch {
        # Non-interactive host without a console: fall back to try/finally.
        return $null
    }
}

function Unregister-EmergencyStop($Handler) {
    if ($null -ne $Handler) {
        try { [Console]::remove_CancelKeyPress($Handler) } catch { }
    }
}

# ------------------------------------------------------------------- build
function Invoke-Build {
    Assert-Tools
    Write-Host 'building all three images ...'
    Write-Rule
    Invoke-InWorkspace @('build')
    if ($LASTEXITCODE -ne 0) { throw "image build failed (exit $LASTEXITCODE)" }
}

# Everything the experiment can start: the grading images, the DataCollector,
# the DataViewer, and the inference worker + fake-LLM images that `mock` uses.
function Invoke-BuildAll {
    Invoke-Build
    Write-Host ''
    foreach ($step in @(
        @{ Label = 'DataCollector image'; Dir = $CollectorDir; Args = @('run_collector.py', 'build') },
        @{ Label = 'DataViewer image';    Dir = $ViewerDir;    Args = @('run_viewer.py', 'build') },
        @{ Label = 'inference worker and fake-LLM images'; Dir = $Workspace;
           Args = @('local_inference/run_local.py', 'prepare', '--mock-only') })) {
        Write-Host "building the $($step.Label) ..."
        Push-Location $step.Dir
        try { & uv run @($step.Args) 2>&1 | Out-Null } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { throw "could not build the $($step.Label)" }
    }
    Write-Host ''
    Write-Host 'all images built.'
}

# -------------------------------------------------------------------- stop
function Invoke-Stop([switch]$Silent) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker is not on PATH.' }
    docker info 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        if (-not $Silent) { Write-Host 'the Docker engine is not running; nothing to stop.' }
        return
    }

    $removed = $false

    # One container to remove. Everything else - MCP server, agent, sandbox,
    # the private network - belonged to the daemon running inside it, so there
    # is nothing else that could still be alive.
    if (docker ps -aq --filter "name=^$ClusterName$") {
        if (-not $Silent) { Write-Host "removing cluster container $ClusterName" }
        docker rm --force $ClusterName 2>&1 | Out-Null
        if (-not $Silent) {
            Write-Host '  everything inside it died with the inner daemon.'
        }
        $removed = $true
    }

    # Backstop for containers from the pre-DinD design, which did register with
    # the host daemon. Harmless once nothing matches.
    foreach ($image in @($AgentImage, $SandboxImage, $McpImage)) {
        $ids = docker ps -aq --filter "ancestor=$image"
        if ($ids) {
            if (-not $Silent) { Write-Host "removing legacy host containers from $image" }
            docker rm --force @($ids) 2>&1 | Out-Null
            $removed = $true
        }
    }
    # Containers and networks made by the local/mock model path (run_local.py).
    $modelIds = @(docker ps -aq --filter 'name=aardvark-model-') + @(docker ps -aq --filter 'ancestor=aardvark-local-worker:latest')
    $modelIds = @($modelIds | Where-Object { $_ })
    if ($modelIds.Count -gt 0) { docker rm --force @modelIds 2>&1 | Out-Null; $removed = $true }
    foreach ($net in @(docker network ls -q --filter 'name=aardvark-local-')) {
        if ($net) { docker network rm $net 2>&1 | Out-Null }
    }
    docker rm --force aardvark-data-viewer 2>&1 | Out-Null
    foreach ($legacy in @($McpName, $SandboxName)) {
        docker rm --force $legacy 2>&1 | Out-Null
    }
    docker network rm $Network 2>&1 | Out-Null
    # These backstop commands fail harmlessly when there is nothing to remove.
    # Clear the exit code so a successful stop does not report failure.
    $global:LASTEXITCODE = 0

    if (-not $Silent) {
        if ($removed) { Write-Host 'stopped.' } else { Write-Host 'nothing was running.' }
    }
}

# --------------------------------------------------------------------- run
function Invoke-Run {
    Assert-Tools
    if (-not (Test-Path -LiteralPath $Problem)) {
        throw "problem file not found: $Problem"
    }
    if ($Backend -eq 'gemini' -and -not $env:GEMINI_API_KEY `
        -and -not (Test-Path (Join-Path $ProjectRoot '.env'))) {
        throw 'backend gemini needs GEMINI_API_KEY in the environment or a .env'
    }

    # Build on first use so a fresh clone needs only this one command.
    if ($Build) {
        Invoke-Build
        Write-Host ''
    } elseif (-not (Test-AllImages)) {
        Write-Host 'one or more images are missing; building them first'
        Invoke-Build
        Write-Host ''
    }

    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $log   = Join-Path $LogDir "experiment-$stamp.log"

    Write-Rule
    Write-Host "  experiment  $stamp"
    Write-Host "  problem     $(Split-Path $Problem -Leaf)"
    if ($Backend -eq 'gemini') {
        Write-Host "  backend     gemini ($Model)"
    } else {
        Write-Host '  backend     mock (scripted, no API key needed)'
    }
    Write-Host "  log         $log"
    $collectOn = -not $NoCollect
    Write-Host "  collector   $(if ($collectOn) { 'on' } else { 'off' })"
    Write-Rule

    $arguments = @('solve', '--problem', $Problem, '--backend', $Backend,
                   '--model', $Model, '--max-turns', "$MaxTurns")
    if (-not $NoReset) { $arguments += '--reset' }
    if ($Quiet)        { $arguments += '--quiet' }
    $arguments += @('--log', $log, '--view', $(if ($Plain) { 'plain' } else { 'pane' }))

    Write-Host '  Press Ctrl-C at any time for an emergency stop.'
    Write-Rule

    $cancelHandler = Register-EmergencyStop
    $status = 0
    $resources = $null
    try {
        if ($collectOn) {
            Push-Location $CollectorDir
            try {
                if (-not (Test-Image $CollectorImage)) {
                    & uv run run_collector.py build 2>&1 | Out-Null
                    if ($LASTEXITCODE -ne 0) { throw 'could not build the DataCollector image' }
                }
                & uv run run_collector.py start 2>&1 | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'could not start the DataCollector' }
                $script:CollectorStarted = $true
            } finally { Pop-Location }
            Start-Sleep -Seconds 2   # let it subscribe to Docker events before the model starts
        }

        # No Tee-Object here, deliberately. The scrolling window needs the
        # console: piping would hide the TTY and write cursor escape codes into
        # the log. run_agent.py writes the log itself via --log, so the full
        # transcript is kept regardless of the window's size.
        Invoke-InWorkspace $arguments
        $status = $LASTEXITCODE

        if ($collectOn) {
            Start-Sleep -Seconds 3   # the collector writes its record when the model container exits
            $resources = Join-Path $StateDir 'resources.jsonl'
            Push-Location $CollectorDir
            try { & uv run run_collector.py export --output $resources 2>&1 | Out-Null } finally { Pop-Location }
            if ($LASTEXITCODE -ne 0) { $resources = $null }
        }
    } finally {
        # Second line of defence. The CancelKeyPress handler covers Ctrl-C;
        # this covers errors and any other exit path. Both are idempotent.
        Unregister-EmergencyStop $cancelHandler
        Stop-Collector
        if (-not $script:Stopping) {
            $script:Stopping = $true
            try { Invoke-Stop -Silent } catch { }
        }
    }

    Write-Host ''
    Write-Rule
    if ($status -eq 0) {
        Write-Host '  RESULT      answer confirmed'
    } else {
        Write-Host "  RESULT      no answer confirmed (exit $status)"
    }
    Write-Host "  log         $log"
    Write-Host "  artifacts   $StateDir"
    if ($collectOn -and $resources) {
        Write-Host "  resources   $resources"
    }
    Write-Rule
    exit $status
}

# -------------------------------------------------------------------- mock
# The entire pipeline with only the LLM faked. Values below mirror the "mock"
# alias in ..\LLM evaluation\models.json.
function Invoke-Mock {
    Assert-Tools
    if (-not (Test-Path -LiteralPath $Problem)) { throw "problem file not found: $Problem" }

    if ($Build -or -not (Test-AllImages)) {
        Write-Host 'building the grading images first'
        Invoke-Build
        Write-Host ''
    }
    Write-Host 'preparing the inference worker and fake-LLM images ...'
    Push-Location $Workspace
    try { & uv run local_inference/run_local.py prepare --mock-only 2>&1 | Out-Null } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw 'could not build the worker/mock images' }

    $stamp  = Get-Date -Format 'yyyyMMdd-HHmmss'
    $name   = [IO.Path]::GetFileNameWithoutExtension($Problem)
    $outDir = Join-Path $MockDir $stamp
    $runDir = Join-Path $outDir "problems\$name\mock"
    New-Item -ItemType Directory -Path $runDir -Force | Out-Null
    $collectOn = -not $NoCollect

    Write-Rule
    Write-Host "  mock experiment  $stamp"
    Write-Host "  problem          $(Split-Path $Problem -Leaf)"
    Write-Host '  llm              fake (random words) in an aardvark-model-* container'
    Write-Host "  collector        $(if ($collectOn) { 'on' } else { 'off' })"
    Write-Host "  output           $outDir"
    Write-Rule
    Write-Host '  Press Ctrl-C at any time for an emergency stop.'
    Write-Rule

    $cancelHandler = Register-EmergencyStop
    $resources = $null
    try {
        if ($collectOn) {
            Push-Location $CollectorDir
            try {
                if (-not (Test-Image $CollectorImage)) {
                    & uv run run_collector.py build 2>&1 | Out-Null
                    if ($LASTEXITCODE -ne 0) { throw 'could not build the DataCollector image' }
                }
                & uv run run_collector.py start 2>&1 | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'could not start the DataCollector' }
                $script:CollectorStarted = $true
            } finally { Pop-Location }
            Start-Sleep -Seconds 2   # let it subscribe to Docker events before the model starts
        }

        Push-Location $Workspace
        $previous = $env:PYTHONUNBUFFERED; $env:PYTHONUNBUFFERED = '1'
        try {
            & uv run run_combined.py --problem $Problem --backend local-docker --mock-model `
                --model mock --variant mock --checkpoint mock-random-strings-v1 `
                --server-image aardvark-mock-model:latest `
                --model-memory 256m --model-cpus 1 --max-tokens 256 `
                --output-dir $runDir *> (Join-Path $runDir 'run.log')
        } finally {
            $env:PYTHONUNBUFFERED = $previous
            Pop-Location
        }

        if ($collectOn) {
            Start-Sleep -Seconds 3   # the collector writes its record when the model container exits
            $resources = Join-Path $outDir 'resources.jsonl'
            Push-Location $CollectorDir
            try { & uv run run_collector.py export --output $resources 2>&1 | Out-Null } finally { Pop-Location }
            if ($LASTEXITCODE -ne 0) { $resources = $null }
        }
    } finally {
        Unregister-EmergencyStop $cancelHandler
        Stop-Collector
        if (-not $script:Stopping) {
            $script:Stopping = $true
            try { Invoke-Stop -Silent } catch { }
        }
    }

    Write-Host ''
    Write-Rule
    $summaryArgs = @((Join-Path $Here 'mock_summary.py'), '--report-dir', $runDir)
    if ($resources) { $summaryArgs += @('--resources', $resources) }
    & uv run --no-project python @summaryArgs
    $status = $LASTEXITCODE
    if ($status -eq 0) {
        Write-Host "  RESULT       pipeline ran end to end (the fake LLM's answer being wrong is expected)"
    } else {
        Write-Host "  RESULT       the pipeline itself failed; see $(Join-Path $runDir 'run.log')"
    }
    Write-Rule
    exit $status
}

# ------------------------------------------------------------------ status
function Invoke-Viewer {
    Assert-Tools
    Push-Location $ViewerDir
    try {
        if (-not (Test-Image $ViewerImage)) {
            & uv run run_viewer.py build 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'could not build the DataViewer image' }
        }
        if ($ReportRunDir) {
            $reportArgs = @('report', '--run-dir', $ReportRunDir)
            if ($Baseline) { $reportArgs += @('--baseline', $Baseline) }
            & uv run run_viewer.py @reportArgs
            if ($LASTEXITCODE -ne 0) { throw 'could not build metrics.db' }
        } elseif ($Text) {
            & uv run run_viewer.py text
        } else {
            & uv run run_viewer.py gui
            if ($LASTEXITCODE -ne 0) { throw 'could not start the viewer' }
        }
    } finally { Pop-Location }
}

function Invoke-Status {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker is not on PATH.' }
    docker info 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host 'Docker engine: not running'; return }

    Write-Rule
    Write-Host '  images'
    foreach ($image in @($SandboxImage, $McpImage, $AgentImage)) {
        if (Test-Image $image) {
            $size = (docker images --format '{{.Size}}' $image | Select-Object -First 1)
            Write-Host "    [built]   $image  ($size)"
        } else {
            Write-Host "    [missing] $image"
        }
    }

    Write-Host ''
    Write-Host '  cluster (one host container holding the whole experiment)'
    if (docker ps -q --filter "name=^$ClusterName$") {
        $up = docker ps --format '{{.Status}}' --filter "name=^$ClusterName$" |
              Select-Object -First 1
        Write-Host "    [up] $ClusterName  $up"
        Write-Host ''
        Write-Host '    containers inside the cluster:'
        # The inner daemon is the only one that knows about these; the host
        # daemon cannot see them, which is what makes the stop total.
        $nested = docker exec $ClusterName docker ps `
            --format '      {{.Names}}  {{.Status}}  <- {{.Image}}' 2>$null
        if ($nested) { $nested | ForEach-Object { Write-Host $_ } }
        else { Write-Host '      (none)' }
    } else {
        Write-Host "    (not running)  $ClusterName"
    }

    Write-Host ''
    if ((docker volume ls --format '{{.Name}}') -contains $CacheVolume) {
        Write-Host "  image cache   [present] $CacheVolume (warm start)"
    } else {
        Write-Host "  image cache   (absent)  $CacheVolume (next start is cold)"
    }

    Write-Host ''
    Write-Host '  last experiment'
    $submission = Join-Path $StateDir 'submission.json'
    if (Test-Path $submission) {
        $data = Get-Content $submission -Raw | ConvertFrom-Json
        Write-Host "    submitted:   $($data.submitted_at)"
        Write-Host "    runs/writes: $($data.run_count)/$($data.write_count)"
        $reason = "$($data.reasoning)"
        if ($reason.Length -gt 80) { $reason = $reason.Substring(0, 80) + '...' }
        Write-Host "    reasoning:   $reason"
    } else {
        Write-Host '    (no confirmed answer in state/)'
    }
    $latest = Get-ChildItem -Path $LogDir -Filter 'experiment-*.log' -ErrorAction SilentlyContinue |
              Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latest) { Write-Host "    latest log:  $($latest.FullName)" }
    else { Write-Host '    (no logs yet)' }
    Write-Rule
}

# ----------------------------------------------------------------- results
function Invoke-Results {
    Assert-Tools
    # The database lives on a Docker volume, so run_agent.py reads it through
    # a throwaway container rather than from the host filesystem.
    $arguments = @('results')
    if ($Full) { $arguments += '--full' }
    Invoke-InWorkspace $arguments
}

# -------------------------------------------------------------------- logs
function Invoke-Logs {
    $latest = Get-ChildItem -Path $LogDir -Filter 'experiment-*.log' -ErrorAction SilentlyContinue |
              Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $latest) { throw "no logs in $LogDir yet. Run .\experiment.ps1 first." }
    Write-Host "showing $($latest.FullName)"
    Write-Rule
    Get-Content $latest.FullName
}

# ------------------------------------------------------------------- clean
function Invoke-Clean {
    if (-not $Yes) {
        Write-Host 'This deletes:'
        Write-Host "  $StateDir  (solution.py, transcript.jsonl, submission.json)"
        Write-Host "  $LogDir  (all run logs)"
        $reply = Read-Host 'Continue? [y/N]'
        if ($reply -notmatch '^[yY]') { Write-Host 'cancelled.'; return }
    }
    Invoke-Stop -Silent
    foreach ($name in @('solution.py', 'solution.py.tmp', 'transcript.jsonl', 'submission.json')) {
        $path = Join-Path $StateDir $name
        if (Test-Path $path) { Remove-Item $path -Force }
    }
    if (Test-Path $LogDir) {
        Get-ChildItem -Path $LogDir -Filter 'experiment-*.log' | Remove-Item -Force
    }
    Write-Host 'cleaned state/ and logs/. Images kept, and the results database'
    Write-Host "on volume '$ResultsVolume' is untouched - submitted answers persist."
}

# ------------------------------------------------------------------ dispatch
switch ($Command) {
    'run'    { Invoke-Run }
    'stop'   { Invoke-Stop }
    'status' { Invoke-Status }
    'build'  { Invoke-BuildAll }
    'logs'    { Invoke-Logs }
    'results' { Invoke-Results }
    'clean'  { Invoke-Clean }
    'mock'   { Invoke-Mock }
    'viewer' { Invoke-Viewer }
    'help'   { Show-Usage }
}
