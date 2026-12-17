# Global Local AI Setup, Skills & CLI Tooling Snapshot

Sanitized reference of the verified local setup across **Antigravity**, **`pi`**, **`Claude Code`**, and **`local-kit`** on Windows 11 (`Ryzen 7 8845HS`, `RTX 4060 Laptop 8 GB VRAM`, `32 GB RAM`, `PCIe 3.0 NVMe`).

## 1. Local Inference Daemons (Windowless, `0 MiB` VRAM Idle)

| Service | Endpoint | Model & Key Settings | Role |
| :--- | :--- | :--- | :--- |
| `LocalAI-Basalt` | `http://127.0.0.1:18080/v1` | `Qwen4-35B-A3B-EXL3-2.65.basalt`, `96K` (`98,304`), `kv: k8v4`, `ple-io: direct`, `drafter: dflash2` (`spec: 8`), `vision: dynamic`, `idle-unload: 600`, `vram-reserve-mib: 1024`, `ram-reserve-mib: 2048`, `prompt-cache: 2`, `kv-resident: 20480`, `prompt-cache-root: 1024`, `conversation-cache-mib: 1024`, `conversation-cache-disk-mib: 4096`, `expert-profile-save`, `script-filter: auto`, `reasoning-effort: none` | Primary local coding, long-context, dense PDF/vision worker |
| `LocalAI-Magnitude` | `http://127.0.0.1:10100/inference/v1` | `Qwen3.5-4B-UD-Q6_K_XL` (`DFlash`), `32K` (`32,768`), vision enabled, `reasoning: false` | Standby only (excluded from `worker-bridge` routing to preserve Basalt KV cache) |
| `Ollama` | `http://127.0.0.1:11434` | `qwen3-embedding:0.6b` (`num_gpu=0`) | CPU-only local RAG & memory embeddings (`0 MiB` VRAM) |

* Background daemons launch without visible console windows via `scripts/run_hidden_daemon.pyw` (`pythonw.exe` + `CREATE_NO_WINDOW` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`).

## 2. Verified CLI Stack (`0 MB` Idle RAM)

| Tool | Verified Version | Purpose | Safety / Windows Notes |
| :--- | :--- | :--- | :--- |
| `rg` | `16.0.0` | Fast text/code search | Respects `.gitignore`; never auto-run `--pre` in untrusted repos |
| `fd` | `10.5.0` | Fast file/folder discovery | Never auto-run `-x`/`-X` in untrusted repos |
| `ast-grep` | `0.51.3` | AST search/rewrite (`run`) & symbol summary (`outline`) | Patched (`>=0.50.0` for `GHSA-xx6h-xcfw-vf5j` / `GHSA-cmvf-x8f7-rvp6`); default `--custom-languages ignore`; prefer `ast-grep` over deprecated `sg` |
| `jq` | `1.8.2` | JSON/JSONL filtering & slicing | Patched (`1.8.2` for 2026 CVEs, SHA-256 verified); on PowerShell 5.1 prefer `--arg k val` over embedded double quotes |
| `rtk` | `1.3.0` | CLI output compression (`60–90%` savings) | SHA-256 verified, telemetry disabled; hooked into Antigravity, `pi`, and Claude Code |
| `gh` | Installed CLI | GitHub PR/Issue/API workflow | Standard authenticated GitHub CLI |
| `lk` | `local-kit` | Local GPU/CPU RAG, memory, CDP browser, CUA, PDF, sensitive triage | Loopback-only, regex redaction |

## 3. Global Configs, Hooks & Skills Across Harnesses

| Harness | Global Instruction | Hooks / Extensions | Skills | MCP |
| :--- | :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/GEMINI.md` | `~/.gemini/config/hooks.json` (`orca-status`, `rtk-rewrite` `PreToolUse`, `disabled-caps-hint` `SessionStart`) | `ponytail`, `security-audit`, `ui-ux-pro-max`, `hybrid-orchestration`, `korean-job-application`, `worker-delegation` (`egm`, `figma`, `android-cli-plugin`, `chrome-devtools-plugin`, `gemini-api` disabled) | `worker-bridge-mcp` (`worker-bridge` plugin, 5 model tools + app-only monitor/GPU tools); `lsp-mcp` (`cclsp`, disabled by default) |
| **`pi` (`1.9.0`)** | `~/.pi/agent/AGENTS.md` | `~/.pi/agent/extensions/gpu-guard.js`, `rtk.ts` | `hybrid-orchestration`, `ponytail` (Junction) | Built-in supported, none attached |
| **OpenCode** | `~/.config/opencode/AGENTS.md` (`opencode.jsonc`: `opencode-go/deepseek-v4.1-flash`, ZDR fallback `glm-5.3*`; `cli.json`: `debug.turn_tokens: true`) | — | `aside-browser` (`~/.config/opencode/skills`) | `browse` (`disabled: true`, `--tools execute` opt-in), `mcp_apps: false` |
| **Claude Code** | `~/.claude/CLAUDE.md` + `RTK.md` | `~/.claude/settings.json` (Orca hook preserved + RTK hook) | — | — |
