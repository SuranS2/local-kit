<#
.SYNOPSIS
  Launch Basalt-Ada local inference server (EXL3 2.65 default + EXL3 3.17 on-demand swap) on 127.0.0.1:18080.
.DESCRIPTION
  Runs Basalt-Ada v0.9.0-ada.1 with 96K elastic k8v4 KV cache, DFlash2 speculative decoding,
  dynamic vision encoder + media-cache, 300s idle VRAM unload, and GBNF grammar support.
#>
param(
    [string]$BasaltDir = "D:\models\basalt\app\basalt-v0.9.0-ada.1-windows-x64",
    [string]$ConfigPath = "D:\models\basalt\basalt_config.json",
    [switch]$DisableGbnf,
    [switch]$Lazy,
    [switch]$Foreground
)

$ErrorActionPreference = "Stop"
if (-not $Foreground -and -not $DisableGbnf) {
    $pyw = Join-Path $BasaltDir ".venv\Scripts\pythonw.exe"
    $runner = Join-Path $PSScriptRoot "run_hidden_daemon.pyw"
    if ((Test-Path $pyw) -and (Test-Path $runner)) {
        Start-Process -FilePath $pyw -ArgumentList @($runner, "basalt") -WindowStyle Hidden | Out-Null
        Write-Host "Started Basalt-Ada silently in background (http://127.0.0.1:18080/v1). Use -Foreground for console logs." -ForegroundColor Green
        exit 0
    }
}
$exe = Join-Path $BasaltDir "bin\basalt.exe"
$py = Join-Path $BasaltDir ".venv\Scripts\python.exe"

if (-not (Test-Path $exe)) { throw "basalt.exe not found: $exe" }
if (-not (Test-Path $py)) { throw "Basalt venv python not found: $py" }
if (-not (Test-Path $ConfigPath)) { throw "Config not found: $ConfigPath" }

$argsList = @(
    "serve",
    "--config", $ConfigPath,
    "--python", $py,
    "--media-cache"
)
if (-not $DisableGbnf) {
    $argsList += @("--gbnf-grammar", "on")
}
if ($Lazy) {
    $argsList += @("--lazy")
}

Write-Host "Starting Basalt-Ada (qwen4-2.65 default + qwen4-3.17 on-demand, 96K elastic KV, idle-unload=300s) on http://127.0.0.1:18080/v1 ..." -ForegroundColor Green
Push-Location $BasaltDir
try {
    & $exe @argsList
} finally {
    Pop-Location
}
