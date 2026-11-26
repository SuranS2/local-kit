# Security Policy

## Trust Boundaries & Controls

1. **Loopback-Only Local Endpoints (`local_kit/config.py`)**
   - `validate_loopback_url` enforces `http`/`https` schemes and hostnames strictly inside `{"127.0.0.1", "localhost", "::1"}` for Ollama, `llama-server`, CPU embeddings, and CDP browser probes.
   - `CpuRagConfig` raises `ValueError` if `num_gpu != 0`, preventing GPU VRAM exhaustion from embedding requests.

2. **Sensitive Data Isolation & Deterministic Redaction (`local_kit/config.py`, `local_kit/cpu_rag.py`, `local_kit/memory.py`)**
   - Directory indexing skips sensitive extensions (`.env*`, `.pem`, `.key`, `.sqlite*`, `.pdf`, `.docx`, `.hwp`, etc.) and protected directories (`.ssh`, `.aws`, `.codex`, `.gemini`) unless `--include-sensitive` is explicitly passed.
   - All `lk mem save` entries, sensitive RAG chunks, `chat_local` outputs/errors, and CLI JSON responses pass through `redact_text` to strip credentials and PII before persistence or display.
   - Sensitive queries fail closed (`ERR_LOCAL_PROVIDER_UNAVAILABLE`) when the local model backend is offline.

3. **Safe Subprocess & Desktop Automation Guards (`local_kit/tools.py`, `local_kit/runtime/win_cua.py`)**
   - All subprocesses execute with `shell=False` and explicit argument arrays.
   - `lk browse-daemon` binds CDP strictly to `--remote-debugging-address=127.0.0.1` using an isolated profile under `.lk_state/cdp-profile`, and `stop` terminates only its own managed PID.
   - `win_cua.py` blocks automation of terminals (`cmd.exe`, `powershell.exe`, `pwsh.exe`, `windowsterminal.exe`), UAC/security dialogs (`consent.exe`, `credentialuibroker.exe`), and password managers (`1password.exe`, `bitwarden.exe`, `keepass.exe`).

4. **Bounded Frontier Orchestration (`skills/hybrid-orchestration/SKILL.md`)**
   - Official `agy` / `agy -p` / `agy acp` invocations require explicit `--print-timeout` bounds and forbid unattended infinite retry loops or OAuth credential scraping.

## Reporting Issues

Never commit `.lk_state/`, `.env*`, browser profiles, or personal screenshots. All runtime state directories are excluded via `.gitignore`.
