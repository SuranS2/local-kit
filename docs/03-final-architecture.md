# 03. Final Architecture & Portable Setup Blueprint

## System Topology

```mermaid
flowchart TD
    CP["Control Plane: Orca (GUI/Worktrees) or Herdr (Terminal Multiplexer)"]
    CP --> LEAD["Main Orchestrator (agy / agy acp)\nGemini 4 Carbon · Gemini 4 Neon"]
    LEAD -->|"Complex coding & verification\n(bounded agy --model ... --print-timeout -p)"| FRONT["Frontier Workers\nClaude Sonnet 5.5 · Gemini 4 Neon · Gemini 4 Hydrogen"]
    LEAD -->|"Docs · Search · Sensitive · Browser · CUA · Memory\n(Pure CLI + Skill, zero MCP overhead)"| LK["local-kit CLI (lk)"]

    LK --> CPU["8845HS CPU + Free RAM (0 MiB VRAM)\nSQLite FTS5 + qwen3-embedding:0.6b (num_gpu=0)\nRAG · Agent Memory (lk mem) · PyMuPDF · Playwright · UIA"]
    LK --> CDP["Persistent Loopback CDP Browser\n127.0.0.1:9222 (.lk_state/cdp-profile)"]
    CPU -->|"Top-K cited chunks / Playbooks"| GPU["RTX 4060 8GB Single Fixed Model\nTrack A (Default): Qwen 3.5 4B (100% GPU, 32K, ~2.4 GiB free)\nTrack B (Optional): Bonsai 2.5 27B PTQ1_0-mtp (16K, CPU mmproj)"]
    GPU -->|"Concise English redacted handoff"| LEAD
```

## Measured Hardware Baseline (RTX 4060 8GB Laptop + Ryzen 7 8845HS)

| Component | Processor | Context | Memory Footprint | Role |
| :--- | :--- | :--- | :--- | :--- |
| **`qwen4b-agent`** (`frob/qwen3.5-instruct:4b`) | **100% GPU** (CUDA) | `32768` (`q8_0` KV, FA ON) | `~3.8 GB` VRAM (`~2.37 GiB` free) | Vision, browser/CUA summaries, PDF reading, sensitive English summaries |
| **`qwen3-embedding:0.6b`** (`num_gpu=0`) | **100% CPU** (Zen 4 AVX-512) | `4096` | `~1.0 GB` RAM (**`0 MiB` VRAM**) | Hybrid RAG (`lk rag`) + Shared Agent Memory (`lk mem`) |
| **Persistent Edge CDP** (`lk browse-daemon`) | CPU + Browser GPU | Persistent tabs | Isolated `.lk_state/cdp-profile` | Zero-restart browser automation with preserved login/ARIA diff |

## Command Surface (`lk`)

| Command | Purpose | GPU / CPU Split |
| :--- | :--- | :--- |
| `lk status` | Inspect Track A/B health, VRAM, CPU RAG, Memory, CDP daemon | Local read-only |
| `lk rag index <path>` / `lk rag query "<q>" --summarize` | Hybrid BM25 + CPU vector search with `[file:locator]` citations & `NOT_FOUND_IN_CONTEXT` guard | Index/Search: **100% CPU** · Summarize: **100% GPU** |
| `lk mem save / recall / list / export` | Cross-agent working memory & browser site playbooks (`MEMORY.md` export, redacted) | **100% CPU (`0 MiB` VRAM)** |
| `lk browse-daemon start / status / stop` | Manage persistent loopback `127.0.0.1:9222` Edge/Chrome CDP session | Isolated loopback |
| `lk browse --url ... --task ... [--vision]` | Playwright ARIA diff turn (auto-attaches to CDP daemon if active; single-frame <=1024px vision) | Playwright: CPU · Summary: GPU |
| `lk cua <action>` | Safety-blocked Windows UI Automation desktop control | UIA: CPU · Vision: GPU |
| `lk pdf <file> "<q>" [--vision]` | Local PyMuPDF/DOCX/image extraction & English summary | Parse: CPU · Summary: GPU |
| `lk sensitive "<q>" --file <path>` | Fail-closed on-device English summary with deterministic secret/PII redaction | **100% Local GPU** |
| `lk track [a\|b]` | Switch default GPU backend between Track A (`qwen4b-agent`) and Track B (`Bonsai 2.5 27B`) | Config toggle |

## Security Guarantees

1. **Strict Loopback Enforcement**: All Ollama, `llama-server`, embedding, and CDP URLs are validated against `{127.0.0.1, localhost, ::1}`.
2. **Fail-Closed Sensitive Processing**: Offline local backends return `ERR_LOCAL_PROVIDER_UNAVAILABLE` with zero cloud fallback.
3. **Deterministic Redaction**: Secrets (API keys, private keys, JWT/Bearer tokens) and PII (emails, Korean RRN/phone) are redacted before storing in SQLite RAG/Memory and before printing CLI output.
4. **Hard CPU-Only Embedding Guard**: `CpuRagConfig` rejects any `num_gpu != 0`.
5. **Safe Subprocess & CUA Boundaries**: `shell=False` everywhere, bounded `agy --print-timeout`, and `win_cua.py` blocks terminals, UAC prompts, and password managers.
