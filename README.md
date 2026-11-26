# local-kit

**8 GB VRAM 노트북 GPU (예: RTX 4060 Laptop)** + **멀티코어 CPU (예: Ryzen 7 8845HS)** 환경에서 프론티어 오케스트레이터(**Orca**, **Herdr**, **T3 Code**, **`agy` / `agy -p` / `agy acp`**, **`pi`**, **`opencode`**, **`claude`**, **`codex`**)와 함께 쓰는 초경량 **CLI + 스킬** 로컬 워커 툴킷입니다.

무거운 MCP 스키마 토큰 낭비와 OAuth 계정 우회 리스크 없이, **단일 GPU 모델 100% 풀 GPU 상주 + VRAM 0 MiB CPU 전용 하이브리드 RAG · 공유 에이전트 메모리**를 제공합니다.

## 왜 `local-kit`인가?

- **8 GB VRAM CPU 폴백 문제 해결**: `Qwen 3.5 4B` (`num_ctx 32768`, Flash Attention, `q8_0` KV 캐시)를 **100% GPU(`~3.8 GB` VRAM, 여유 `~2.37 GiB`)**에 고정해 브라우저 탭·UI 비전이 함께 돌아도 RAM으로 밀리지 않습니다.
- **노는 CPU + 여유 RAM 활용 (`VRAM 0 MiB`)**: `SQLite FTS5 BM25 + qwen3-embedding:0.6b (num_gpu=0)`를 **100% CPU**로 돌려 코드·PDF RAG(`lk rag`)와 에이전트 간 공유 메모리(`lk mem`)를 처리합니다.
- **브라우저 자동화 헤비 유저 최적화**: Playwright ARIA diff(`pw_runner.js`), 루프백 영속 CDP 데몬(`lk browse-daemon`), 최신 1프레임 이미지 리사이즈(`<=1024px`), 도메인별 사이트 플레이북 메모리(`lk mem save --category playbook --domain ...`)를 제공합니다.
- **Track B (`Bonsai 2.5 27B`) 즉시 전환 지원**: [start_bonsai.ps1](scripts/start_bonsai.ps1)으로 `PTQ1_0-mtp` + `--no-mmproj-offload` 모드를 선택 운용할 수 있습니다.
- **보안 & 토큰 절약**: 민감 파일/텍스트는 로컬 격리(Fail-Closed + 정규식 마스킹)하고, 에이전트 간 작업 전달(Handoff)은 짧은 영어로 처리해 토큰을 아낍니다.

## 설계 문서 (초안 → 변경내역 → 최종안)

1. [01. 초기 구상 초안 및 8GB 하드웨어 평가](docs/01-draft-plan.md)
2. [02. 아키텍처 진화 및 의사결정 변경내역](docs/02-architecture-evolution.md)
3. [03. 최종 아키텍처 및 보안 청사진](docs/03-final-architecture.md)
4. [Orca & Herdr 실전 운영 가이드](ORCA_HERDR_GUIDE.md)
5. [보안 정책 (`SECURITY.md`)](SECURITY.md)
6. [포터블 에이전트 스킬 (`SKILL.md`)](skills/hybrid-orchestration/SKILL.md)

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
