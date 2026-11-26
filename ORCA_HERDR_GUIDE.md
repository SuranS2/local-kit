# Orca & Herdr + `agy` + `local-kit` (`lk`) 실전 운영 가이드

## 1. 역할 분담 요약

| 계층 | 모델 / 명령 | 역할 |
| :--- | :--- | :--- |
| **메인 오케스트레이터** | `agy --model gemini-4-carbon-high`<br>`agy --model gemini-4-neon-high` | 아키텍처 설계, 작업 분해, 워크트리 배분, 최종 diff 리뷰 |
| **프론티어 작업자** | `agy --model claude-sonnet-5-5-high --print-timeout 180s -p "..."`<br>`agy --model gemini-4-neon-medium --print-timeout 180s -p "..."`<br>`agy --model gemini-4-hydrogen-high --print-timeout 120s -p "..."` | 멀티파일 구현, 디버깅, 빠른 실행 루프 (`Hydrogen`) |
| **로컬 서포트 (4060 8GB + 8845HS CPU)** | `lk rag` · `lk mem` · `lk browse-daemon` · `lk browse` · `lk cua` · `lk pdf` · `lk sensitive` | 민감정보 격리, PDF/문서 읽기, 코드 RAG 검색, 사이트 플레이북 메모리, 영속 브라우저 자동화 |

> **언어 규칙**: 에이전트 간 지시·요약·RAG·메모리는 **짧은 영어(English)**로 전달해 토큰을 절약하고, 최종 사용자 보고나 한국어 UI/브라우저 조작 시에만 한국어를 사용합니다.

---

## 2. 브라우저 자동화 + 공유 메모리 워크플로우 (핵심)

```powershell
# 1) 영속 CDP Edge 브라우저 시작 (127.0.0.1:9222, 격리 프로필 — 로그인·탭 유지)
lk browse-daemon start

# 2) 작업 전 기존 사이트 플레이북/셀렉터 기억 조회 (VRAM 0 MB)
lk mem recall "login popup selector" --category playbook --domain example.com

# 3) Playwright ARIA 브라우저 작업 (실행 중인 CDP 데몬에 자동 연결)
lk browse --url "https://example.com" --task "Find navigation menu and summary"

# 4) 검증된 셀렉터·작업 절차를 영구 저장 (시크릿 자동 마스킹)
lk mem save "example-nav-flow" "Dismiss modal via role:button:Close then use role:link:Docs" --category playbook --domain example.com

# 5) 필요 시 Orca/Herdr 워크스페이스에 MEMORY.md 스냅샷 내보내기
lk mem export --output MEMORY.md
```

---

## 3. Orca 세팅 & 사용법

1. Orca(`%LOCALAPPDATA%\Programs\orca`)에서 프로젝트 Git 워크트리를 엽니다.
2. **메인 탭 (오케스트레이터)**: `agy --model gemini-4-carbon-high` 또는 `gemini-4-neon-high` 실행.
3. **작업자 워크트리 탭**: `agy --model claude-sonnet-5-5-high` 또는 `gemini-4-hydrogen-high` (또는 `pi`/`opencode`) 실행.
4. 어떤 탭의 에이전트든 MCP 연결 없이 터미널에서 `lk rag`, `lk mem`, `lk browse`, `lk pdf`, `lk sensitive`를 직접 호출합니다.

---

## 4. Herdr 세팅 & 사용법

Herdr(`%LOCALAPPDATA%\Programs\herdr-core\hc.exe`)는 에이전트 상태(`working`/`blocked`/`done`)를 인식하는 영속 터미널 런타임입니다.

1. **원클릭 워크스페이스 기동**:
   ```powershell
   .\scripts\herdr_orchestrate.ps1 -Workspace "C:\dev\my-project"
   ```
2. **헤드 → 워커 제어 패턴 (무인 무한루프 금지, `hc wait` + `--print-timeout` 사용)**:
   ```powershell
   hc ls
   hc send <worker-id> "Run lk mem recall and lk rag query first, then patch auth.py"
   hc wait <worker-id>
   hc read <worker-id>
   ```
3. **`pi` / `opencode`에서 로컬 모델 직접 연결**:
   - Track A (기본 Ollama): Base URL `http://127.0.0.1:11434/v1`, Model `qwen4b-agent`
   - Track B (`Bonsai 2.5 27B`): Base URL `http://127.0.0.1:8080/v1`, Model `bonsai-2.5-27b`

---

## 5. Track A (`Qwen 3.5 4B`) ↔ Track B (`Bonsai 2.5 27B`) 전환

```powershell
# 현재 상태, VRAM, 메모리, CDP 브라우저 상태 확인
lk status

# Track B(Bonsai 2.5 27B PTQ1_0-mtp + CPU mmproj) 전환 시:
.\scripts\start_bonsai.ps1 `
  -LlamaServerExe "C:\tools\prism-llama\llama-server.exe" `
  -ModelPath "C:\models\Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf" `
  -MmprojPath "C:\models\Ternary-Bonsai-2.5-27B-mmproj-Q8_0.gguf"
lk track b

# 다시 Track A(Qwen 3.5 4B 100% GPU)로 복귀 시:
lk track a
```
