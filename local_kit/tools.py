"""Thin local tool wrappers for PDF/doc extraction, Playwright ARIA browser, and Windows CUA."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Any, Dict, List, Optional

from local_kit.config import LocalKitConfig, redact_text, validate_loopback_url
from local_kit.llm import ENGLISH_AGENT_SYSTEM_PROMPT, chat_local

RUNTIME_DIR = pathlib.Path(__file__).resolve().parent / "runtime"
PW_RUNNER_JS = RUNTIME_DIR / "pw_runner.js"


def _find_edge_or_chrome_binary(browser: str = "msedge") -> Optional[str]:
    if browser == "msedge":
        candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    else:
        candidates = [
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    for c in candidates:
        if c and pathlib.Path(c).exists():
            return str(c)
    return None


def _cdp_probe(port: int = 9222) -> Dict[str, Any]:
    url = validate_loopback_url(f"http://127.0.0.1:{port}/json/version", "cdp_url")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=1.5) as resp:
            version_info = json.loads(resp.read().decode("utf-8", errors="replace"))
        tabs_url = f"http://127.0.0.1:{port}/json/list"
        with urllib.request.urlopen(urllib.request.Request(tabs_url, method="GET"), timeout=1.5) as resp:
            tabs_raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        pages = [
            {"title": t.get("title", ""), "url": t.get("url", "")}
            for t in tabs_raw
            if isinstance(t, dict) and t.get("type") == "page"
        ]
        return {
            "ok": True,
            "running": True,
            "cdp_url": f"http://127.0.0.1:{port}",
            "browser": version_info.get("Browser", ""),
            "tab_count": len(pages),
            "tabs": pages[:10],
        }
    except Exception:
        return {"ok": True, "running": False, "cdp_url": f"http://127.0.0.1:{port}", "tab_count": 0, "tabs": []}


def manage_browser_daemon(
    action: str,
    *,
    port: int = 9222,
    browser: str = "msedge",
    headless: bool = False,
    config: Optional[LocalKitConfig] = None,
) -> Dict[str, Any]:
    """Manage a loopback-only persistent CDP browser daemon so tabs & login state survive CLI calls."""
    if not (1024 <= int(port) <= 65535):
        raise ValueError(f"CDP port must be between 1024 and 65535, got {port}")
    cfg = config or LocalKitConfig.load()
    state_dir = cfg.cpu_rag.db_path.parent
    state_dir.mkdir(parents=True, exist_ok=True)
    pid_file = state_dir / "cdp_daemon.json"

    if action == "status":
        probe = _cdp_probe(port)
        if pid_file.exists():
            try:
                probe["managed_pid"] = json.loads(pid_file.read_text(encoding="utf-8")).get("pid")
            except Exception:
                pass
        return probe

    if action == "stop":
        if not pid_file.exists():
            return {"ok": True, "stopped": False, "note": "No managed browser daemon PID file found."}
        try:
            meta = json.loads(pid_file.read_text(encoding="utf-8"))
            pid = int(meta.get("pid", 0))
        except Exception:
            pid = 0
        if pid > 0:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=5, shell=False)
        pid_file.unlink(missing_ok=True)
        return {"ok": True, "stopped": True, "pid": pid}

    if action == "start":
        existing = _cdp_probe(port)
        if existing.get("running"):
            existing["already_running"] = True
            return existing
        exe = _find_edge_or_chrome_binary(browser)
        if not exe:
            return {"ok": False, "error": f"Browser executable not found for {browser!r}."}
        profile_dir = state_dir / "cdp-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            exe,
            f"--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank",
        ]
        if headless:
            cmd.insert(-1, "--headless=new")
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            shell=False,
        )
        pid_file.write_text(json.dumps({"pid": proc.pid, "port": port, "browser": browser}, indent=2), encoding="utf-8")
        for _ in range(20):
            time.sleep(0.25)
            probe = _cdp_probe(port)
            if probe.get("running"):
                probe["managed_pid"] = proc.pid
                return probe
        return {"ok": False, "error": f"Launched {browser} (pid={proc.pid}) but CDP did not respond on 127.0.0.1:{port}."}

    return {"ok": False, "error": f"Unsupported browse-daemon action: {action}"}


def analyze_pdf_or_doc(
    file_path: str,
    question: str,
    *,
    start_page: int = 1,
    end_page: int = 15,
    max_chars: int = 60000,
    use_vision: bool = False,
    track_override: Optional[str] = None,
    think: Optional[bool] = None,
    config: Optional[LocalKitConfig] = None,
) -> Dict[str, Any]:
    """Extract PDF/DOCX/image locally on CPU and summarize via local GPU model (English handoff)."""
    cfg = config or LocalKitConfig.load()
    p = pathlib.Path(file_path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"File not found: {p}"}

    suf = p.suffix.lower()
    image_paths: List[str] = []
    extracted_parts: List[str] = []

    if suf in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        image_paths.append(str(p))
    elif suf == ".pdf":
        import fitz  # PyMuPDF

        doc = fitz.open(str(p))
        total_pages = len(doc)
        sp = max(1, start_page)
        ep = min(total_pages, max(sp, end_page))
        cfg.vision.screenshot_dir.mkdir(parents=True, exist_ok=True)
        for pno in range(sp, ep + 1):
            page = doc[pno - 1]
            txt = (page.get_text("text") or "").strip()
            extracted_parts.append(f"--- {p.name} p.{pno}/{total_pages} ---\n{txt or '[No extractable text]'}")
            if use_vision:
                pix = page.get_pixmap(dpi=130)
                img_out = cfg.vision.screenshot_dir / f"pdf_{p.stem}_p{pno}.jpg"
                pix.save(str(img_out))
                image_paths.append(str(img_out))
        doc.close()
    elif suf == ".docx":
        import docx

        document = docx.Document(str(p))
        extracted_parts.append("\n".join(para.text for para in document.paragraphs if para.text.strip()))
    else:
        extracted_parts.append(p.read_text(encoding="utf-8", errors="replace"))

    full_body = "\n\n".join(extracted_parts)
    raw_chars = len(full_body)
    body = full_body[:max_chars]
    truncated = raw_chars > max_chars
    prompt = (
        f"Task: {question}\n"
        f"Source file: {p.name}\n"
        f"Respond in concise English with page/line citations. If missing, say NOT_FOUND_IN_CONTEXT.\n\n"
        f"{body}"
    )
    res = chat_local(
        prompt,
        config=cfg,
        track_override=track_override,
        image_paths=image_paths if image_paths else None,
        think=think,
    )
    res["source_file"] = str(p)
    res["saved_images"] = image_paths
    res["truncated"] = truncated
    res["raw_chars"] = raw_chars
    return res


def run_browser_cli(
    *,
    url: Optional[str] = None,
    actions: Optional[List[Dict[str, Any]]] = None,
    browser: str = "auto",
    headless: bool = True,
    cdp_url: Optional[str] = None,
    use_vision: bool = False,
    task: Optional[str] = None,
    track_override: Optional[str] = None,
    config: Optional[LocalKitConfig] = None,
) -> Dict[str, Any]:
    """Run a bounded Playwright ARIA browser turn via pw_runner.js (auto-reuses loopback CDP daemon if active)."""
    cfg = config or LocalKitConfig.load()
    if not PW_RUNNER_JS.exists():
        return {"ok": False, "error": f"pw_runner.js not found at {PW_RUNNER_JS}"}

    resolved_browser = browser
    resolved_cdp = cdp_url
    if browser == "auto":
        probe = _cdp_probe(9222)
        if probe.get("running"):
            resolved_browser = "edge_cdp"
            resolved_cdp = probe["cdp_url"]
        else:
            resolved_browser = "msedge"
    if resolved_cdp:
        validate_loopback_url(resolved_cdp, "cdp_url")

    cfg.vision.screenshot_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = str(cfg.vision.screenshot_dir / f"browser_{int(time.time())}.png") if use_vision else None
    payload: Dict[str, Any] = {
        "op": "run",
        "browser": resolved_browser,
        "headless": headless,
        "url": url,
        "actions": actions or [],
        "screenshot_path": screenshot_path,
    }
    if resolved_cdp:
        payload["cdp_url"] = resolved_cdp

    proc = subprocess.run(
        ["node", str(PW_RUNNER_JS)],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        shell=False,
    )
    if proc.returncode != 0:
        safe_err, _ = redact_text((proc.stderr or proc.stdout)[-1500:])
        return {"ok": False, "error": f"pw_runner failed ({proc.returncode}): {safe_err}"}

    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        return {"ok": False, "error": f"Invalid pw_runner JSON: {exc}"}

    if task and out.get("ok", True):
        aria_text = str(out.get("aria") or out.get("snapshot") or "")[:12000]
        imgs = [screenshot_path] if (screenshot_path and pathlib.Path(screenshot_path).exists()) else None
        llm_res = chat_local(
            f"Page Title: {out.get('title', '')}\nBrowser URL: {out.get('final_url', out.get('url', url))}\nTask: {task}\n\nARIA Tree:\n{aria_text}",
            config=cfg,
            track_override=track_override,
            image_paths=imgs,
            system_prompt=ENGLISH_AGENT_SYSTEM_PROMPT,
        )
        out["local_summary"] = llm_res
    return out


def run_cua_cli(
    action: str,
    *,
    hwnd: Optional[int] = None,
    filter_query: Optional[str] = None,
    target: Optional[str] = None,
    element_index: Optional[int] = None,
    x: Optional[int] = None,
    y: Optional[int] = None,
    text: Optional[str] = None,
    key: Optional[str] = None,
    delta_y: Optional[int] = None,
    vision_question: Optional[str] = None,
    track_override: Optional[str] = None,
    config: Optional[LocalKitConfig] = None,
) -> Dict[str, Any]:
    """Delegate Windows UI Automation / CUA actions to safety-guarded runtime/win_cua.py."""
    cfg = config or LocalKitConfig.load()
    if str(RUNTIME_DIR) not in sys.path:
        sys.path.insert(0, str(RUNTIME_DIR))
    import win_cua  # type: ignore

    if action == "list_windows":
        return win_cua.list_windows(filter_query=filter_query)
    if action == "launch_app":
        return win_cua.launch_app(target or "")
    if action == "activate":
        return win_cua.activate_window(int(hwnd or 0))
    if action == "get_window_state":
        cfg.vision.screenshot_dir.mkdir(parents=True, exist_ok=True)
        need_ss = bool(vision_question)
        ss_path = str(cfg.vision.screenshot_dir / f"cua_{int(time.time())}.png") if need_ss else None
        state = win_cua.get_window_state(int(hwnd or 0), include_tree=True, screenshot_path=ss_path)
        if vision_question and state.get("ok") and ss_path and pathlib.Path(ss_path).exists():
            tree_text = json.dumps(state.get("elements", [])[:80], ensure_ascii=False)[:8000]
            state["local_vision_answer"] = chat_local(
                f"Window: {state.get('title')}\nQuestion: {vision_question}\n\nUIA Elements:\n{tree_text}",
                config=cfg,
                track_override=track_override,
                image_paths=[ss_path],
            )
        return state
    if action == "click":
        return win_cua.click_window(int(hwnd or 0), element_index=element_index, x=x, y=y)
    if action == "type_text":
        return win_cua.type_text(int(hwnd or 0), text or "")
    if action == "press_key":
        return win_cua.press_key(int(hwnd or 0), key or "")
    if action == "scroll":
        return win_cua.scroll_window(int(hwnd or 0), delta_y=int(delta_y or -360), x=x, y=y)
    return {"ok": False, "error": f"Unsupported CUA action: {action}"}
