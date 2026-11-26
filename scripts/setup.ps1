<#
.SYNOPSIS
  RTX 4060 8GB + CPU 전용 하이브리드 RAG/메모리(`local-kit`) 원클릭 Windows 설치 스크립트.
.DESCRIPTION
  1. <repo>\bin 을 사용자 PATH에 추가해 Orca, Herdr, T3 Code, agy, pi, opencode 어디서나 `lk` 실행 가능.
  2. Ollama 8GB VRAM 최적화 사용자 환경변수 설정 (FA=1, KV=q8_0, 동시 로드 2개[GPU 1 + CPU 임베딩 1], Keep-Alive 5분).
  3. 선택적으로 Qwen 3.5 4B(instruct) + qwen3-embedding:0.6b 다운로드 및 32K `qwen4b-agent` 생성.
  4. 포터블 `hybrid-orchestration` 스킬을 Antigravity / pi / opencode 스킬 폴더에 동기화.
#>
param(
    [switch]$SkipOllamaPull,
    [switch]$SkipSkillInstall
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BinDir = Join-Path $RepoRoot "bin"

# 1. 사용자 PATH에 bin\ 추가 (중복 방지)
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($userPath -split ";" | Where-Object { $_.TrimEnd("\") -ieq $BinDir })) {
    $newPath = if ($userPath) { "$userPath;$BinDir" } else { $BinDir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host "[OK] User PATH에 $BinDir 추가 완료 (새 터미널에서 'lk' 사용 가능)." -ForegroundColor Green
} else {
    Write-Host "[OK] $BinDir 는 이미 User PATH에 등록되어 있습니다." -ForegroundColor Cyan
}

# 2. Ollama 8GB VRAM + CPU 전용 임베딩 동시 상주 환경변수 설정
[Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "2", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "5m", "User")
Write-Host "[OK] Ollama 사용자 환경변수 적용 완료 (FA=1, KV=q8_0, MAX_LOADED=2, KEEP_ALIVE=5m)." -ForegroundColor Green

# 3. 모델 다운로드 및 32K qwen4b-agent 생성
if (-not $SkipOllamaPull) {
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Write-Host "[..] frob/qwen3.5-instruct:4b 및 qwen3-embedding:0.6b 다운로드 중..." -ForegroundColor Yellow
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
        Write-Host "[OK] qwen4b-agent (num_ctx 32768) 생성 완료. Ollama 앱 재시작 시 환경변수가 적용됩니다." -ForegroundColor Green
    } else {
        Write-Warning "PATH에서 ollama를 찾을 수 없습니다. Ollama 설치 후 setup.ps1을 다시 실행하세요."
    }
}

# 4. Antigravity / pi / opencode 스킬 폴더에 hybrid-orchestration 동기화
if (-not $SkipSkillInstall) {
    $SkillSrc = Join-Path $RepoRoot "skills\hybrid-orchestration\SKILL.md"
    $SkillTargets = @(
        (Join-Path $env:USERPROFILE ".gemini\config\skills\hybrid-orchestration"),
        (Join-Path $env:USERPROFILE ".pi\agent\skills\hybrid-orchestration"),
        (Join-Path $env:USERPROFILE ".config\opencode\skills\hybrid-orchestration")
    )
    foreach ($dstDir in $SkillTargets) {
        New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
        Copy-Item $SkillSrc (Join-Path $dstDir "SKILL.md") -Force
        Write-Host "[OK] 스킬 동기화 완료: $dstDir\SKILL.md" -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "설치 완료! 아래 명령으로 확인하세요:" -ForegroundColor Green
Write-Host "  & '$BinDir\lk.cmd' status"
