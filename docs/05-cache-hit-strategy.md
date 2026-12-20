# Local & Frontier Prompt Cache-Hit & On-Demand LSP Architecture

Target architecture and operating rules for maximizing KV/prefix cache hit rates across **Basalt-Ada (`qwen4-2.65`)**, **Magnitude (`Qwen3.5-4B`)**, **`pi`**, **`local-kit`**, and **Antigravity / Frontier models** (`Gemini`, `Claude`, `OpenAI`), while keeping **LSP MCP** disabled at `0 MB RAM / 0 tok` unless explicitly needed.

---

## 1. Target Architecture

```mermaid
flowchart TD
    subgraph Local["Local Stack (Basalt-Ada qwen4-2.65 · Gold P31 2TB)"]
        L1["Tier 1: VRAM/Pinned Checkpoint Pool (512 MiB)<br/>system prompt >=1024 tok + recent turns"]
        L2["Tier 2: RAM Conversation Cache (1024 MiB · eviction=value)<br/>Up to 4 conversations >=2048 tok parked during prefix switches"]
        L3["Tier 3: NVMe Disk Cache (8192 MiB · D:/models/basalt/conv_cache)<br/>Conversations >=8192 tok preserved across 180s conversation-idle & 600s idle-unload"]
        L1 -->|"Prefix displaced"| L2
        L2 -->|"RAM pressure / unload"| L3
        L3 -->|"Matching prefix returns"| L1
    end

    subgraph Frontier["Frontier Stack (Antigravity / Gemini · Claude · OpenAI)"]
        F1["Static Prefix Lock<br/>(Disabled plugins off, global rules/hooks stable)"]
        F2["5–7 min TTL & Preemptive /compact<br/>(Compact around 80K–100K before pauses or model swaps)"]
        F3["Single-Model Continuity<br/>(Avoid mid-session swaps at 200K+; compact first if switching)"]
        F4["Volatile Data Isolation & CLI Offload<br/>(rtk · rg · ast-grep · jq · lk)"]
    end

    subgraph OnDemandLSP["On-Demand LSP MCP (lsp-mcp plugin · disabled by default)"]
        M1["disabled=true -> 0 MB RAM / 0 tok at idle"]
        M2["SessionStart notice -> suggest enable ONLY for multi-file refactors"]
        M3["cclsp -> pyright · tsserver · jdtls · rust-analyzer · kotlin-ls · web/yaml"]
        M1 -.->|"Enable on request"| M2 --> M3
    end
```

---

## 2. Local Inference Cache Tiers (`Basalt-Ada` + `pi` + `local-kit`)

### Basalt-Ada 3-Tier KV Retention
Configured in `basalt_config.json` (`qwen4-2.65`, Basalt-Ada v0.9, `112K` (`114,688`) `k8v4`, `script-filter: auto`, `--ple-io direct`, `dflash2`):
- **Tier 1 (`checkpoint-pool-mib: 512`, `prompt-cache: 2`, `kv-resident: 20480`, `prompt-cache-root: 1024`)**: Caches system prompt + recent checkpoints in page-locked memory with 20K resident QSA KV cells in VRAM.
- **Tier 2 (`conversation-cache-mib: 1024`, `slots: 4`, `min-tokens: 2048`, `min-free-mib: 2560`, `eviction: "value"`)**: Keeps up to 4 displaced conversations in RAM (only while >=2.5 GiB physical RAM stays free above `ram-reserve-mib: 2048`) when alternating between `pi` and `local-kit`.
- **Tier 3 (`conversation-cache-disk-mib: 8192`, `disk-queue-mib: 1536`, `conversation-idle-seconds: 180`, `idle-unload: 600`)**: Saves `>=8,192`-token conversations to NVMe SSD (`D:/models/basalt/conv_cache`) on `180s` conversation idle or before `600s` model idle-unload (`LocalAI-Magnitude` disabled by default).
- **Observability**: `local_kit/llm.py` extracts `cached_tokens` & `cache_hit_pct` on every request, and `lk status` surfaces live `/metrics` `conversation` stats.

### `pi` & Single-GPU Rules (`~/.pi/agent/AGENTS.md`)
- Do not bounce `basalt` ↔ `magnitude` or toggle `reasoning_effort` mid-task unless needed.
- On `Qwen3.5-4B` (`32K`), `/compact` or open a new session around `16K`.
- On `qwen4-2.65` (`112K` / `114,688`), use `/tree` branches to preserve shared prefixes across experiments.

---

## 3. Frontier Cache Discipline (`GEMINI.md`)

1. **Protect the static prefix**: Keep unused plugins (`android-cli-plugin`, `chrome-devtools-plugin`, `egm`, `figma`, `gemini-api`, `lsp-mcp`) disabled and avoid modifying global instructions/hooks mid-session.
2. **Prevent 5–7 min TTL cold misses**: In long (`80K+`) sessions, run `/compact` before multi-minute breaks rather than re-feeding `200K–480K` cold prompts.
3. **Avoid mid-session model flips**: Switching models invalidates prefix cache immediately; compact before switching if a different tier is required.
4. **Shrink dynamic inputs**: Pipe noisy shell logs through `rtk`, inspect symbols with `ast-grep outline`, slice JSON with `jq`, and keep raw large files on-device via `lk`.

---

## 4. On-Demand LSP MCP (`lsp-mcp` Local Plugin)

Because Antigravity's `mcp_config.json` enables all global servers unconditionally, `cclsp` is packaged as a local plugin (`plugins/lsp-mcp/plugin.json` + `mcp_config.json`) disabled via `agy plugin disable lsp-mcp`.
- **Supported languages**: Python (`pyright-langserver`), TypeScript/JS (`typescript-language-server`), Java (`jdtls` via installed `redhat.java` + JDK 21), Rust (`rust-analyzer`), Kotlin (`kotlin-language-server`), HTML/CSS/JSON (`vscode-langservers-extracted`), YAML (`yaml-language-server`).
- **Activation policy**: Silent at rest (`0 MB RAM`, `0 tok`); `disabled_caps_hint.py` + `GEMINI.md` surface it **only** when multi-file symbol rename, call-hierarchy navigation, or workspace diagnostics are genuinely needed.

---

## 5. Measured Live Verification (G14 `RTX 4060 8 GB` · `Gold P31 2TB`)

| Scenario | Prompt Tokens | Cached Tokens (Hit %) | Prompt Prefill Time | Engine Cache Evidence |
| :--- | ---: | ---: | ---: | :--- |
| **Cold 13K baseline** | `13,087` | `0` (`0%`) | `17,151.4 ms` | Full prompt evaluation |
| **Tier 1+2 RAM park & resume** *(displaced by Session B, `8K` run)* | `8,128` | `8,113` (`99.8%`) | **`150.3 ms`** *(down from `33,385.2 ms`)* | `/metrics conversation.parked=1`, `222x` faster prefill |
| **Tier 3 NVMe disk restore** *(after full `POST /unload`)* | `13,120` | `13,098` (`99.8%`) | **`477.2 ms`** *(down from `17,151.4 ms`)* | `read 13098 tokens from disk in 181.5 ms`, `restored in 70.9 ms`, `36x` faster prefill |

* Disk threshold note: Basalt-Ada enforces an `8,192`-token floor for Tier-3 NVMe persistence; shorter turns (`<8,192`) remain RAM-only (`>=2,048` tokens).

