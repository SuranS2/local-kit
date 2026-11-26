# 보안 정책 (`SECURITY.md`)

## 신뢰 경계 및 통제 원칙

1. **로컬 엔드포인트 루프백 전용 강제 (`local_kit/config.py`)**
   - `validate_loopback_url`은 Ollama, `llama-server`, CPU 임베딩, CDP 브라우저 주소를 모두 `http`/`https` 및 `{"127.0.0.1", "localhost", "::1"}`로만 제한합니다.
   - `CpuRagConfig`는 `num_gpu != 0` 설정 시 `ValueError`를 발생시켜 임베딩 작업이 4060 GPU VRAM을 점유하지 못하게 차단합니다.

2. **민감 데이터 격리 및 결정적 마스킹 (`local_kit/config.py`, `local_kit/cpu_rag.py`, `local_kit/memory.py`)**
   - 디렉토리 인덱싱 시 `--include-sensitive`를 명시하지 않으면 민감 확장자(`.env*`, `.pem`, `.key`, `.sqlite*`, `.pdf`, `.docx`, `.hwp` 등)와 보호 경로(`.ssh`, `.aws`, `.codex`, `.gemini`)를 자동 제외합니다.
   - `lk mem save` 항목, 민감 RAG 청크, `chat_local` 응답/오류, CLI JSON 출력은 저장·출력 전 `redact_text`를 거쳐 시크릿·개인정보를 마스킹합니다.
   - 로컬 백엔드가 오프라인이면 민감 요청은 클라우드로 우회하지 않고 `ERR_LOCAL_PROVIDER_UNAVAILABLE`로 Fail-Closed 종료됩니다.

3. **안전한 서브프로세스 및 데스크톱 제어 차단 (`local_kit/tools.py`, `local_kit/runtime/win_cua.py`)**
   - 모든 외부 프로세스는 `shell=False` 및 명시적 인자 배열로만 실행합니다.
   - `lk browse-daemon`은 `--remote-debugging-address=127.0.0.1` 및 격리 프로필(`.lk_state/cdp-profile`)만 사용하며 `stop` 시 자신이 관리하는 PID만 종료합니다.
   - `win_cua.py`는 터미널(`cmd.exe`, `powershell.exe`, `pwsh.exe`, `windowsterminal.exe`), UAC/보안 창(`consent.exe`, `credentialuibroker.exe`), 패스워드 관리자(`1password.exe`, `bitwarden.exe`, `keepass.exe`) 자동화를 차단합니다.

4. **바운디드 프론티어 오케스트레이션 (`skills/hybrid-orchestration/SKILL.md`)**
   - 공식 `agy` / `agy -p` / `agy acp` 호출 시 명시적 `--print-timeout` 상한을 적용하며, 무인 무한 재시도 루프나 OAuth 자격 증명 스크래핑을 금지합니다.

## 주의사항

`.lk_state/`, `.env*`, 브라우저 프로필, 개인 스크린샷 파일은 절대 커밋하지 마세요. 모든 런타임 상태 디렉토리는 `.gitignore`로 차단되어 있습니다.
