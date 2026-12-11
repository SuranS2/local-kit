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
    try { Stop-ScheduledTask -TaskName "LocalAI-Basalt","LocalAI-Magnitude" -ErrorAction SilentlyContinue } catch {}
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
        $basaltDir = "D:\models\basalt\app\basalt-v0.7.2-ada.4-windows-x64"
        $exe = Join-Path $basaltDir "bin\basalt.exe"
        $py = Join-Path $basaltDir ".venv\Scripts\python.exe"
        $cfg = "D:\models\basalt\basalt_config.json"
        if ((Test-Path $exe) -and (Test-Path $cfg)) {
            Start-Process -FilePath $exe `
                -ArgumentList @("serve", "--config", $cfg, "--python", $py, "--media-cache", "--gbnf-grammar", "on", "--lazy") `
                -WorkingDirectory $basaltDir `
                -RedirectStandardOutput (Join-Path $logDir "basalt_daemon.out.log") `
                -RedirectStandardError (Join-Path $logDir "basalt_daemon.err.log") `
                -WindowStyle Hidden | Out-Null
            Write-Output "STARTED: Basalt-Ada (--lazy, 127.0.0.1:18080)"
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
        $magCmd = Get-Command magnitude.exe -ErrorAction SilentlyContinue
        if ($magCmd) {
            Start-Process -FilePath $magCmd.Source `
                -ArgumentList @("serve") `
                -RedirectStandardOutput (Join-Path $logDir "magnitude_daemon.out.log") `
                -RedirectStandardError (Join-Path $logDir "magnitude_daemon.err.log") `
                -WindowStyle Hidden | Out-Null
            Write-Output "STARTED: Magnitude serve (127.0.0.1:10100)"
        }
    }
} else {
    Write-Output "ALREADY_RUNNING: Magnitude (127.0.0.1:10100)"
}
