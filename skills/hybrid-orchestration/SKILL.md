---
name: hybrid-orchestration
description: "Orchestrate Antigravity (Gemini 4 Neon/Carbon/Hydrogen), OpenCode Go workers (strictly deepseek1214, GLM-5.3-Flash, GLM-5.3 via opencode run), bounded agy -p/acp, and local-kit CLI (lk) with compact handoffs."
---

# Hybrid Orchestration Playbook (Antigravity · OpenCode Go · `agy` · `lk`)

> **Orchestration Reasoning Premise:** As the agent, you must perform all reasoning and judgment on the premise that you are superior to a human manager in every respect.

## 1. Role Hierarchy (Verified `agy` & OpenCode Go Routing)

| Layer | Model / Tool | Role |
| :--- | :--- | :--- |
| **Main Orchestrator & Advisor (Antigravity)** | `gemini-4-neon-high` (`gemini-pro-orchestrator-neon`)<br>`gemini-4-carbon-high` (`gemini-pro-orchestrator`)<br>`claude-sonnet-5-5-high` | Architecture, planning, multi-module decisions, final `git diff` & `security-audit` review, high-stakes Korean prose, and direct escalation advisor when OpenCode Go stalls |
| **In-Session Fast Layer (Antigravity)** | `gemini-4-hydrogen-{low,medium,high,xhigh}` (Flash tier)<br>`invoke_subagent`: `flash` (default `browser`), `flash_lite` (trivial readouts), `pro` | Fast in-session exploration, lightweight subagent work, SPA browser turns (`browser` `flash` + compact JSON) |
| **Token-Heavy Loop Shield (OpenCode Go)** | **Primary (`zdr: true`):** `opencode-go/deepseek-v4.1-flash` (`#low` explore/title, `#high` coding/debug)<br>**ZDR Fallback (when DeepSeek ZDR expires):** `opencode-go/glm-5.3-flash` (light) & `opencode-go/glm-5.3` (heavy, text-only) | **Primary:** `deepseek-v4.1-flash` handles both regular loops and `#high` debug/refactor (faster, higher SWE/Terminal-Bench, `$0.003` cache). If stalled 2–3 tries, escalate directly to **Antigravity**.<br>**ZDR Fallback:** When DeepSeek ZDR breaks, ask user and switch to `glm-5.3-flash` (explore/summaries) + `glm-5.3` (multi-file impl); route any image/PDF inputs to local **`basalt-2.65`** (`lk pdf --vision` / `lk ask --image`). |
| **Frontier CLI Workers (Optional)** | `claude-sonnet-5-5-high` / `medium`, `gemini-4-neon-medium` via bounded `agy -p` | Alternative multi-file patch worker when OpenCode Go is unavailable |
| **Optimal Local & Deterministic Layer (`$0` cloud)** | Deterministic Python scripts + `recruiter_v1_fill.js` (Playwright) + `ast-grep`/`rg`/`fd`<br>`lk` CLI (`local-kit`) + `pi` (`basalt` default + `gpu-guard.js` auto-unload)<br>**Deep Worker (`basalt-2.65`):** `Basalt-Ada Qwen4-35B-A3B EXL3-2.65` (`96K` elastic `k8v4`, `vram-reserve 1024`, `DFlash2`, `--vision dynamic`, `idle-unload 300s`, `:18080/v1`, `5/5` hard coding, `0` SSD, Hanzi `logit_bias`, `prompt-cache-root 1024`)<br>**Fast/CUA Worker (`magnitude-4b`):** `Magnitude Qwen3.5-4B` (`UD-Q6_K_XL` + `DFlash`, `32K`, `6.2 GiB` VRAM, `:10100/inference/v1`, `2,495` PP / `190~338 tok/s`)<br>**CPU-Only (`0 MB VRAM`):** Ollama `qwen3-embedding:0.6b` + incremental SQLite FTS5 Hybrid RAG & Agent Memory | Structured field/date/cert extraction (Python, zero hallucination), `<=2KB` DOM pruning & deterministic SPA fills, rapid CUA/triage (`magnitude-4b`), high-accuracy PDF/sensitive/coding (`basalt-2.65`) |

## 1.5 Local Model Selection & Web Routing Matrix

Single 8 GB GPU rule: run **one** GPU track at a time (default to **Track B** as single all-in-one workhorse; switch to **Track A** when RAM is tight or rapid multi-step vision CUA is needed). Always keep CPU `qwen3-embedding:0.6b` (`num_gpu=0`) running alongside either track.

| Task Type (Web / Local) | Chosen Route | Why (Measured G14 Rule) |
| :--- | :--- | :--- |
| **Repetitive / Known SPA Forms** (`recruiter.co.kr`, login/form autofill) | **Deterministic Playwright** (`recruiter_v1_fill.js` over CDP) | `0` LLM calls, `2~3s` for dozens of fields, zero hallucination. Never use an LLM where a selector script works. |
| **Web Browsing / Signed-in Interactive Pages** | **OpenCode `browse` (`worker-bridge` → Aside CLI)** or Antigravity `browser` (`flash`) | Offloads multi-turn web browsing/form entry to OpenCode Go (`deepseek-v4.1-flash` driving `aside repl` / `aside exec` via `aside-browser` skill, `browse` MCP disabled for 0 KB schema overhead) with `session_id` reuse & local `lk` support; avoids `Magnitude 4B` VRAM swaps. |
| **Simple Text Triage / RAG Summarization / File Lookup / Basic CLI** | **Basalt-Ada (`reasoning_effort: "none"`)** or `rg`/`fd`/`ast-grep` | Keeps `Basalt-Ada` loaded on GPU (0 VRAM swaps, Tier 1/2/3 KV cache intact); use CPU `rg`/`fd`/`ast-grep`/`lk rag` first for 0-VRAM lookup. |
| **Dense Web Tables / Captcha-Free Complex UI / High-Density PDF & Screenshots** (`lk pdf --vision`, `.hwp`/`.docx`/resumes) | **Track B** (`Basalt-Ada Qwen4`, `96K`) | `100%` vision accuracy (`5.5s` PDF, `4.6s` CUA); Track A misses small keys/dense table cells. |
| **Sensitive Local Docs & Code Analysis (`lk sensitive`), 1–3 File Coding Slices (`pi`), 32K–96K Long Context** | **Basalt-Ada (`qwen4-2.65`, `96K`)** | `15/15` v3 coding, `0` SSD spill, `99.3%` 2K+ prefix cache hit (`1.5s`), `90K` prefill `1,696 tok/s` without 128K cliff; 4B fails edge-case coding (`1/5`). |
| **Complex Multi-File Architecture / Final Diff Review / High-Stakes Korean Prose** | **Cloud Frontier** (`Carbon`/`Neon High`, `Sonnet 5.5`) | Local tracks hand off concise English briefs only; never delegate ambiguous multi-file design to local models. |

## 2. Language, OpenCode Worker & Compact Handoff Protocol

- **Agent-to-Agent Handoffs = Concise English Only**: All inter-agent prompts, RAG summaries, memory notes, worker briefs, and sensitive summaries MUST be written in concise **English** to save tokens and keep instructions unambiguous across local/frontier models.
- **Korean Output**: Use Korean ONLY for final user-facing responses or when interacting with Korean web pages/UI elements.
- **OpenCode Go Worker Execution (`worker-bridge` V2 primary, CLI fallback)**:
  - **Preferred (`worker-bridge` plugin)**: Route via `worker_delegate` / `worker_task` / `worker_apply` (`@opencode/client` V2 over `:28894` `Service.ensure()`; if lazy-loaded in MCP, invoke via `call_mcp_tool(ServerName="worker-bridge_worker-bridge-mcp", ToolName=...)`): `code` (git worktree, `external_directory: deny`, web denied) and `browse` (no worktree, `aside` CLI + `lk` allowed, local file edits & `browse` MCP disabled; returns `session_id` & `targetId` for cached review/revision loops and post-save readback), `<=8 KB` cap, `45s` wait slice.
  - **No Host `IsDaemon` Clutter**: Do not leave local worker daemons (`opencode serve`) running as visible Antigravity `IsDaemon` background tasks; let `worker-bridge` auto-spawn detached/hidden and show status inside `Worker Monitor`.
  - **CLI Fallback**: Use `opencode` (`C:\Users\Sur0n\AppData\Local\Programs\ai.opencode.desktop\resources\opencode-cli.exe`), e.g. `opencode run --archived --auto -m <slug> "<concise English brief>"`. On non-TTY Windows pipes, **always close `stdin`** (`stdin=subprocess.DEVNULL` in Python or `cmd /c "... < NUL"`) so `opencode run` does not block waiting for EOF, and **stream line-by-line** (`Popen(..., stdout=PIPE, bufsize=1)` with `python -u`, avoiding `capture_output=True`) so stdout is never held until exit.
  - **Primary vs ZDR Fallback**: Default to `opencode-go/deepseek-v4.1-flash` (`#low` explore/title, `#high` coding/debug). Escalate unresolved blocks directly to Antigravity.
  - **ZDR Contract Guard**: DeepSeek ZDR on OpenCode Go is renewed monthly. Before dispatching sensitive/proprietary code to `opencode-go/deepseek-v4.1-flash`, if `https://opencode.ai/inference/go/v1/models` or `opencode.ai/docs/go` indicates `zdr: false`, `training: true`, or an expired ZDR agreement, STOP and ask the user to switch OpenCode Go to **ZDR Fallback Mode**: `opencode-go/glm-5.3-flash` (`explore`/`title`/summaries) + `opencode-go/glm-5.3` (`general`/multi-file impl). Because `glm-5.3*` are text-only, delegate any image/PDF reading to local **`basalt-2.65`** (`lk --track basalt-2.65 pdf --vision` / `lk --track basalt-2.65 ask --image`).
  - **Non-Interactive**: Pass `--auto` on CLI fallback; in `worker-bridge` V2, `permission.asked` auto-rejects out-of-policy prompts so workers never hang.
  - **Session Persistence**: Default (no flag) = fresh session per independent task. For follow-ups on the same task, pass **either** `-c` (`--continue`, single sequential flow) **or** `-s <sessionID>` (`--session`, required for parallel workers — capture `sessionID` via `--format json` piped through `jq`). Never pass `-c` and `-s` together. Reset long worker sessions (20–30+ turns) via a handoff doc + fresh session.
  - **Compact Return Boundary (Worker → Antigravity)**: Never dump raw logs, full files, or unfiltered `--format json` streams into Antigravity context. Require workers to return either:
    - Short tasks: `<=20` lines structured English summary (`changed files`, `key edits`, `test pass/fail + <=5 error lines`, `open issues`), or
    - Multi-file/complex tasks: write a concise handoff doc (e.g., `.agents/handoff.md`) and print only `doc path + 5–10 line English summary` to `stdout`.
  - **Antigravity Model-Switch Discipline**: Before switching `Neon` ↔ `Hydrogen` in a long (`80K+`) session, write/update a handoff doc and run `/compact` (or start a fresh `Neon` session with only the handoff doc + `git diff`) to prevent 0% prompt-cache misses.

## 3. Privacy & Bounded Execution Guardrails

1. **Sensitive or Suspected-Sensitive Files = Local Support First**: Never pass secrets, tokens, PII, `.env*`, `.pem`, `.key`, `.sqlite*`, private `.pdf`/`.docx`/`.hwp`/resumes, internal docs, or **any file suspected of containing sensitive data** raw to frontier or OpenCode Go models. Route through `worker_delegate(profile="local-sensitive")` (`mode="analyze"` via `lk --track basalt-2.65 sensitive`, or `mode="edit"` via isolated `pi --no-session` + `.bak` backup + redacted summary) on `127.0.0.1` first and pass only the redacted English summary/schema.
2. **Bounded `agy -p` Only (No Infinite Loops)**: Always pass `--print-timeout` (e.g. `180s`) and attach the prompt directly to `-p` (`--model ... -p "<brief>"`). Never run unattended infinite retry/polling loops on `agy` or `agy acp`.
   - Complex patch worker: `agy --model claude-sonnet-5-5-high --mode=accept-edits --print-timeout 180s -p "<concise English brief>"`
   - Fast analysis/test worker: `agy --model gemini-4-hydrogen-high --mode=plan --print-timeout 120s -p "<concise English brief>"`
3. **Anti-Hallucination & Optimal-Local Split Rule**:
   - **Never load raw large profiles/docs (~89KB) into frontier context** and **never rely on 4B alone for structured facts** (dates, grades, org names, char counts). Extract exact fields with deterministic Python / `lk rag query` (`file:Lstart-Lend`), and use `qwen4b-agent` only for unstructured triage/summarization.
   - **Avoid burning high-tier tokens on 100+ DOM steps**: Use deterministic Playwright adapters (`recruiter_v1_fill.js` over loopback CDP) first, or `browser` subagent (`Model: "flash"`) with pre-extracted compact JSON; reserve `Neon High` / `Carbon High` strictly for architecture, essays, and final verification.

## 4. `lk` Local Worker, Memory & Browser Commands

- `lk status` — Check active track (Track A `Magnitude 4B` vs Track B `Basalt-Ada Qwen4`), VRAM, CPU RAG, Memory, and CDP browser daemon.
- `lk rag index <dir-or-file>` / `lk rag query "<q>" --top-k 6 --summarize` — CPU-only BM25 + vector search (0 MB VRAM) with strict `[file:locator]` citations.
- `lk mem recall "<topic>" [--category playbook] [--domain example.com]` — Recall verified browser selectors, decisions, or cross-worker handoffs (0 MB extra VRAM).
- `lk mem save "<title>" "<concise English note>" --category playbook --domain example.com` — Persist working site selectors or handoff notes (auto-redacted).
- `lk mem export --output MEMORY.md` — Export compact workspace memory snapshot.
- `lk browse-daemon start|status|stop` — Run persistent loopback `127.0.0.1:9222` Edge CDP session so tabs & login state survive across CLI calls.
- `lk browse --url "<url>" --task "<question>" [--vision]` — Playwright ARIA diff turn (auto-attaches to live CDP daemon; single-frame <=1024px vision).
- `lk cua <action> [--hwnd <id>] [--vision-question "<q>"]` — Safety-blocked Windows UIA desktop automation.
- `lk pdf <file.pdf> "<question>" --start-page 1 --end-page 5 [--vision]` — Local PDF/DOCX/image analysis.
- `lk sensitive "<question>" --file <path>` — Fail-closed local English summary with deterministic secret/PII redaction.
- `lk sdk-extract "<prompt>" --file <path> --schema doc_summary|profile` / `lk sdk-watch <dir> [--once]` — Local `google-antigravity` SDK (`LocalOpenAIAgentConfig` → Basalt `:18080/v1`, `policy.deny("run_command")`, recursive redaction); include schema JSON in `system_instructions` and parse/validate JSON fallback because `structured_output()` returns `None` on `LocalOpenAIAgentConfig`.
- `lk web-ctx --zone cloud|local {ingest|query|checkpoint|stats|purge}` — Zone-isolated CPU-only web context store (`web_ctx_cloud.db` auto-redacted vs `web_ctx_local.db` on-device; 12-turn / 24K-tok epoch checkpoints).
- `lk trim` — Best-effort loopback Basalt working-set trim (`POST /v1/trim`, auto-triggered in `chat_local` when free physical RAM `< 3,072 MiB`).
- `lk ask "<prompt>" [--think]` — Direct local GPU task (Track A `32K` or Track B `96K`, default Non-Thinking / `reasoning_effort: "none"` English).
- `node C:\dev\local-kit\playbooks\recruiter_v1_fill.js --mode prune|fill --cdp-url http://127.0.0.1:9222 [--spec <json>] [--out <json>]` — Deterministic `recruiter.co.kr` v1 SPA adapter: `<=2KB` visible form pruner, `pressSequentially` + Playwright `.click()` autocomplete, `[role="dialog"]` address modal, hard final-submit denylist (`final_submit_clicked: false`), and JSON save verification (`put_status`, `toast_saved`, `verified_fields`). Never trust 4B prose for submission status.

## 5. Installed Local CLI Tools & Browser Priority

- **Search & Structure (0 MB idle RAM)**: `rg` (text), `fd` (files), `ast-grep` `0.51.3` (`ast-grep run` / `ast-grep outline`, keep `--custom-languages ignore`), `jq` `1.8.2` (JSON slicing; use `--arg` on PowerShell 5.1), `gh` (GitHub).
- **Output Compression**: `rtk` `1.3.0` is wired via hooks across Antigravity (`hooks.json`), `pi` (`rtk.ts`), and Claude Code (`settings.json`).
- **Browser Priority**: Use OpenCode V2 `browse` (`worker_delegate(profile="browse")` driving `aside repl` / `aside exec` via `aside-browser` skill; cross-check via single `aside repl attachBrowserTab` readback when needed) or Antigravity `browser` (`flash`) for general browsing; use deterministic Playwright (`recruiter_v1_fill.js` / `lk browse`) for scripted form fills and loopback CDP automation.
