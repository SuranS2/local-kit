# 02. Architecture Evolution & Decision Log (v1 → v2 → Final)

This document tracks every major architectural pivot and the concrete hardware/workflow evidence behind each change.

## Pivot 1: Dropping the Heavy MCP Hub (`openAntigravity` & `local-worker` MCP) → Pure CLI + Skill (`lk`)
- **What changed**: Removed the custom `openAntigravity` plugin/MCP/Web-UI hub and removed `local-worker` from `mcp_config.json`.
- **Why**:
  1. Control planes like **Orca**, **Herdr**, and **T3 Code** can invoke official **`agy`**, **`agy -p --print-timeout`**, and **`agy acp`** directly (with human-in-the-loop bounds, never unattended infinite loops), removing the need for an intermediary broker.
  2. Loading large MCP tool schemas across multiple parallel worktree agents burns thousands of context tokens every turn.
  3. A tiny CLI (`lk`) paired with a concise ~65-line `SKILL.md` works identically across **Orca, Herdr, T3 Code, `agy`, `pi`, `opencode`, `claude`, and `codex`** with **zero MCP schema overhead**.

## Pivot 2: Removing `9B` Models & Switching to Single-GPU Fixed Residency
- **What changed**: Deleted `qwen9b-agent` and `frob/qwen3.5-instruct:9b`; retuned `qwen4b-agent` from `num_ctx 64000` → **`32768`** with `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_KEEP_ALIVE=5m`, and `OLLAMA_MAX_LOADED_MODELS=2` (1 GPU model + 1 CPU-only embedding model).
- **Why**:
  1. Previously, `qwen4b-agent` (`num_ctx 64000`) spilled to `0% GPU (100% CPU)` on RTX 4060 8GB.
  2. Frequent 4B ↔ 27B GPU swapping flushes KV cache and adds 3–6s reload latency per phase. Because frontier workers (**Claude Sonnet 5.5**, **Gemini 4 Neon**, **Gemini 4 Hydrogen**) already handle hard multi-file coding (`DeepSWE` / `SWE-bench Pro` 2.5–3× above local 27B), locking **1 fast, vision-capable GPU model** avoids OOMs and keeps KV cache hot.
  3. Measured after tuning: `qwen4b-agent` runs at **`100% GPU` (`3.8 GB`, `32768 ctx`) with `~2.37 GiB` free VRAM** for Orca + Playwright browsers.
  4. **Track B (`Bonsai 2.5 27B PTQ1_0-mtp`)** remains wired as an optional offline/quota-saving track via `scripts/start_bonsai.ps1` (`--no-mmproj-offload -np 1 -c 16384 --cache-type-k q4_0 --cache-type-v q4_0`).

## Pivot 3: Putting the Idle Ryzen 7 8845HS CPU + 11GB Free RAM to Work (`0 MB VRAM`)
- **Evaluated options**:
  - **Option 1 (Adopted)**: CPU-only Hybrid RAG (`SQLite FTS5 BM25` + `qwen3-embedding:0.6b` with `options.num_gpu = 0`) + preprocessing (`PyMuPDF`, `rg`/`fd`, Playwright ARIA, Windows UIA). Uses ~1.0 GB RAM and **0 MiB VRAM**.
  - **Option 2 (Rejected)**: Running a second 1–2B generative model or `Liquid AI LFM3-VL-2B` (~2.3 GB RAM) on CPU. Unnecessary when `Qwen 3.5 4B` already runs vision natively on GPU with 2.37 GiB headroom, and wastes RAM needed by browser tabs.
  - **Option 3 (Deferred)**: Adding a standalone `Qwen3-Reranker-0.6B` server (~0.8–1.0 GB RAM). Ollama lacks a native `/api/rerank` endpoint, requiring an extra `llama-server --reranking` daemon that provides negligible gain for live browser automation.

## Pivot 4: Heavy Browser Automation & Shared Agent Memory (`lk mem` + `lk browse-daemon`)
- **What changed**: Added `lk mem` (SQLite FTS5 + CPU `qwen3-embedding:0.6b` agent memory & browser site playbooks, **0 MB extra VRAM/RAM**) and `lk browse-daemon` (loopback `127.0.0.1:9222` persistent isolated Edge CDP daemon).
- **Why**:
  1. Orca persists session JSONL transcripts and Herdr keeps terminals alive, but neither ships a cross-agent semantic memory store. Reusing `local-kit`'s existing CPU embedding engine gives all agents (`Carbon`, `Neon`, `Sonnet 5.5`, `Hydrogen`, `pi`, `opencode`, `lk`) Hermes-style persistent playbooks and `MEMORY.md` export without running an external memory server.
  2. Storing domain-verified Playwright selectors (`--category playbook --domain example.com`) eliminates 5–10 exploratory browser turns per session.
  3. Persistent loopback CDP keeps tabs, cookies, and ARIA diffs warm across CLI calls.

## Pivot 5: English Agent-to-Agent Handoff Policy
- **Rule**: Inter-agent briefs, RAG summaries, sensitive summaries, and memory entries default to **concise English** to reduce token count and maximize local model instruction adherence; Korean is reserved for final user responses and Korean UI/browser interactions.
