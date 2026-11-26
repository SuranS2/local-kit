<#
.SYNOPSIS
  Track B launcher for PrismML Ternary Bonsai 2.5 27B (PTQ1_0-mtp) on RTX 4060 8GB + 8845HS CPU.
.DESCRIPTION
  Keeps the 27B ternary weights (5.54 GiB) 100% on GPU while offloading the 629MB vision projector
  (`mmproj-Q8_0.gguf`) to 8845HS CPU RAM (`--no-mmproj-offload`) so VRAM stays inside 8GB.
#>
param(
    [string]$LlamaServerExe = "llama-server.exe",
    [Parameter(Mandatory = $true)][string]$ModelPath,
    [string]$MmprojPath = "",
    [int]$ContextSize = 16384,
    [int]$Port = 8080
)

# Stop any loaded Ollama GPU model first to free full 8GB VRAM
$ErrorActionPreference = "SilentlyContinue"
ollama stop qwen4b-agent | Out-Null

$argsList = @(
    "-m", $ModelPath,
    "-ngl", "99",
    "-np", "1",
    "-fa", "on",
    "-c", "$ContextSize",
    "--cache-type-k", "q4_0",
    "--cache-type-v", "q4_0",
    "--jinja",
    "--temp", "1.0",
    "--top-p", "0.95",
    "--top-k", "20",
    "--min-p", "0",
    "--host", "127.0.0.1",
    "--port", "$Port"
)

if ($MmprojPath -and (Test-Path $MmprojPath)) {
    $argsList += @("--mmproj", $MmprojPath, "--no-mmproj-offload")
    Write-Host "Vision projector enabled on 8845HS CPU (--no-mmproj-offload): $MmprojPath" -ForegroundColor Cyan
}

Write-Host "Starting Track B (Bonsai 2.5 27B) on http://127.0.0.1:$Port/v1 ..." -ForegroundColor Green
& $LlamaServerExe @argsList
