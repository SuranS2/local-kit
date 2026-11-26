# 02. 아키텍처 진화 및 의사결정 변경내역 (v1 → v2 → 최종)

이 문서는 초기 구상에서 최종 `local-kit` 구조까지 바뀐 주요 설계 전환과 실측 근거를 기록합니다.

## 전환 1: 무거운 MCP 허브(`openAntigravity` 및 `local-worker` MCP) 제거 → 순수 CLI + 스킬(`lk`)
- **변경 내용**: `openAntigravity` 플러그인·MCP·웹 UI를 삭제하고 `mcp_config.json`에서 `local-worker` MCP 등록을 제거했습니다.
- **근거**:
  1. **Orca**, **Herdr**, **T3 Code** 같은 상위 컨트롤 플레인에서 공식 **`agy`**, **`agy -p --print-timeout`**, **`agy acp`**를 직접 호출하는 방식(무인 무한루프 제외)을 쓸 수 있게 되어 중간 브로커가 불필요해졌습니다.
  2. 여러 병렬 워크트리 에이전트에 거대한 MCP 툴 스키마를 물릴 때마다 매 턴 수천 토큰이 낭비됩니다.
  3. 단일 CLI(`lk`) + 간결한 `SKILL.md` 조합은 **Orca · Herdr · T3 Code · `agy` · `pi` · `opencode` · `claude` · `codex`** 어디에서나 MCP 오버헤드 `0`으로 동일하게 동작합니다.

## 전환 2: `9B` 모델 삭제 및 단일 GPU 모델 고정 상주
- **변경 내용**: `qwen9b-agent`, `frob/qwen3.5-instruct:9b`를 삭제하고, `qwen4b-agent`를 `num_ctx 64000 → 32768`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_KEEP_ALIVE=5m`, `OLLAMA_MAX_LOADED_MODELS=2`(GPU 1개 + CPU 임베딩 1개)로 튜닝했습니다.
- **근거**:
  1. 기존 `qwen4b-agent` (`num_ctx 64000`)는 8GB VRAM 한도를 넘어 `0% GPU (100% CPU)`로 실행되고 있었습니다.
  2. `4B ↔ 27B`를 매 턴 스위칭하면 KV 캐시가 증발하고 전환마다 `3~6초` 지연이 붙습니다. 고난도 멀티파일 코딩은 이미 상위 프론티어(`Claude Sonnet 5.5`, `Gemini 4 Neon`, `Gemini 4 Hydrogen`)가 훨씬 잘하므로(DeepSWE / SWE Pro 기준 로컬 27B 대비 2.5~3배), 로컬 GPU는 **안정적인 비전+고속 1모델**로 고정하는 편이 낫습니다.
  3. 튜닝 후 실측: `qwen4b-agent`가 **`100% GPU` (`3.8 GB`, `32768 ctx`)에 안착하고 Orca·Playwright용 VRAM `~2.37 GiB` 여유**를 확보했습니다.
  4. **Track B (`Bonsai 2.5 27B PTQ1_0-mtp`)**는 할당량 고갈/오프라인 대비 선택 트랙으로 `scripts/start_bonsai.ps1`(`--no-mmproj-offload -np 1 -c 16384 --cache-type-k q4_0 --cache-type-v q4_0`)에 남겨두었습니다.

## 전환 3: 노는 Ryzen 7 8845HS CPU + 여유 11GB RAM 투입 (`VRAM 0 MiB`)
- **검토한 3안**:
  - **1안 (채택)**: CPU 전용 하이브리드 RAG(`SQLite FTS5 BM25` + `qwen3-embedding:0.6b` `num_gpu=0`) + 전처리(`PyMuPDF`, `rg`/`fd`, Playwright ARIA, Windows UIA). RAM ~1.0 GB, **VRAM 0 MiB**.
  - **2안 (기각)**: CPU에 보조 비전/생성 모델(`Liquid AI LFM3-VL-2B`, RAM ~2.3 GB) 추가 상주. GPU 4B가 이미 비전을 고속으로 처리하며, 브라우저 다중 탭이 쓸 여유 RAM을 깎기 때문에 제외.
  - **3안 (보류)**: `Qwen3-Reranker-0.6B` 별도 서버 추가. Ollama가 `/api/rerank`를 기본 지원하지 않아 별도 `llama-server --reranking` 데몬 관리가 필요하며, 실시간 브라우저 자동화에는 실익이 적어 보류.

## 전환 4: 브라우저 자동화 중심 보강 (`lk mem` + `lk browse-daemon`)
- **변경 내용**: `lk mem`(SQLite FTS5 + CPU `qwen3-embedding:0.6b` 공유 에이전트 메모리 & 사이트 플레이북, **추가 VRAM/RAM 0 MB**)과 `lk browse-daemon`(루프백 `127.0.0.1:9222` 격리 Edge CDP 데몬)을 추가했습니다.
- **근거**:
  1. Orca는 세션 로그를 저장하고 Herdr는 터미널을 유지하지만, 여러 에이전트가 공유하는 시맨틱 메모리 DB는 내장되어 있지 않습니다. 기존 CPU 임베딩 엔진을 그대로 재사용해 외부 메모리 서버 없이 사이트별 셀렉터·결정사항·인수인계(`MEMORY.md`)를 공유합니다.
  2. 도메인별 먹히는 Playwright 셀렉터를 저장해 두면 다음 작업 시 초반 탐색 5~10턴을 줄일 수 있고, 영속 CDP 데몬은 로그인·열린 탭·ARIA diff를 유지합니다.

## 전환 5: 에이전트 간 영어 핸드오프 규칙
- **원칙**: 에이전트 간 지시·RAG 요약·메모리·민감정보 요약은 **짧은 영어(English)**로 주고받아 토큰과 오인식을 줄이고, 최종 사용자 답변 및 한국어 웹 UI 조작 시에만 한국어를 사용합니다.
