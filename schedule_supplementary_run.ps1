# PowerShell scheduler for AAArdvark supplementary 23-model run
# Waits for active pipeline (PIDs 12832, 12244, 19892) to exit, then launches run_supplementary_23models.py

$baseDir = "C:\Users\bektic\code\NLP_Project_AAArdvark"
$logFile = "$baseDir\LLM evaluation\runs\supplementary_scheduler.log"
$lockFile = "$baseDir\LLM evaluation\runs\supplementary_scheduler.lock"
$targetScript = "$baseDir\run_supplementary_23models.py"

function Log-Message([string]$msg) {
    $stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    $line = "[$stamp] $msg"
    Write-Output $line
    Add-Content -Path $logFile -Value $line -Encoding utf8
}

# Ensure single instance
if (Test-Path $lockFile) {
    $existingPid = Get-Content $lockFile -ErrorAction SilentlyContinue
    if ($existingPid -and (Get-Process -Id $existingPid -ErrorAction SilentlyContinue)) {
        Log-Message "Another scheduler is already running with PID $existingPid. Exiting."
        exit 0
    }
}
$PID | Out-File $lockFile -Encoding utf8

Log-Message "AAArdvark Supplementary Scheduler started with PID $PID."
Log-Message "Target script to launch upon completion: $targetScript"

$targetPids = @(12832, 12244, 19892)

try {
    while ($true) {
        $running = Get-Process -ErrorAction SilentlyContinue | Where-Object { 
            $_.Id -in $targetPids -or ($_.ProcessName -match "python" -and $_.CommandLine -match "run_batch\.py.*conclusive_55models")
        }

        if (-not $running) {
            Log-Message "Conclusive 55-model benchmark has finished! (No active pipeline processes detected)."
            Start-Sleep -Seconds 5
            break
        }

        Log-Message "Waiting for conclusive 55-model pipeline to complete (Active PID(s): $(($running | ForEach-Object { $_.Id }) -join ', ')). Sleeping 30s..."
        Start-Sleep -Seconds 30
    }

    Log-Message "Launching Supplementary 23-Model Benchmark..."
    $pyExe = "C:\Users\bektic\AppData\Local\Programs\Python\Python311\python.exe"

    $pinfo = New-Object System.Diagnostics.ProcessStartInfo
    $pinfo.FileName = $pyExe
    $pinfo.Arguments = "`"$targetScript`""
    $pinfo.WorkingDirectory = $baseDir
    $pinfo.UseShellExecute = $false
    $pinfo.CreateNoWindow = $true

    $proc = [System.Diagnostics.Process]::Start($pinfo)
    Log-Message "Launched run_supplementary_23models.py successfully with PID: $($proc.Id)"
} finally {
    Remove-Item $lockFile -ErrorAction SilentlyContinue
    Log-Message "Scheduler finished and released lock."
}
