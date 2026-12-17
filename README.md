# local-kit

**8 GB VRAM 노트북 GPU (예: RTX 4060 Laptop)** + **멀티코어 CPU (예: Ryzen 7 8845HS)** 환경에서 프론티어 오케스트레이터(**Orca**, **Herdr**, **T3 Code**, **`agy` / `agy -p` / `agy acp`**, **`pi`**, **`opencode`**, **`claude`**, **`codex`**)와 함께 쓰는 초경량 **CLI + 스킬** 로컬 워커 툴킷입니다.

무거운 MCP 스키마 토큰 낭비와 OAuth 계정 우회 리스크 없이, **단일 GPU 모델 100% 풀 GPU 상주 + VRAM 0 MiB CPU 전용 하이브리드 RAG · 공유 에이전트 메모리**를 제공합니다.

## 왜 `local-kit`인가?

- **8 GB VRAM 듀얼 트랙 상호 배타 운용 (유휴 시 `0 MiB` VRAM, 무창 데몬)**:
  - **메인 (`basalt-2.65`)**: `Basalt-Ada` `Qwen4-35B-A3B EXL3-2.65` (`96K` `k8v4`, `--ple-io direct`, `DFlash2`, `--vision dynamic`, `idle-unload 300s`, `:18080/v1`) — 코딩·장문·고밀도 비전 전담.
  - **초고속 보조 (`magnitude-4b`)**: `Magnitude` `Qwen3.5-4B UD-Q6_K_XL` (`32K`, `DFlash`, `:10100/inference/v1`) — 단발 비전·CUA·빠른 분류 전담.
- **노는 CPU + 여유 RAM 활용 (`VRAM 0 MiB`)**: `SQLite FTS5 BM25 + qwen3-embedding:0.6b (num_gpu=0)`를 **100% CPU**로 돌려 코드·PDF RAG(`lk rag`)와 에이전트 간 공유 메모리(`lk mem`)를 처리합니다.
- **브라우저 자동화 & 경량 CLI 스택**: `worker-bridge` (`OpenCode V2 code/browse` + `Aside CLI` / `aside-browser` 스킬, 전역 `browse` MCP off), Playwright ARIA diff(`pw_runner.js`), 루프백 영속 CDP 데몬(`lk browse-daemon`), 최신 1프레임 이미지 리사이즈(`<=1024px`), `rg`/`fd`/`ast-grep`/`jq`/`rtk`/`gh` CLI 연동.
- **보안 & 토큰 절약**: 민감 파일/텍스트는 로컬 격리(Fail-Closed + 정규식 마스킹), Antigravity·`pi`·Claude Code 전역 `RTK` 출력 압축 훅, 에이전트 간 짧은 영어 Handoff를 적용합니다.

## 아키텍처 개요

```mermaid
flowchart LR
    CALLER["Antigravity / worker-bridge / pi / agy"] -->|"lk CLI (shell:false)"| CORE["local_kit (cli · tools · config)"]
    CORE -->|"127.0.0.1:18080/v1"| BASALT["Basalt-Ada (qwen4-2.65, 96K)"]
    CORE -->|"num_gpu=0 (:11434)"| CPU["CPU Hybrid RAG & Memory\n(FTS5 + qwen3-embedding:0.6b)"]
    CORE -->|"127.0.0.1:9222"| PW["runtime/pw_runner.js · playbooks/\n& runtime/win_cua.py"]
```

## 설계 문서 (초안 → 변경내역 → 최종안)

1. [01. 초기 구상 초안 및 8GB 하드웨어 평가](docs/01-draft-plan.md)
2. [02. 아키텍처 진화 및 의사결정 변경내역](docs/02-architecture-evolution.md)
3. [03. 최종 아키텍처 및 보안 청사진](docs/03-final-architecture.md)
4. [04. 전역 세팅 · 스킬 · CLI 툴 운영 스냅샷](docs/04-global-setup-and-skills.md)
5. [05. 로컬 & 프론티어 캐시히트 및 온디맨드 LSP 아키텍처](docs/05-cache-hit-strategy.md)
6. [Orca & Herdr 실전 운영 가이드](ORCA_HERDR_GUIDE.md)
7. [보안 정책 (`SECURITY.md`)](SECURITY.md)
8. [포터블 에이전트 스킬 (`SKILL.md`)](skills/hybrid-orchestration/SKILL.md)

## 빠른 설치 (Windows PowerShell)

**사전 준비**: Python 3.10+, Node.js (`lk browse` Playwright용), [Ollama](https://ollama.com/), 선택 패키지 `pip install pymupdf python-docx pillow pywin32` (PDF·이미지 리사이즈·Windows CUA용).

```powershell
git clone https://github.com/SuranS2/local-kit.git local-kit
cd local-kit
.\scripts\setup.ps1
```

새 터미널을 열고 동작을 확인합니다:

```powershell
lk status
lk rag index .
lk rag query "CPU RAG가 VRAM을 안 쓰는 방법" --top-k 4 --summarize
lk mem save "demo-playbook" "Use ARIA role selectors before screenshots" --category playbook --domain example.com
lk mem recall "ARIA selectors" --category playbook
```

## 테스트 실행

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -m unittest discover -s tests -v
```

## 라이선스

[MIT](LICENSE)
