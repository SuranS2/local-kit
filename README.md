# local-kit

Lightweight **CLI + Skill** local AI worker toolkit optimized for an **8 GB VRAM laptop GPU (e.g., RTX 4060 Laptop)** + **multi-core CPU (e.g., Ryzen 7 8845HS)** alongside frontier orchestrators (**Orca**, **Herdr**, **T3 Code**, **`agy` / `agy -p` / `agy acp`**, **`pi`**, **`opencode`**, **`claude`**, **`codex`**).

Zero MCP schema bloat. Zero OAuth scraping. **100% GPU single-model stability + 0 MiB VRAM CPU-only Hybrid RAG & Shared Agent Memory.**

## Why `local-kit`?

- **Fixes 8 GB VRAM CPU Spill**: Tunes `Qwen 3.5 4B` (`num_ctx 32768`, Flash Attention, `q8_0` KV) to stay **100% on GPU (`~3.8 GB` VRAM, leaving `~2.4 GiB` free)** for live browser tabs and UI vision.
- **Puts Idle CPU + Free RAM to Work (`0 MiB VRAM`)**: Runs `SQLite FTS5 BM25 + qwen3-embedding:0.6b (num_gpu=0)` strictly on CPU for both codebase/PDF RAG (`lk rag`) and cross-agent working memory (`lk mem`).
- **Built for Heavy Browser Automation**: Combines Playwright ARIA diffs (`pw_runner.js`), a loopback persistent CDP daemon (`lk browse-daemon`), single-frame resized vision (`<=1024px`), and domain playbook memory (`lk mem save --category playbook --domain ...`).
- **Track B Ready**: Includes an optional adapter & launcher (`scripts/start_bonsai.ps1`) for **PrismML Ternary Bonsai 2.5 27B (`PTQ1_0-mtp` + `--no-mmproj-offload`)**.
- **Privacy & Token Economy**: Sensitive files/text stay strictly on-device (fail-closed + regex redaction); inter-agent handoffs default to concise English.

## Architecture Documentation (Design Evolution)

1. [01. Initial Draft & 8GB Hardware Evaluation](docs/01-draft-plan.md)
2. [02. Architecture Evolution & Decision Log](docs/02-architecture-evolution.md)
3. [03. Final Architecture & Security Blueprint](docs/03-final-architecture.md)
4. [Orca & Herdr Operational Guide](ORCA_HERDR_GUIDE.md)
5. [Security Policy](SECURITY.md)
6. [Portable Agent Skill (`SKILL.md`)](skills/hybrid-orchestration/SKILL.md)

## Quick Setup (Windows PowerShell)

**Prerequisites**: Python 3.10+, Node.js (for Playwright `lk browse`), [Ollama](https://ollama.com/), optional `pip install pymupdf python-docx pillow pywin32` (for PDF/vision/Windows CUA).

```powershell
git clone <your-repo-url> local-kit
cd local-kit
.\scripts\setup.ps1
```

Open a new terminal and verify:

```powershell
lk status
lk rag index .
lk rag query "How does CPU RAG avoid using VRAM?" --top-k 4 --summarize
lk mem save "demo-playbook" "Use ARIA role selectors before screenshots" --category playbook --domain example.com
lk mem recall "ARIA selectors" --category playbook
```

## Running Tests

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
