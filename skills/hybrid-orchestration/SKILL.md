---
name: hybrid-orchestration
description: Orchestrate Gemini 4 Carbon/Neon (main orchestrator), Claude Sonnet 5.5/Neon/Hydrogen (workers via bounded agy -p/acp), and local-kit CLI (lk: 4060 8GB single GPU + 8845HS CPU-only RAG/Memory/PDF/Browser/CUA) inside Orca, Herdr, T3 Code, pi, or opencode.
---

# Hybrid Orchestration Playbook (Orca · Herdr · `agy` · `lk`)

## 1. Role Hierarchy (Verified `agy` Model Slugs)

| Layer | Model / Tool | Role |
| :--- | :--- | :--- |
| **Main Orchestrator** | `gemini-4-carbon-high` (`gemini-pro-orchestrator`)<br>`gemini-4-neon-high` (`gemini-pro-orchestrator-neon`) | Architecture, task decomposition, worktree coordination, final diff review |
| **Frontier Workers** | `claude-sonnet-5-5-high` / `medium`<br>`gemini-4-neon-medium`<br>`gemini-4-hydrogen-high` / `medium` | Multi-file implementation, complex debugging, fast execution loops (`hydrogen`) |
| **Local Support & High-Token Offload** | `lk` CLI (`local-kit`)<br>GPU: `qwen4b-agent` (Track A) or `bonsai-2.5-27b` (Track B)<br>CPU: Hybrid RAG + Agent Memory (`num_gpu=0`, 0 MB VRAM) | Sensitive data/files, PDF/doc reading, codebase RAG, browser playbooks & persistent CDP automation, Windows CUA |

## 2. Language & Token Economy Rule

- **Agent-to-Agent Handoffs = Concise English Only**: All inter-agent prompts, RAG summaries, memory notes, worker briefs, and sensitive summaries MUST be written in concise **English** to save tokens and keep instructions unambiguous across local/frontier models.
- **Korean Output**: Use Korean ONLY for final user-facing responses or when interacting with Korean web pages/UI elements.

## 3. Privacy & Bounded Execution Guardrails

1. **Sensitive Data & Files Stay On-Device**: Never pass secrets, tokens, PII, `.env*`, `.pem`, `.key`, `.sqlite*`, or private `.pdf`/`.docx`/`.hwp` files raw to frontier models. Run `lk sensitive "<prompt>" --file <path>` first.
2. **Bounded `agy -p` Only (No Infinite Loops)**: Always pass `--print-timeout` (e.g. `180s`) and attach the prompt directly to `-p` (`--model ... -p "<brief>"`). Never run unattended infinite retry/polling loops on `agy` or `agy acp`.
   - Complex patch worker: `agy --model claude-sonnet-5-5-high --mode=accept-edits --print-timeout 180s -p "<concise English brief>"`
   - Fast analysis/test worker: `agy --model gemini-4-hydrogen-high --mode=plan --print-timeout 120s -p "<concise English brief>"`
3. **Anti-Hallucination RAG Rule**: Use `lk rag query` to locate exact `file:Lstart-Lend` or `doc.pdf:p.N` citations first; always read the exact source lines before editing code.

## 4. `lk` Local Worker, Memory & Browser Commands

- `lk status` — Check active track (Track A 4B vs Track B Bonsai 27B), VRAM, CPU RAG, Memory, and CDP browser daemon.
- `lk rag index <dir-or-file>` / `lk rag query "<q>" --top-k 6 --summarize` — CPU-only BM25 + vector search (0 MB VRAM) with strict `[file:locator]` citations.
- `lk mem recall "<topic>" [--category playbook] [--domain example.com]` — Recall verified browser selectors, decisions, or cross-worker handoffs (0 MB extra VRAM).
- `lk mem save "<title>" "<concise English note>" --category playbook --domain example.com` — Persist working site selectors or handoff notes (auto-redacted).
- `lk mem export --output MEMORY.md` — Export compact workspace memory snapshot.
- `lk browse-daemon start|status|stop` — Run persistent loopback `127.0.0.1:9222` Edge CDP session so tabs & login state survive across CLI calls.
- `lk browse --url "<url>" --task "<question>" [--vision]` — Playwright ARIA diff turn (auto-attaches to live CDP daemon; single-frame <=1024px vision).
- `lk cua <action> [--hwnd <id>] [--vision-question "<q>"]` — Safety-blocked Windows UIA desktop automation.
- `lk pdf <file.pdf> "<question>" --start-page 1 --end-page 5 [--vision]` — Local PDF/DOCX/image analysis.
- `lk sensitive "<question>" --file <path>` — Fail-closed local English summary with deterministic secret/PII redaction.
- `lk ask "<prompt>" [--think] [--track a|b]` — Direct local GPU task (default Non-Thinking English).
