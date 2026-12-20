"""Stage 3 (Track D): google-antigravity SDK local Basalt worker.

Optional dependency: google-antigravity + watchfiles + pydantic.  Importing
this module never fails when those packages are absent; callers can inspect
``SDK_AVAILABLE`` / ``SDK_IMPORT_ERROR``.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from local_kit.config import LocalKitConfig, redact_text, validate_loopback_url
from local_kit.cpu_rag import CpuRagStore

SDK_INSTALL_HINT = "Install with: pip install google-antigravity watchfiles"

_import_errors: List[str] = []

try:  # pragma: no cover - exercised via availability flags
    from google.antigravity import Agent, LocalOpenAIAgentConfig
    from google.antigravity.hooks import policy
    from google.antigravity.triggers import on_file_change
except Exception as exc:  # noqa: BLE001
    Agent = None  # type: ignore[assignment]
    LocalOpenAIAgentConfig = None  # type: ignore[assignment]
    policy = None  # type: ignore[assignment]
    on_file_change = None  # type: ignore[assignment]
    _import_errors.append(f"google.antigravity: {exc}")

try:  # pragma: no cover - exercised via availability flags
    import pydantic
    from pydantic import BaseModel
except Exception as exc:  # noqa: BLE001
    pydantic = None  # type: ignore[assignment]
    BaseModel = None  # type: ignore[assignment]
    _import_errors.append(f"pydantic: {exc}")

try:  # pragma: no cover - exercised via availability flags
    import watchfiles
except Exception as exc:  # noqa: BLE001
    watchfiles = None  # type: ignore[assignment]
    _import_errors.append(f"watchfiles: {exc}")

SDK_AVAILABLE: bool = all(
    obj is not None
    for obj in (Agent, LocalOpenAIAgentConfig, policy, on_file_change, BaseModel, watchfiles)
)
SDK_IMPORT_ERROR: Optional[str] = "; ".join(_import_errors) if _import_errors else None


if BaseModel is not None:

    class DocSummary(BaseModel):
        title: str
        key_points: List[str]
        action_items: List[str]
        sensitive_flags: List[str]

    class ProfileExtract(BaseModel):
        role_summary: str
        skills: List[str]
        projects: List[str]
        experiences: List[str]
        certifications: List[str]

    SCHEMA_REGISTRY: Dict[str, Any] = {
        "doc_summary": DocSummary,
        "profile": ProfileExtract,
    }
else:  # pragma: no cover - only when pydantic is not installed
    SCHEMA_REGISTRY = {}


BANNED_CHAR_RE = re.compile(r"[•·ㆍ◦▪—–]")
KOREAN_APP_MD_RE = re.compile(r"(?:지원서_|통합프로필).*\.md$", re.IGNORECASE)

_WATCH_SKIP_DIRS = {".git", ".lk_state", "node_modules", "__pycache__"}
_WATCH_EXTENSIONS = {".md", ".pdf", ".docx"}
_MAX_EXTRACT_CHARS_PER_FILE = 60000
_DEFAULT_TRACK = "basalt-2.65"


def build_local_sdk_config(
    cfg: LocalKitConfig,
    *,
    workspace: str | pathlib.Path,
    response_schema: Any = None,
    triggers: Any = None,
    track_override: Optional[str] = None,
    system_instructions: Optional[str] = None,
) -> Any:
    """Build a lightweight LocalOpenAIAgentConfig pinned to a loopback track.

    Loopback validation runs *before* checking SDK availability or touching any
    SDK type so non-loopback URLs always fail closed.
    """
    tr = cfg.current_track(track_override or _DEFAULT_TRACK)
    validate_loopback_url(tr.base_url, f"tracks.{tr.name}.base_url")
    if not SDK_AVAILABLE:
        raise RuntimeError(SDK_INSTALL_HINT)
    if LocalOpenAIAgentConfig is None or policy is None:  # pragma: no cover
        raise RuntimeError(SDK_INSTALL_HINT)
    resolved_workspace = str(pathlib.Path(workspace).resolve())
    config = LocalOpenAIAgentConfig(
        model=tr.model,
        base_url=tr.base_url,
        system_instructions=system_instructions,
        workspaces=[resolved_workspace],
        policies=[policy.deny("run_command"), policy.allow("view_file")],
        response_schema=response_schema,
        triggers=triggers or [],
    )
    return config.lightweight()


def redact_obj(value: Any) -> Tuple[Any, List[str]]:
    """Recursively redact every string in dicts/lists/tuples.

    Returns ``(safe_value, sorted_unique_redacted_types)``.
    """
    hits: set[str] = set()

    def _walk(item: Any) -> Any:
        if isinstance(item, str):
            safe, applied = redact_text(item)
            hits.update(applied)
            return safe
        if isinstance(item, dict):
            out_dict: Dict[Any, Any] = {}
            for k, v in item.items():
                safe_k = _walk(k)
                out_dict[safe_k] = _walk(v)
            return out_dict
        if isinstance(item, list):
            return [_walk(v) for v in item]
        if isinstance(item, tuple):
            return tuple(_walk(v) for v in item)
        return item

    safe_value = _walk(value)
    return safe_value, sorted(hits)


def _read_file_text(path: pathlib.Path, max_chars: Optional[int] = None) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import fitz

        doc = fitz.open(str(path))
        try:
            text = "\n".join(page.get_text("text").strip() for page in doc)
        finally:
            doc.close()
    elif suffix == ".docx":
        import docx

        document = docx.Document(str(path))
        text = "\n".join(para.text for para in document.paragraphs)
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
    if max_chars is not None:
        return text[:max_chars]
    return text


def read_local_extract_inputs(files: Sequence[str] | None) -> str:
    """Read local `.md`, `.txt`, `.pdf` (fitz), `.docx` (python-docx) files.

    Each file is capped at 60,000 characters before being included.
    """
    parts: List[str] = []
    for raw in files or []:
        p = pathlib.Path(raw).expanduser().resolve()
        if not p.exists():
            parts.append(f"--- {p.name}: [Not found] ---")
            continue
        try:
            text = _read_file_text(p, max_chars=_MAX_EXTRACT_CHARS_PER_FILE)
        except Exception as exc:  # noqa: BLE001
            parts.append(f"--- File: {p.name} ---\n[Unreadable: {type(exc).__name__}]")
            continue
        parts.append(f"--- File: {p.name} ---\n{text}")
    return "\n\n".join(parts)


def _parse_json_payload(raw: str) -> Any:
    """Parse raw model text, stripping optional ```json fences / surrounding prose."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Empty model output; expected JSON object")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            return obj
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
    raise ValueError("No valid JSON object found in model output")


def _coerce_structured(structured: Any, schema_cls: Any) -> Dict[str, Any]:
    if isinstance(structured, schema_cls):
        return structured.model_dump()
    if hasattr(structured, "model_dump"):
        structured = structured.model_dump()
    return schema_cls.model_validate(structured).model_dump()


async def run_sdk_extract_async(
    prompt: str,
    files: Sequence[str] | None = None,
    *,
    schema_name: str = "doc_summary",
    cfg: Optional[LocalKitConfig] = None,
    track_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Run a local extraction turn through the google-antigravity SDK."""
    if schema_name not in SCHEMA_REGISTRY:
        raise ValueError(
            f"Unknown schema {schema_name!r}; available: {sorted(SCHEMA_REGISTRY.keys())}"
        )
    if not SDK_AVAILABLE:
        return {"ok": False, "error": SDK_INSTALL_HINT}

    cfg = cfg or LocalKitConfig.load()
    tr = cfg.current_track(track_override or _DEFAULT_TRACK)
    # Fail closed on non-loopback track URLs before any SDK construction.
    validate_loopback_url(tr.base_url, f"tracks.{tr.name}.base_url")

    schema_cls = SCHEMA_REGISTRY[schema_name]
    schema_json = json.dumps(schema_cls.model_json_schema(), ensure_ascii=False)
    system_instructions = (
        "You are a local on-device extraction worker. "
        "Respond with ONE raw JSON object only. Do NOT use markdown code fences "
        "and do NOT add commentary before or after the JSON. "
        "The JSON object must conform to this JSON Schema exactly:\n"
        f"{schema_json}"
    )

    excerpts = read_local_extract_inputs(files)
    full_prompt = f"{prompt}\n\n{excerpts}".strip() if excerpts else prompt

    try:
        sdk_config = build_local_sdk_config(
            cfg,
            workspace=pathlib.Path.cwd(),
            response_schema=schema_cls,
            system_instructions=system_instructions,
            track_override=track_override,
        )
        agent = Agent(sdk_config)  # type: ignore[misc]
        raw_chunks: List[str] = []
        async with agent:
            response = await agent.chat(full_prompt)
            async for tok in response:
                raw_chunks.append(tok)
            raw_text = "".join(raw_chunks)
            structured = await response.structured_output()

        if structured is not None:
            data = _coerce_structured(structured, schema_cls)
        else:
            data = schema_cls.model_validate(_parse_json_payload(raw_text)).model_dump()
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "schema": schema_name,
            "track": tr.name,
        }

    safe_data, hits = redact_obj(data)
    return {
        "ok": True,
        "schema": schema_name,
        "track": tr.name,
        "data": safe_data,
        "redacted_types": hits,
    }


def run_sdk_extract(
    prompt: str,
    files: Sequence[str] | None = None,
    *,
    schema_name: str = "doc_summary",
    cfg: Optional[LocalKitConfig] = None,
    track_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Synchronous wrapper around :func:`run_sdk_extract_async`."""
    return asyncio.run(
        run_sdk_extract_async(
            prompt,
            files,
            schema_name=schema_name,
            cfg=cfg,
            track_override=track_override,
        )
    )


def _iter_watch_files(target: pathlib.Path) -> List[pathlib.Path]:
    if target.is_file():
        return [target] if target.suffix.lower() in _WATCH_EXTENSIONS else []
    found: List[pathlib.Path] = []
    for root, dirs, filenames in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in _WATCH_SKIP_DIRS)
        for name in sorted(filenames):
            p = pathlib.Path(root) / name
            if p.suffix.lower() in _WATCH_EXTENSIONS:
                found.append(p)
    return found


def scan_watch_dir(
    watch_dir: str | pathlib.Path,
    *,
    cfg: Optional[LocalKitConfig] = None,
    report_path: Optional[str | pathlib.Path] = None,
    index_rag: bool = True,
    rag_store: Any = None,
) -> Dict[str, Any]:
    """Scan a watch directory for banned characters and secret/PII patterns.

    Never writes raw secret values into the report; only redaction rule names,
    file paths, characters, and line numbers are recorded.
    """
    cfg = cfg or LocalKitConfig.load()
    target = pathlib.Path(watch_dir).expanduser().resolve()
    if not target.exists():
        return {"ok": False, "error": f"Watch path not found: {target}"}

    out_path = (
        pathlib.Path(report_path).expanduser().resolve()
        if report_path is not None
        else (cfg.config_path.parent / ".lk_state" / "watch_report.json")
    )

    files = _iter_watch_files(target)
    warnings: List[Dict[str, Any]] = []
    rag_indexed = 0
    rag_result: Optional[Dict[str, Any]] = None

    if index_rag:
        try:
            store = rag_store or CpuRagStore(cfg)
            rag_result = store.index_path(str(target))
            if isinstance(rag_result, dict):
                rag_indexed = int(rag_result.get("indexed_files", 0) or 0)
        except Exception as exc:  # noqa: BLE001
            warnings.append({"kind": "rag_index_failed", "error": f"{type(exc).__name__}: {exc}"})

    for path in files:
        try:
            rel = str(path.relative_to(target)) if target.is_dir() else path.name
        except ValueError:
            rel = path.name
        try:
            text = _read_file_text(path)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                {"kind": "read_failed", "file": rel, "error": type(exc).__name__}
            )
            continue

        if path.suffix.lower() == ".md" and KOREAN_APP_MD_RE.search(path.name):
            findings: List[Dict[str, Any]] = []
            for lineno, line in enumerate(text.splitlines(), 1):
                for match in BANNED_CHAR_RE.finditer(line):
                    ch = match.group(0)
                    findings.append({"char": ch, "line": lineno, "code": f"U+{ord(ch):04X}"})
            if findings:
                warnings.append(
                    {
                        "kind": "banned_character",
                        "file": rel,
                        "count": len(findings),
                        "characters": sorted({f["char"] for f in findings}),
                        "line_numbers": sorted({f["line"] for f in findings}),
                        "findings": findings,
                    }
                )

        if path.suffix.lower() == ".md":
            _, types = redact_text(text)
            if types:
                warnings.append(
                    {
                        "kind": "sensitive_pattern",
                        "file": rel,
                        "redacted_types": sorted(set(types)),
                    }
                )

    report: Dict[str, Any] = {
        "ok": True,
        "watch_dir": str(target),
        "files_scanned": len(files),
        "warnings": warnings,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
    }
    safe_report, report_hits = redact_obj(report)
    if report_hits:
        safe_report["redacted_types"] = report_hits
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report_text, _ = redact_text(json.dumps(safe_report, indent=2, ensure_ascii=False))
    out_path.write_text(report_text + "\n", encoding="utf-8")

    return {
        "ok": True,
        "watch_dir": str(target),
        "report_path": str(out_path),
        "files_scanned": len(files),
        "rag_indexed": rag_indexed,
        "warnings": warnings,
        "scanned_at": report["scanned_at"],
    }


def run_sdk_watch(
    watch_dir: str | pathlib.Path,
    *,
    once: bool = False,
    report_path: Optional[str | pathlib.Path] = None,
    cfg: Optional[LocalKitConfig] = None,
    track_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Run an initial scan and optionally keep watching via SDK file trigger."""
    cfg = cfg or LocalKitConfig.load()
    initial = scan_watch_dir(watch_dir, cfg=cfg, report_path=report_path)
    if once:
        return initial
    if not SDK_AVAILABLE:
        return {"ok": False, "error": SDK_INSTALL_HINT, "initial": initial}

    async def _handler(ctx: Any, changes: Any) -> None:
        scan_watch_dir(watch_dir, cfg=cfg, report_path=report_path)

    async def _watch_loop() -> Dict[str, Any]:
        trigger = on_file_change(str(watch_dir), _handler)
        system_instructions = (
            "You are a local on-device file watcher worker. Do not run commands. "
            "Report concisely in JSON when asked."
        )
        config = build_local_sdk_config(
            cfg,
            workspace=watch_dir,
            triggers=[trigger],
            system_instructions=system_instructions,
            track_override=track_override,
        )
        agent = Agent(config)  # type: ignore[misc]
        stop_event = asyncio.Event()
        try:
            async with agent:
                await stop_event.wait()
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        return {
            "ok": True,
            "watch_dir": str(pathlib.Path(watch_dir).expanduser().resolve()),
            "stopped": True,
            "initial": initial,
        }

    try:
        return asyncio.run(_watch_loop())
    except KeyboardInterrupt:
        return {
            "ok": True,
            "watch_dir": str(pathlib.Path(watch_dir).expanduser().resolve()),
            "stopped": True,
            "initial": initial,
        }
