<#
.SYNOPSIS
  One-click portable Windows setup for local-kit (RTX 4060 8GB + CPU-only Hybrid RAG/Memory).
.DESCRIPTION
  1. Adds <repo>\bin to User PATH so `lk` works from any terminal (Orca, Herdr, T3 Code, agy, pi, opencode).
  2. Sets Ollama 8GB VRAM User environment variables (Flash Attention, q8_0 KV, 2 loaded models: 1 GPU + 1 CPU embed).
  3. Optionally pulls Qwen 3.5 4B (instruct) + qwen3-embedding:0.6b and creates the 32K `qwen4b-agent` profile.
  4. Installs the portable `hybrid-orchestration` skill into ~/.gemini/config/skills/.
#>
param(
    [switch]$SkipOllamaPull,
    [switch]$SkipSkillInstall
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BinDir = Join-Path $RepoRoot "bin"

# 1. Add bin\ to User PATH idempotently
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($userPath -split ";" | Where-Object { $_.TrimEnd("\") -ieq $BinDir })) {
    $newPath = if ($userPath) { "$userPath;$BinDir" } else { $BinDir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host "[OK] Added $BinDir to User PATH (open a new terminal to use 'lk')." -ForegroundColor Green
} else {
    Write-Host "[OK] $BinDir is already in User PATH." -ForegroundColor Cyan
}

# 2. Configure Ollama environment variables for 8GB VRAM + CPU-only embedding co-residency
[Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "2", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "5m", "User")
Write-Host "[OK] Set Ollama User env vars (FA=1, KV=q8_0, MAX_LOADED=2, KEEP_ALIVE=5m)." -ForegroundColor Green

# 3. Pull models and build 32K qwen4b-agent Modelfile
if (-not $SkipOllamaPull) {
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Write-Host "[..] Pulling frob/qwen3.5-instruct:4b and qwen3-embedding:0.6b ..." -ForegroundColor Yellow
        ollama pull frob/qwen3.5-instruct:4b
        ollama pull qwen3-embedding:0.6b

        $mfPath = Join-Path $env:TEMP "Modelfile.qwen4b-agent"
        @"
FROM frob/qwen3.5-instruct:4b
PARAMETER num_ctx 32768
PARAMETER temperature 0.4
PARAMETER top_k 20
PARAMETER top_p 0.95
PARAMETER presence_penalty 1.2
"@ | Set-Content -Path $mfPath -Encoding UTF8
        ollama create qwen4b-agent -f $mfPath
        Remove-Item $mfPath -Force -ErrorAction SilentlyContinue
        Write-Host "[OK] Created qwen4b-agent (num_ctx 32768). Restart Ollama app to apply env vars." -ForegroundColor Green
    } else {
        Write-Warning "Ollama not found in PATH. Install Ollama first, then re-run setup.ps1."
    }
}

# 4. Install portable hybrid-orchestration skill
if (-not $SkipSkillInstall) {
    $SkillSrc = Join-Path $RepoRoot "skills\hybrid-orchestration\SKILL.md"
    $SkillDstDir = Join-Path $env:USERPROFILE ".gemini\config\skills\hybrid-orchestration"
    New-Item -ItemType Directory -Force -Path $SkillDstDir | Out-Null
    Copy-Item $SkillSrc (Join-Path $SkillDstDir "SKILL.md") -Force
    Write-Host "[OK] Installed skill to $SkillDstDir\SKILL.md" -ForegroundColor Green
}

Write-Host ""
Write-Host "Setup complete! Verify with:" -ForegroundColor Green
Write-Host "  & '$BinDir\lk.cmd' status"
