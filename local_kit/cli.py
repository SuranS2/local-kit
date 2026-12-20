"""CLI entrypoint (`lk` / `python -m local_kit`) for Orca, Herdr, T3, agy, pi, opencode, claude, codex."""

from __future__ import annotations

import argparse
import getpass
import json
import pathlib
import subprocess
import sys
from typing import Any, Dict, List, Optional

from local_kit.config import LocalKitConfig, redact_text, validate_loopback_url
from local_kit.cpu_rag import CpuRagStore
from local_kit.decision import DECISION_PRESETS, VALID_DECISION_ZONES, VALID_RESOLUTIONS, run_decision
from local_kit.llm import (
    ENGLISH_AGENT_SYSTEM_PROMPT,
    chat_local,
    check_track_health,
    trim_basalt_working_set,
)
from local_kit.memory import VALID_CATEGORIES, AgentMemoryStore
from local_kit.sdk_worker import run_sdk_extract, run_sdk_watch
from local_kit.secrets import delete_gemini_key, get_gemini_key_status, store_gemini_key
from local_kit.tools import analyze_pdf_or_doc, manage_browser_daemon, run_browser_cli, run_cua_cli
from local_kit.web_context import VALID_ZONES, WebContextStore


def _query_gpu_vram() -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.free,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return {"ok": True, "gpu": proc.stdout.strip()}
    except Exception:
        pass
    return {"ok": False, "gpu": "nvidia-smi unavailable"}


def _query_basalt_cache_stats(cfg: LocalKitConfig) -> Optional[Dict[str, Any]]:
    import urllib.request

    for name, tr in cfg.tracks.items():
        if ":18080" in tr.base_url or "basalt" in name.lower():
            root = tr.base_url.rstrip("/")
            if root.endswith("/v1"):
                root = root[:-3]
            url = validate_loopback_url(root + "/metrics", f"tracks.{name}.metrics")
            try:
                with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=2) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))
                conv = data.get("conversation")
                return conv if isinstance(conv, dict) else None
            except Exception:
                return None
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lk",
        description="Lightweight local-kit CLI: 4060 8GB Track A/B worker + 8845HS CPU-only RAG + PDF/Browser/CUA.",
    )
    parser.add_argument("--track", default=None, help="Override track: a (4B Ollama) or b (Bonsai 27B llama-server).")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show active track health, GPU VRAM, and CPU RAG stats.")

    p_tr = sub.add_parser("track", help="Show or switch default active GPU track (e.g. 2.65 | 3.17 | 4b).")
    p_tr.add_argument("target", nargs="?", help="Track name or alias (basalt-2.65, basalt-3.17, magnitude-4b, 2.65, 3.17, 4b).")

    p_ask = sub.add_parser("ask", help="Run a local GPU task (default: concise English agent handoff, Non-Thinking).")
    p_ask.add_argument("prompt", help="Task prompt.")
    p_ask.add_argument("--think", action="store_true", help="Enable thinking mode for deeper local reasoning.")
    p_ask.add_argument("--korean", action="store_true", help="Request Korean output (e.g. final user display).")
    p_ask.add_argument("--json", dest="json_mode", action="store_true", help="Enforce strict JSON object output via engine grammar.")
    p_ask.add_argument("--json-schema", default=None, help="JSON schema string or file path for strict structured output.")
    p_ask.add_argument("--image", dest="images", action="append", default=[], help="Optional image path (resized <=1024px).")

    p_sens = sub.add_parser("sensitive", help="Process sensitive text/files strictly on-device in English with redaction.")
    p_sens.add_argument("prompt", help="Prompt or sensitive text.")
    p_sens.add_argument("--file", dest="files", action="append", default=[], help="Sensitive local file path (repeatable).")
    p_sens.add_argument("--max-chars", type=int, default=60000, help="Maximum extracted characters per file (default: 60000).")
    p_sens.add_argument("--think", action="store_true")

    p_rag = sub.add_parser("rag", help="8845HS CPU-only Hybrid RAG (BM25 + num_gpu=0 embeddings -> 0 MB VRAM).")
    rag_sub = p_rag.add_subparsers(dest="rag_cmd", required=True)
    p_ridx = rag_sub.add_parser("index", help="Index a file or directory on CPU.")
    p_ridx.add_argument("path", help="File or workspace directory path.")
    p_ridx.add_argument("--include-sensitive", action="store_true", help="Also index sensitive extensions into redacted local partition.")
    p_rq = rag_sub.add_parser("query", help="Retrieve Top-K cited chunks on CPU (optionally summarize on local GPU).")
    p_rq.add_argument("question", help="Search query.")
    p_rq.add_argument("--top-k", type=int, default=6)
    p_rq.add_argument("--summarize", action="store_true", help="Synthesize Top-K hits on local GPU with anti-hallucination guard.")
    p_rq.add_argument("--think", action="store_true")
    rag_sub.add_parser("stats", help="Show SQLite CPU RAG index counts.")

    p_mem = sub.add_parser("mem", help="Zero-extra-VRAM persistent agent memory & browser site playbooks.")
    mem_sub = p_mem.add_subparsers(dest="mem_cmd", required=True)
    p_msave = mem_sub.add_parser("save", help="Save or update a redacted memory entry / site playbook.")
    p_msave.add_argument("title", help="Short entry title (e.g. 'login-selector-flow').")
    p_msave.add_argument("content", help="Concise English playbook, decision, or handoff summary.")
    p_msave.add_argument("--category", default="note", choices=list(VALID_CATEGORIES))
    p_msave.add_argument("--domain", default="", help="Optional site domain (e.g. 'github.com') for browser playbooks.")
    p_msave.add_argument("--tag", dest="tags", action="append", default=[], help="Optional tag (repeatable).")
    p_msave.add_argument("--agent", default="local", help="Source agent name (e.g. carbon, sonnet, lk).")
    p_mrec = mem_sub.add_parser("recall", help="Hybrid BM25 + CPU vector recall over saved memories.")
    p_mrec.add_argument("query", help="Search query.")
    p_mrec.add_argument("--top-k", type=int, default=5)
    p_mrec.add_argument("--category", default=None, choices=list(VALID_CATEGORIES))
    p_mrec.add_argument("--domain", default=None)
    p_mlist = mem_sub.add_parser("list", help="List recent memories.")
    p_mlist.add_argument("--limit", type=int, default=20)
    p_mlist.add_argument("--category", default=None, choices=list(VALID_CATEGORIES))
    p_mlist.add_argument("--domain", default=None)
    p_mdel = mem_sub.add_parser("delete", help="Delete a memory entry by ID.")
    p_mdel.add_argument("id", type=int)
    p_mexp = mem_sub.add_parser("export", help="Export compact MEMORY.md snapshot for Orca/Herdr/T3/agy.")
    p_mexp.add_argument("--output", default="MEMORY.md")
    p_mexp.add_argument("--limit", type=int, default=40)
    mem_sub.add_parser("stats", help="Show agent memory store counts.")

    p_pdf = sub.add_parser("pdf", help="Read/summarize PDF, DOCX, or image locally.")
    p_pdf.add_argument("file_path", help="Path to PDF/DOCX/image.")
    p_pdf.add_argument("question", help="Extraction or summary question.")
    p_pdf.add_argument("--start-page", type=int, default=1)
    p_pdf.add_argument("--end-page", type=int, default=15)
    p_pdf.add_argument("--max-chars", type=int, default=60000, help="Maximum extracted characters (default: 60000).")
    p_pdf.add_argument("--vision", action="store_true", help="Render PDF pages as images for local vision.")
    p_pdf.add_argument("--think", action="store_true")

    p_br = sub.add_parser("browse", help="Run Playwright ARIA browser turn (auto-reuses CDP daemon if running).")
    p_br.add_argument("--url", default=None)
    p_br.add_argument("--actions-json", default=None, help="JSON array of batch browser actions.")
    p_br.add_argument("--browser", default="auto", choices=["auto", "msedge", "chromium", "edge_cdp"])
    p_br.add_argument("--visible", action="store_true", help="Show browser window instead of headless.")
    p_br.add_argument("--cdp-url", default=None)
    p_br.add_argument("--vision", action="store_true", help="Capture downscaled viewport screenshot.")
    p_br.add_argument("--task", default=None, help="Optional local LLM summary question over ARIA/screenshot.")

    p_bd = sub.add_parser("browse-daemon", help="Start/check/stop persistent loopback CDP browser (127.0.0.1:9222).")
    p_bd.add_argument("action", choices=["start", "status", "stop"])
    p_bd.add_argument("--port", type=int, default=9222)
    p_bd.add_argument("--browser", default="msedge", choices=["msedge", "chrome"])
    p_bd.add_argument("--headless", action="store_true")

    p_cua = sub.add_parser("cua", help="Windows UI Automation desktop control (safety-blocked).")
    p_cua.add_argument("action", choices=["list_windows", "launch_app", "activate", "get_window_state", "click", "type_text", "press_key", "scroll"])
    p_cua.add_argument("--hwnd", type=int, default=None)
    p_cua.add_argument("--filter", dest="filter_query", default=None)
    p_cua.add_argument("--target", default=None)
    p_cua.add_argument("--element-index", type=int, default=None)
    p_cua.add_argument("--x", type=int, default=None)
    p_cua.add_argument("--y", type=int, default=None)
    p_cua.add_argument("--text", default=None)
    p_cua.add_argument("--key", default=None)
    p_cua.add_argument("--delta-y", type=int, default=None)
    p_cua.add_argument("--vision-question", default=None)

    p_sx = sub.add_parser("sdk-extract", help="Run google-antigravity SDK local Basalt structured extraction.")
    p_sx.add_argument("prompt", help="Extraction prompt.")
    p_sx.add_argument("--file", dest="files", action="append", default=[], help="Local input file path (repeatable).")
    p_sx.add_argument("--schema", default="doc_summary", choices=["doc_summary", "profile"], help="Structured output schema.")

    p_sw = sub.add_parser("sdk-watch", help="Watch a local directory via google-antigravity SDK file trigger.")
    p_sw.add_argument("dir", help="Directory to watch/scan.")
    p_sw.add_argument("--once", action="store_true", help="Run a single scan and exit.")
    p_sw.add_argument("--report", default=None, help="Optional report JSON path.")

    p_wc = sub.add_parser("web-ctx", help="CPU-only web context store (zone-isolated ARIA snapshots, epochs, checkpoints).")
    p_wc.add_argument("--zone", choices=list(VALID_ZONES), default="cloud")
    p_wc.add_argument("--db-dir", default=None)
    wc_sub = p_wc.add_subparsers(dest="web_ctx_cmd", required=True)

    def _wc_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--zone", choices=list(VALID_ZONES), default=argparse.SUPPRESS)
        p.add_argument("--db-dir", default=argparse.SUPPRESS)

    p_wci = wc_sub.add_parser("ingest", help="Ingest one ARIA snapshot into an epoch.")
    _wc_common(p_wci)
    p_wci.add_argument("session_id")
    p_wci.add_argument("--url", required=True)
    p_wci.add_argument("--aria", default=None)
    p_wci.add_argument("--aria-file", default=None)
    p_wci.add_argument("--receipt-json", default=None)
    p_wci.add_argument("--max-epoch-turns", type=int, default=12)
    p_wci.add_argument("--max-epoch-tokens", type=int, default=24000)

    p_wcq = wc_sub.add_parser("query", help="FTS5 BM25 / LIKE query over stored snapshots.")
    _wc_common(p_wcq)
    p_wcq.add_argument("session_id")
    p_wcq.add_argument("query")
    p_wcq.add_argument("--limit", type=int, default=5)

    p_wcc = wc_sub.add_parser("checkpoint", help="Generate deterministic CPU checkpoint without epoch reset.")
    _wc_common(p_wcc)
    p_wcc.add_argument("session_id")

    p_wcs = wc_sub.add_parser("stats", help="Show non-sensitive store counts.")
    _wc_common(p_wcs)

    p_wcp = wc_sub.add_parser("purge", help="Delete all rows for a session.")
    _wc_common(p_wcp)
    p_wcp.add_argument("session_id")

    p_trim = sub.add_parser("trim", help="Best-effort trim of local Basalt working set.")
    p_trim.add_argument("--reason", default="manual")

    p_key = sub.add_parser("key", help="Manage Windows DPAPI-encrypted external API keys (no plaintext env fallback).")
    key_sub = p_key.add_subparsers(dest="key_cmd", required=True)
    p_kset = key_sub.add_parser("set", help="Store API key via interactive masked prompt (getpass).")
    p_kset.add_argument("provider", choices=["gemini"])
    p_kset.add_argument("--tier", required=True, choices=["paid", "free"], help="API billing tier guardrail.")
    p_kstat = key_sub.add_parser("status", help="Show non-secret key configuration status.")
    p_kstat.add_argument("provider", nargs="?", default="gemini", choices=["gemini"])
    p_kdel = key_sub.add_parser("delete", help="Wipe and delete stored DPAPI key.")
    p_kdel.add_argument("provider", choices=["gemini"])

    p_dec = sub.add_parser("decide", help="2-zone privacy-routed Decision Engine (local Basalt vs Google Decision 2).")
    p_dec.add_argument("--zone", choices=list(VALID_DECISION_ZONES), default="local")
    p_dec.add_argument("--preset", choices=sorted(DECISION_PRESETS.keys()), default=None)
    p_dec.add_argument("--questions", default=None, help="JSON string or file path defining noul/choice/score questions.")
    p_dec.add_argument("--text", default=None, help="Input text to evaluate.")
    p_dec.add_argument("--file", dest="file_path", default=None, help="Optional input text/PDF/DOCX file path.")
    p_dec.add_argument("--image", dest="images", action="append", default=[], help="Optional image/screenshot path.")
    p_dec.add_argument("--context", default=None, help="Optional rubric/requirements context.")
    p_dec.add_argument("--redact-for-public", action="store_true", help="Auto-mask PII/secrets before public call (requires paid key).")
    p_dec.add_argument("--redact-term", dest="redact_terms", action="append", default=[], help="Extra literal term to redact when --redact-for-public is used.")
    p_dec.add_argument("--resolution", choices=list(VALID_RESOLUTIONS), default="medium")
    return parser


def _read_local_files_for_sensitive(
    files: List[str],
    max_chars: int = 60000,
    max_pdf_pages: int = 20,
) -> tuple[str, List[Dict[str, Any]]]:
    parts: List[str] = []
    truncated_files: List[Dict[str, Any]] = []
    for f in files:
        p = pathlib.Path(f).expanduser().resolve()
        if not p.exists():
            parts.append(f"--- {p.name}: [Not found] ---")
            continue
        pdf_page_capped = False
        if p.suffix.lower() == ".pdf":
            import fitz

            doc = fitz.open(str(p))
            total_pages = len(doc)
            selected_txt = "\n".join(
                page.get_text("text").strip() for page in doc[: max(1, max_pdf_pages)]
            )
            if total_pages > max_pdf_pages:
                pdf_page_capped = True
                original_chars = len(
                    "\n".join(page.get_text("text").strip() for page in doc)
                )
            else:
                original_chars = len(selected_txt)
            txt = selected_txt
            doc.close()
        elif p.suffix.lower() == ".docx":
            import docx

            doc = docx.Document(str(p))
            txt = "\n".join(para.text for para in doc.paragraphs)
            original_chars = len(txt)
        else:
            txt = p.read_text(encoding="utf-8", errors="replace")
            original_chars = len(txt)
        kept = txt[:max_chars]
        if original_chars > max_chars or pdf_page_capped:
            truncated_files.append(
                {
                    "file": p.name,
                    "original_chars": original_chars,
                    "kept_chars": len(kept),
                }
            )
        parts.append(f"--- File: {p.name} ---\n{kept}")
    return "\n\n".join(parts), truncated_files


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = LocalKitConfig.load()

    if args.command == "status":
        out: Dict[str, Any] = {
            "ok": True,
            "active_track": cfg.active_track,
            "tracks": {name: check_track_health(tr) for name, tr in cfg.tracks.items()},
            "gpu_vram": _query_gpu_vram(),
            "cpu_rag": CpuRagStore(cfg).stats(),
            "agent_memory": AgentMemoryStore(cfg).stats(),
            "browser_daemon": manage_browser_daemon("status", config=cfg),
        }
        basalt_cache = _query_basalt_cache_stats(cfg)
        if basalt_cache is not None:
            out["basalt_conversation_cache"] = basalt_cache
    elif args.command == "track":
        if args.target:
            tr = cfg.set_active_track(args.target)
            out = {"ok": True, "active_track": tr.name, "backend": tr.backend, "model": tr.model, "base_url": tr.base_url}
        else:
            tr = cfg.current_track(args.track)
            out = {"ok": True, "active_track": tr.name, "backend": tr.backend, "model": tr.model, "base_url": tr.base_url}
    elif args.command == "ask":
        sys_p = (
            "Respond concisely in Korean. Never invent facts outside provided context. Redact any secret as [REDACTED]."
            if args.korean
            else ENGLISH_AGENT_SYSTEM_PROMPT
        )
        resp_fmt: Optional[Dict[str, Any]] = None
        if args.json_schema:
            schema_arg = args.json_schema.strip()
            schema_path = pathlib.Path(schema_arg)
            schema_obj = (
                json.loads(schema_path.read_text(encoding="utf-8"))
                if schema_path.is_file()
                else json.loads(schema_arg)
            )
            resp_fmt = {
                "type": "json_schema",
                "json_schema": {"name": "structured_output", "strict": True, "schema": schema_obj},
            }
        out = chat_local(
            args.prompt,
            config=cfg,
            track_override=args.track,
            system_prompt=sys_p,
            image_paths=args.images or None,
            think=True if args.think else None,
            json_mode=bool(args.json_mode),
            response_format=resp_fmt,
        )
    elif args.command == "sensitive":
        excerpts, truncated_files = (
            _read_local_files_for_sensitive(args.files, max_chars=args.max_chars)
            if args.files
            else ("", [])
        )
        full_prompt = f"{args.prompt}\n\n{excerpts}".strip()
        out = chat_local(
            full_prompt,
            config=cfg,
            track_override=args.track,
            system_prompt=ENGLISH_AGENT_SYSTEM_PROMPT,
            think=True if args.think else False,
            temperature=0.2,
        )
        out["sensitive_isolated"] = True
        out["truncated_files"] = truncated_files
    elif args.command == "rag":
        store = CpuRagStore(cfg)
        if args.rag_cmd == "index":
            out = store.index_path(args.path, include_sensitive=args.include_sensitive)
        elif args.rag_cmd == "stats":
            out = store.stats()
        else:
            out = store.query(args.question, top_k=args.top_k)
            if args.summarize and out.get("hits"):
                ctx = "\n\n".join(f"[{h['citation']}]\n{h['excerpt']}" for h in out["hits"])
                synth_prompt = (
                    f"Query: {args.question}\n"
                    "Summarize or answer strictly from the cited excerpts below in concise English. "
                    "Cite [file:locator] for every claim. Output NOT_FOUND_IN_CONTEXT only if the excerpts do not mention the topic at all.\n\n"
                    f"{ctx}"
                )
                out["local_summary"] = chat_local(
                    synth_prompt,
                    config=cfg,
                    track_override=args.track,
                    think=True if args.think else False,
                    temperature=0.2,
                )
    elif args.command == "mem":
        mstore = AgentMemoryStore(cfg)
        if args.mem_cmd == "save":
            out = mstore.save(
                args.title,
                args.content,
                category=args.category,
                domain=args.domain,
                tags=args.tags,
                source_agent=args.agent,
            )
        elif args.mem_cmd == "recall":
            out = mstore.recall(
                args.query,
                top_k=args.top_k,
                category=args.category,
                domain=args.domain,
            )
        elif args.mem_cmd == "list":
            out = mstore.list_recent(limit=args.limit, category=args.category, domain=args.domain)
        elif args.mem_cmd == "delete":
            out = mstore.delete(args.id)
        elif args.mem_cmd == "export":
            out = mstore.export_markdown(args.output, limit=args.limit)
        else:
            out = mstore.stats()
    elif args.command == "browse-daemon":
        out = manage_browser_daemon(
            args.action,
            port=args.port,
            browser=args.browser,
            headless=args.headless,
            config=cfg,
        )
    elif args.command == "pdf":
        out = analyze_pdf_or_doc(
            args.file_path,
            args.question,
            start_page=args.start_page,
            end_page=args.end_page,
            max_chars=args.max_chars,
            use_vision=args.vision,
            track_override=args.track,
            think=True if args.think else None,
            config=cfg,
        )
    elif args.command == "browse":
        actions = json.loads(args.actions_json) if args.actions_json else None
        out = run_browser_cli(
            url=args.url,
            actions=actions,
            browser=args.browser,
            headless=not args.visible,
            cdp_url=args.cdp_url,
            use_vision=args.vision,
            task=args.task,
            track_override=args.track,
            config=cfg,
        )
    elif args.command == "cua":
        out = run_cua_cli(
            args.action,
            hwnd=args.hwnd,
            filter_query=args.filter_query,
            target=args.target,
            element_index=args.element_index,
            x=args.x,
            y=args.y,
            text=args.text,
            key=args.key,
            delta_y=args.delta_y,
            vision_question=args.vision_question,
            track_override=args.track,
            config=cfg,
        )
    elif args.command == "sdk-extract":
        out = run_sdk_extract(
            args.prompt,
            args.files,
            schema_name=args.schema,
            cfg=cfg,
            track_override=args.track,
        )
    elif args.command == "sdk-watch":
        out = run_sdk_watch(
            args.dir,
            once=args.once,
            report_path=args.report,
            cfg=cfg,
            track_override=args.track,
        )
    elif args.command == "web-ctx":
        zone = getattr(args, "zone", None) or "cloud"
        db_dir = getattr(args, "db_dir", None)
        store = WebContextStore(zone=zone, config=cfg, db_dir=db_dir)
        if args.web_ctx_cmd == "ingest":
            if args.aria_file:
                raw_aria = pathlib.Path(args.aria_file).read_text(encoding="utf-8", errors="replace")
            else:
                raw_aria = args.aria or ""
            receipt = json.loads(args.receipt_json) if args.receipt_json else None
            out = store.ingest(
                args.session_id,
                args.url,
                raw_aria,
                action_receipt=receipt,
                max_epoch_turns=args.max_epoch_turns,
                max_epoch_tokens=args.max_epoch_tokens,
            )
        elif args.web_ctx_cmd == "query":
            out = store.query(args.session_id, args.query, limit=args.limit)
        elif args.web_ctx_cmd == "checkpoint":
            out = store.checkpoint(args.session_id)
        elif args.web_ctx_cmd == "purge":
            out = store.purge(args.session_id)
        else:
            out = store.stats()
    elif args.command == "trim":
        out = trim_basalt_working_set(cfg, reason=args.reason)
    elif args.command == "key":
        if args.key_cmd == "set":
            if not sys.stdin.isatty():
                out = {
                    "ok": False,
                    "error_code": "ERR_TTY_REQUIRED",
                    "error": "lk key set requires an interactive terminal (getpass) to avoid history/log exposure.",
                }
            else:
                entered = getpass.getpass("Enter Gemini API key (input hidden): ")
                try:
                    out = store_gemini_key(entered, tier=args.tier)
                except Exception as exc:
                    out = {"ok": False, "error_code": "ERR_KEY_STORE_FAILED", "error": str(exc)}
        elif args.key_cmd == "delete":
            out = delete_gemini_key()
        else:
            out = get_gemini_key_status()
    elif args.command == "decide":
        stdin_text = None
        if args.text is None and args.file_path is None and not sys.stdin.isatty():
            stdin_text = sys.stdin.read()
        out = run_decision(
            zone=args.zone,
            preset=args.preset,
            questions=args.questions,
            text=args.text if args.text is not None else stdin_text,
            file_path=args.file_path,
            image_paths=args.images,
            context=args.context,
            redact_for_public=bool(args.redact_for_public),
            redact_terms=args.redact_terms,
            resolution=args.resolution,
            config=cfg,
            track_override=args.track,
        )
    else:
        parser.print_help()
        return 1

    text = json.dumps(out, indent=2, ensure_ascii=False)
    safe_out, _ = redact_text(text)
    print(safe_out)
    return 0 if out.get("ok", True) else 1
