<#
.SYNOPSIS
  Idempotently start (or stop) background local inference daemons for pi & local-kit.
.DESCRIPTION
  1. Basalt-Ada (127.0.0.1:18080) in --lazy mode (0 MiB VRAM at idle; auto-loads qwen4-2.65/3.17 on request;
     unloads VRAM automatically after 300s idle). Uses port 18080 to avoid Spring Boot 8080 collisions.
  2. Magnitude (127.0.0.1:10100) in idle serve mode (0 MiB VRAM until a 4B model is loaded/used).
#>
param(
    [switch]$Stop,
    [switch]$Status
)

$ErrorActionPreference = "Stop"
$logDir = "C:\dev\local-kit\.lk_state\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Test-PortListening([int]$Port) {
    $conn = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return ($null -ne $conn)
}

if ($Stop) {
    foreach ($tName in @("LocalAI-Basalt", "LocalAI-Magnitude")) {
        try { Stop-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue } catch {}
    }
    try { & magnitude.exe models stop 2>$null | Out-Null } catch {}
    Get-Process -Name "basalt*","magnitude*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Write-Output "STOPPED: basalt & magnitude daemons"
    exit 0
}

if ($Status) {
    $b = Test-PortListening 18080
    $m = Test-PortListening 10100
    Write-Output "basalt (127.0.0.1:18080): $(if ($b) {'LISTENING'} else {'STOPPED'})"
    Write-Output "magnitude (127.0.0.1:10100): $(if ($m) {'LISTENING'} else {'STOPPED'})"
    exit 0
}

# 1. Start Basalt-Ada (--lazy, 0 MiB VRAM at idle, port 18080)
if (-not (Test-PortListening 18080)) {
    if (Get-ScheduledTask -TaskName "LocalAI-Basalt" -ErrorAction SilentlyContinue) {
        Start-ScheduledTask -TaskName "LocalAI-Basalt"
        Write-Output "STARTED (Task Scheduler): LocalAI-Basalt (--lazy, 127.0.0.1:18080)"
    } else {
        $pyw = "D:\models\basalt\app\basalt-v0.9.0-ada.1-windows-x64\.venv\Scripts\pythonw.exe"
        $runner = Join-Path $PSScriptRoot "run_hidden_daemon.pyw"
        if ((Test-Path $pyw) -and (Test-Path $runner)) {
            Start-Process -FilePath $pyw -ArgumentList @($runner, "basalt") -WindowStyle Hidden | Out-Null
            Write-Output "STARTED (hidden): Basalt-Ada (--lazy, 127.0.0.1:18080)"
        }
    }
} else {
    Write-Output "ALREADY_RUNNING: Basalt-Ada (127.0.0.1:18080)"
}

# 2. Start Magnitude serve (0 MiB VRAM at idle, port 10100)
if (-not (Test-PortListening 10100)) {
    if (Get-ScheduledTask -TaskName "LocalAI-Magnitude" -ErrorAction SilentlyContinue) {
        Start-ScheduledTask -TaskName "LocalAI-Magnitude"
        Write-Output "STARTED (Task Scheduler): LocalAI-Magnitude (127.0.0.1:10100)"
    } else {
        $pyw = "D:\models\basalt\app\basalt-v0.9.0-ada.1-windows-x64\.venv\Scripts\pythonw.exe"
        $runner = Join-Path $PSScriptRoot "run_hidden_daemon.pyw"
        if ((Test-Path $pyw) -and (Test-Path $runner)) {
            Start-Process -FilePath $pyw -ArgumentList @($runner, "magnitude") -WindowStyle Hidden | Out-Null
            Write-Output "STARTED (hidden): Magnitude serve (127.0.0.1:10100)"
        }
    }
} else {
    Write-Output "ALREADY_RUNNING: Magnitude (127.0.0.1:10100)"
}
