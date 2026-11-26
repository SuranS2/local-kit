# 03. 최종 아키텍처 및 보안 청사진

## 전체 토폴로지

```mermaid
flowchart TD
    CP["컨트롤 플레인: Orca (GUI·워크트리) 또는 Herdr (터미널 멀티플렉서)"]
    CP --> LEAD["메인 오케스트레이터 (agy / agy acp)\nGemini 4 Carbon · Gemini 4 Neon"]
    LEAD -->|"고난도 코딩·최종 검증\n(바운디드 agy --model ... --print-timeout -p)"| FRONT["프론티어 작업자\nClaude Sonnet 5.5 · Gemini 4 Neon · Gemini 4 Hydrogen"]
    LEAD -->|"문서·검색·민감·브라우저·CUA·메모리\n(순수 CLI + 스킬, MCP 오버헤드 0)"| LK["local-kit CLI (lk)"]

    LK --> CPU["8845HS CPU + 여유 RAM (VRAM 0 MiB)\nSQLite FTS5 + qwen3-embedding:0.6b (num_gpu=0)\nRAG · 에이전트 메모리(lk mem) · PyMuPDF · Playwright · UIA"]
    LK --> CDP["영속 루프백 CDP 브라우저\n127.0.0.1:9222 (.lk_state/cdp-profile)"]
    CPU -->|"Top-K 인용 청크 / 사이트 플레이북"| GPU["RTX 4060 8GB 단일 고정 모델\nTrack A (기본): Qwen 3.5 4B (100% GPU, 32K, ~2.4 GiB 여유)\nTrack B (선택): Bonsai 2.5 27B PTQ1_0-mtp (16K, CPU mmproj)"]
    GPU -->|"마스킹된 간결한 영어 요약 반환"| LEAD
```

## 실측 하드웨어 기준선 (RTX 4060 8GB Laptop + Ryzen 7 8845HS)

| 구성 요소 | 연산 장치 | 컨텍스트 | 메모리 점유 | 역할 |
| :--- | :--- | :--- | :--- | :--- |
| **`qwen4b-agent`** (`frob/qwen3.5-instruct:4b`) | **100% GPU** (CUDA) | `32768` (`q8_0` KV, FA ON) | `~3.8 GB` VRAM (`~2.37 GiB` 여유) | 비전, 브라우저/CUA 요약, PDF 읽기, 민감정보 영어 요약 |
| **`qwen3-embedding:0.6b`** (`num_gpu=0`) | **100% CPU** (Zen 4 AVX-512) | `4096` | `~1.0 GB` RAM (**`0 MiB` VRAM**) | 하이브리드 RAG (`lk rag`) + 공유 에이전트 메모리 (`lk mem`) |
| **영속 Edge CDP** (`lk browse-daemon`) | CPU + 브라우저 GPU | 탭 유지 | 격리 프로필 `.lk_state/cdp-profile` | 재기동·재로그인 없는 브라우저 자동화 및 ARIA diff 유지 |

## 명령어 인터페이스 (`lk`)

| 명령어 | 용도 | GPU / CPU 분담 |
| :--- | :--- | :--- |
| `lk status` | Track A/B 상태, VRAM, CPU RAG, 메모리, CDP 데몬 확인 | 로컬 조회 전용 |
| `lk rag index <경로>` / `lk rag query "<질문>" --summarize` | BM25 + CPU 벡터 하이브리드 검색 (`[파일:줄번호]` 인용 & `NOT_FOUND_IN_CONTEXT` 환각 방지) | 인덱싱/검색: **100% CPU** · 요약: **100% GPU** |
| `lk mem save / recall / list / export` | 워커 공유 메모리 & 사이트 플레이북 관리 (`MEMORY.md` 내보내기, 마스킹) | **100% CPU (`VRAM 0 MiB`)** |
| `lk browse-daemon start / status / stop` | `127.0.0.1:9222` 영속 Edge/Chrome CDP 세션 시작/조회/종료 | 격리 루프백 |
| `lk browse --url ... --task ... [--vision]` | Playwright ARIA diff 실행 (CDP 데몬 자동 재사용, 단일 프레임 <=1024px 비전) | Playwright: CPU · 요약: GPU |
| `lk cua <동작>` | 안전 차단 적용 Windows UI Automation 데스크톱 제어 | UIA: CPU · 비전: GPU |
| `lk pdf <파일> "<질문>" [--vision]` | 로컬 PyMuPDF/DOCX/이미지 추출 및 영어 요약 | 파싱: CPU · 요약: GPU |
| `lk sensitive "<질문>" --file <경로>` | 오프라인 시 Fail-Closed 동작하는 민감정보 로컬 영어 요약·마스킹 | **100% 로컬 GPU** |
| `lk track [a\|b]` | Track A (`qwen4b-agent`) ↔ Track B (`Bonsai 2.5 27B`) 기본 트랙 전환 | 설정 전환 |

## 보안 보증 원칙

1. **엄격한 루프백 검증**: Ollama, `llama-server`, CPU 임베딩, CDP 주소 모두 `{127.0.0.1, localhost, ::1}`만 허용.
2. **민감 작업 Fail-Closed**: 로컬 백엔드 오프라인 시 클라우드 폴백 없이 `ERR_LOCAL_PROVIDER_UNAVAILABLE` 반환.
3. **결정적 마스킹**: API 키·개인키·JWT/Bearer 토큰·이메일·한국 전화번호/주민번호를 SQLite 저장 전·CLI 출력 전에 정규식 마스킹.
4. **CPU 임베딩 강제**: `CpuRagConfig`는 `num_gpu != 0` 설정을 거부해 4060 VRAM 침범 차단.
5. **안전한 서브프로세스 & CUA 차단**: `shell=False` 강제, `agy --print-timeout` 상한, `win_cua.py`에서 터미널·UAC·패스워드 관리자 차단.
