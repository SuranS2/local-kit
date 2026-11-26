# 01. Initial Architecture Draft & Hardware Evaluation (v1)

## Problem Statement

Running frontier AI coding agents (`Gemini 4`, `Claude Sonnet 5.5`, `OpenAI Codex`) directly against large repositories, PDFs, browser automation loops, and confidential files creates three recurring bottlenecks on a mid-range Windows laptop (**Ryzen 7 8845HS · RTX 4060 Laptop 8GB VRAM · 32GB DDR5 RAM (~11GB free)**):

1. **Privacy Leakage Risk**: Secrets, PII, `.env*`, `.pem`, `.key`, `.pdf`, `.docx`, and `.hwp` files must never be sent raw to cloud subscriptions or APIs.
2. **Token Burn on Repetitive Work**: Multi-turn browser automation, PDF reading, code search, and log summarization rapidly exhaust frontier subscription quotas.
3. **8GB VRAM Wall**: After Windows desktop compositing (~1.0–1.5 GiB), usable VRAM on an RTX 4060 8GB laptop is **`~6.5 GiB`**. Oversized contexts (`num_ctx 64000` on 4B or `40960` on 9B) silently push Ollama models into CPU RAM (`0% GPU`), collapsing prefill and decode speeds.

## Initial Draft Approach (Later Superseded)

The initial v1 prototype explored building a centralized MCP bridge + Web Control Console (`openAntigravity`) to route between Antigravity CLI (`agy`), OpenAI Codex, and dual local Ollama models (`qwen4b-agent` + `qwen9b-agent`):

- **Privacy Firewall**: Classify prompts and file extensions offline; route sensitive inputs strictly to local 4B Ollama prompted in English, failing closed if offline.
- **Account Safety**: Explicitly forbid OAuth token scraping or automated multi-account rotation (`auto_account_rotation = false`); enforce SHA-256 plan approval gates.
- **Model Candidates Evaluated for RTX 4060 8GB**:

| Model (Quant / Footprint) | Architecture | 4060 8GB Feasibility | Key Trade-off |
| :--- | :--- | :--- | :--- |
| **`Qwen 3.5 4B`** (`Q4_K_M`, ~3.4 GB) | Dense hybrid + native vision | **100% GPU (`~3.8 GB` @ 32K, ~2.4 GiB free)** | Best stability, speed (`62–72 tok/s`), and UI vision headroom |
| **`Qwen 3.5 9B`** (`Q4_K_M`, ~6.1 GB) | Dense hybrid + native vision | Tight (`16K` max, near-zero browser headroom) | Frequently collided with browser VRAM and forced CPU spill |
| **`Ternary Bonsai 2.5 27B`** (`PTQ1_0-mtp`, ~5.54 GiB) | Dense Qwen3.8-27B ternary | Tight text-only (`16K`, `q4_0` KV, `0–300 MB` margin) | Strongest local coding (`SWE Verified 75.6%`), requires PrismML `llama.cpp` fork & CPU `mmproj` |
| **`Ternary Bonsai 2-9B`** (`Q2_0`/`PTQ1_0`, ~2.6–3.2 GB) | Dense Qwen3.5-9B ternary | 100% GPU (`32K`) | Bonsai 2 generation requires PrismML fork + strict thinking/repeat tuning to avoid loops |
| **`Gemma 4 E4B`** (`Q4_K_M`, ~5.34 GB) | 4.5B active / ~8B PLE | Tight (`~6.3 GB` w/ KV) | Almost as heavy in VRAM as a 9B model due to PLE tables |
| **`GPT-OSS 20B`** (`MXFP4`, ~11.4 GB) | MoE (3.6B active) | Hybrid offload (`-ot .ffn_.*_exps.=CPU`, `18–26 tok/s`) | Best non-Qwen 4-bit MoE fallback, consumes ~6 GB host RAM |
| **`Fara-7B` / `UI-TARS-7B`** (~5.0 GB) | 7B GUI VLM | Tight with live browser tabs | Less VRAM margin for long multi-tab Playwright sessions |
| **`Gemma 4 26B-A4B` / `Inkling 2 Mini`** (16–20 GB) | Large MoE / Looped | **Unsuitable** on 8GB VRAM + 11GB free RAM | Triggers Windows pagefile swap |

### Hardware Upgrade Sanity Check (`Radeon 8060S` 64GB Strix Halo)
- **Pros**: Unified memory handles 30B MoE models (`50–70 tok/s`) and 64K–128K context natively.
- **Cons on Windows**: Fragile Windows ROCm (`gfx1151`) forcing Vulkan fallback (long-context sag), manual BIOS UMA reservation bugs, same `~256 GB/s` bandwidth as RTX 4060 (slow large-Dense decode & TTFT), shared OS+GPU 64GB pool (~35–40GB usable when apps take ~21GB), and loss of CUDA-first kernels (e.g. PrismML MTP).
- **Verdict**: Optimize the existing RTX 4060 8GB + 8845HS Windows laptop first rather than switching hardware.
