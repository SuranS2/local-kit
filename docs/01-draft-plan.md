# 01. 초기 구상 초안 및 8GB 하드웨어 평가 (v1)

## 해결하려는 문제

중급 윈도우 노트북(**Ryzen 7 8845HS · RTX 4060 Laptop 8GB VRAM · 32GB DDR5 RAM(평균 여유 ~11GB)**)에서 프론티어 코딩 에이전트(`Gemini 4`, `Claude Sonnet 5.5`, `OpenAI Codex`)를 대형 코드베이스, PDF, 브라우저 자동화, 민감 파일에 직접 붙이면 3가지 병목이 발생합니다.

1. **민감정보 유출 위험**: API 키, 개인정보, `.env*`, `.pem`, `.key`, `.pdf`, `.docx`, `.hwp` 등은 클라우드 구독/API로 원문이 넘어가면 안 됩니다.
2. **반복 작업의 토큰 소모**: 다중 턴 브라우저 자동화, PDF 읽기, 코드 서칭, 로그 요약이 프론티어 주간 할당량을 빠르게 녹입니다.
3. **8GB VRAM 장벽**: Windows 화면 컴포지팅(~1.0~1.5 GiB)을 빼면 RTX 4060 8GB의 실가용 VRAM은 **`~6.5 GiB`**입니다. 컨텍스트를 과도하게(`qwen4b` 64K, `qwen9b` 40K) 잡으면 Ollama가 조용히 **CPU RAM(`0% GPU`)으로 밀려** 속도가 급락합니다.

## v1 초기 초안 (이후 폐기됨)

초기 v1 프로토타입(`openAntigravity`)에서는 Antigravity CLI(`agy`), OpenAI Codex, Ollama 2종(`qwen4b-agent` + `qwen9b-agent`)을 중계하는 중앙 MCP 브리지 + 웹 콘솔을 구성하려 했습니다.

- **프라이버시 방화벽**: 오프라인에서 프롬프트/확장자를 분류해 민감 입력은 로컬 4B 영어 요약으로 차단하고 Ollama 오프라인 시 Fail-Closed.
- **계정 안전**: OAuth 토큰 스크래핑이나 자동 계정 순환(`auto_account_rotation = false`) 영구 금지, SHA-256 플랜 승인 게이트 적용.
- **RTX 4060 8GB 기준 로컬 모델 후보군 비교**:

| 모델 (양자화 / 크기) | 구조 | 4060 8GB 구동성 | 핵심 장단점 |
| :--- | :--- | :--- | :--- |
| **`Qwen 3.5 4B`** (`Q4_K_M`, ~3.4 GB) | Dense 하이브리드 + 네이티브 비전 | **100% GPU (`~3.8 GB` @ 32K, ~2.4 GiB 여유)** | 안정성·속도(`62~72 tok/s`)·브라우저 UI 비전 여유 최상 |
| **`Qwen 3.5 9B`** (`Q4_K_M`, ~6.1 GB) | Dense 하이브리드 + 네이티브 비전 | 빡빡함 (`16K` 한계, 브라우저 동시 시 스필) | 브라우저 VRAM과 충돌해 CPU 폴백 잦음 |
| **`Ternary Bonsai 2.5 27B`** (`PTQ1_0-mtp`, ~5.54 GiB) | Dense Qwen3.8-27B 삼진 압축 | 텍스트 전용 빡빡함 (`16K`, `q4_0` KV, 0~300MB 여유) | 로컬 코딩 최강(`SWE Verified 75.6%`), PrismML `llama.cpp` 포크 + CPU `mmproj` 필요 |
| **`Ternary Bonsai 2-9B`** (`Q2_0`/`PTQ1_0`, ~2.6~3.2 GB) | Dense Qwen3.5-9B 삼진 압축 | 100% GPU (`32K`) | Bonsai 2 세대 특성상 PrismML 포크 + 생각 루프/반복 패널티 튜닝 필요 |
| **`Gemma 4 E4B`** (`Q4_K_M`, ~5.34 GB) | 활성 4.5B / PLE ~8B | 빡빡함 (`~6.3 GB` w/ KV) | PLE 테이블 때문에 4B인데도 9B급 VRAM 점유 |
| **`GPT-OSS 20B`** (`MXFP4`, ~11.4 GB) | MoE (활성 3.6B) | 하이브리드 (`-ot .ffn_.*_exps.=CPU`, `18~26 tok/s`) | 비-Qwen 정식 4비트 MoE 대안, 시스템 RAM ~6GB 사용 |
| **`Fara-7B` / `UI-TARS-7B`** (~5.0 GB) | 7B GUI VLM | 다중 브라우저 탭 시 빡빡함 | 장시간 Playwright 세션에서 KV 여유 부족 |
| **`Gemma 4 26B-A4B` / `Inkling 2 Mini`** (16~20 GB) | 대형 MoE / 루프 | **8GB VRAM + 여유 RAM 11GB에서 비적합** | Windows 페이지파일 스왑 유발 |

### 하드웨어 교체 검토 (`Radeon 8060S` 64GB Strix Halo)
- **장점**: 통합 메모리로 30B MoE(`50~70 tok/s`) 및 64K~128K 컨텍스트 구동 가능.
- **Windows 환경 단점**: Windows ROCm(`gfx1151`) 불안정으로 Vulkan 폴백(긴 컨텍스트 속도 저하), BIOS UMA 수동 할당 버그, RTX 4060과 같은 `~256 GB/s` 대역폭(대형 Dense·첫 응답 TTFT 느림), OS+GPU 64GB 공유 한계(평소 21GB 사용 시 실가용 ~35~40GB), PrismML MTP 등 CUDA 전용 커널 이탈.
- **판단**: 하드웨어 교체 대신 현 RTX 4060 8GB + 8845HS Windows 노트북의 VRAM·CPU 배치를 최적화하는 방향이 실속 있음.
