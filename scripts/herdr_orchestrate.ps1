<#
.SYNOPSIS
  Launch a structured multi-agent workspace in Herdr (`hc.exe`) with:
  - Lead Orchestrator: Gemini 4 Carbon or Neon (`agy --model ...`)
  - Worker: Claude Sonnet 5.5, Gemini 4 Neon, or Gemini 4 Hydrogen
  - Local Support CLI: `lk rag / mem / pdf / browse / browse-daemon / cua / sensitive`
.EXAMPLE
  .\herdr_orchestrate.ps1 -Workspace "C:\dev\my-project" -LeadModel "gemini-4-carbon-high"
#>
param(
    [string]$Workspace = (Get-Location).Path,
    [ValidateSet("gemini-4-carbon-high", "gemini-4-neon-high", "gemini-pro-orchestrator", "gemini-pro-orchestrator-neon")]
    [string]$LeadModel = "gemini-4-carbon-high",
    [ValidateSet("claude-sonnet-5-5-high", "gemini-4-neon-medium", "gemini-4-hydrogen-high")]
    [string]$WorkerModel = "claude-sonnet-5-5-high"
)

$hcCmd = Get-Command hc -ErrorAction SilentlyContinue
$hc = if ($hcCmd) { $hcCmd.Source } else { Join-Path $env:LOCALAPPDATA "Programs\herdr-core\hc.exe" }
if (-not (Test-Path $hc)) {
    Write-Error "Herdr CLI (hc.exe) not found in PATH or $env:LOCALAPPDATA\Programs\herdr-core\hc.exe"
    exit 1
}

Push-Location $Workspace
try {
    & $hc server start | Out-Null
    Write-Host "Starting Herdr lead orchestrator ($LeadModel) and worker ($WorkerModel) in $Workspace..." -ForegroundColor Cyan
    & $hc run --bg --keep -- "agy --model $LeadModel"
    & $hc run --bg --keep -- "agy --model $WorkerModel"
    & $hc ls
    Write-Host ""
    Write-Host "Tips:" -ForegroundColor Green
    Write-Host "  - Attach to any terminal:  & '$hc' attach"
    Write-Host "  - Bounded one-shot worker: agy --model $WorkerModel --mode=plan --print-timeout 180s -p '<English brief>'"
    Write-Host "  - Local CPU RAG & memory:  lk rag index . ; lk mem recall '<topic>'"
    Write-Host "  - Persistent browser CDP:  lk browse-daemon start"
} finally {
    Pop-Location
}
