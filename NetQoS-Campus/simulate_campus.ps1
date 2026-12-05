<#
.SYNOPSIS
  Runs the whole NetQoS-Campus on 127.0.0.1: collector, dashboard and three simulated agents.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\simulate_campus.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\simulate_campus.ps1 -DurationSeconds 30 -NoBrowser
#>
param(
    [int]$DurationSeconds = 0,   # 0 = run until Ctrl+C
    [switch]$NoBrowser,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$root      = $PSScriptRoot
$serverDir = Join-Path $root "server"
$agentDir  = Join-Path $root "agent"
$logDir    = Join-Path $root "data\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null

foreach ($port in 8000, 8501) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        Write-Host "Port $port is already in use. Stop the other program (or 'docker compose down') first." -ForegroundColor Red
        exit 1
    }
}

$processes = @()

function Start-Component([string]$Name, [string]$WorkDir, [string[]]$Arguments) {
    $process = Start-Process -FilePath $Python -ArgumentList $Arguments -WorkingDirectory $WorkDir `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir "$Name.log") `
        -RedirectStandardError  (Join-Path $logDir "$Name.err.log")
    $null = $process.Handle   # keeps ExitCode readable after the process ends
    Write-Host ("  started {0,-12} (PID {1})" -f $Name, $process.Id)
    $script:processes += [pscustomobject]@{ Name = $Name; Process = $process }
}

function Wait-ForUrl([string]$Url, [string]$Name) {
    for ($i = 0; $i -lt 60; $i++) {
        try {
            Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 | Out-Null
            return
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    throw "$Name did not become ready. See the files in $logDir"
}

try {
    Write-Host "Starting NetQoS-Campus on 127.0.0.1 ..." -ForegroundColor Cyan

    Start-Component "collector" $serverDir @("collector.py", "--host", "127.0.0.1", "--port", "8000")
    Wait-ForUrl "http://127.0.0.1:8000/api/health" "Collector"

    Start-Component "dashboard" $serverDir @(
        "-m", "streamlit", "run", "dashboard.py",
        "--server.port", "8501", "--server.address", "127.0.0.1",
        "--server.headless", "true", "--browser.gatherUsageStats", "false")
    Wait-ForUrl "http://127.0.0.1:8501/_stcore/health" "Dashboard"

    $campus = @(
        @{ Device = "CSE-Laptop"; Dept = "CSE"; Vlan = 10; Subnet = "192.168.10.0/24" },
        @{ Device = "AI-Laptop";  Dept = "AI";  Vlan = 20; Subnet = "192.168.20.0/24" },
        @{ Device = "ECE-Laptop"; Dept = "ECE"; Vlan = 30; Subnet = "192.168.30.0/24" }
    )
    foreach ($node in $campus) {
        Start-Component $node.Device $agentDir @(
            "agent.py", "--host", "127.0.0.1", "--port", "8000",
            "--device", $node.Device, "--dept", $node.Dept,
            "--vlan", "$($node.Vlan)", "--subnet", $node.Subnet, "--simulate")
    }

    Write-Host ""
    Write-Host "Dashboard : http://127.0.0.1:8501" -ForegroundColor Green
    Write-Host "API docs  : http://127.0.0.1:8000/docs" -ForegroundColor Green
    Write-Host "Logs      : $logDir"
    Write-Host "Press Ctrl+C to stop everything." -ForegroundColor Yellow
    if (-not $NoBrowser) { Start-Process "http://127.0.0.1:8501" }

    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    while ($DurationSeconds -le 0 -or $clock.Elapsed.TotalSeconds -lt $DurationSeconds) {
        Start-Sleep -Seconds 1
        $dead = @($processes | Where-Object { $_.Process.HasExited })
        if ($dead.Count -gt 0) {
            throw "$($dead[0].Name) exited unexpectedly. See $logDir\$($dead[0].Name).err.log"
        }
    }
}
finally {
    foreach ($item in $processes) {
        if (-not $item.Process.HasExited) {
            # /T also ends child processes (venv launchers start a second python.exe).
            & taskkill.exe /PID $item.Process.Id /T /F | Out-Null
        }
    }
    Write-Host "NetQoS-Campus stopped."
}
