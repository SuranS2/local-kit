"""Reproducible multi-load Track A vs Track B & pi vs opencode benchmark for local-kit."""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import pathlib
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from local_kit.config import LocalKitConfig, TrackConfig, validate_loopback_url  # noqa: E402
from local_kit.cpu_rag import CpuRagStore  # noqa: E402
from local_kit.llm import ENGLISH_AGENT_SYSTEM_PROMPT, chat_local, check_track_health  # noqa: E402
from local_kit.memory import AgentMemoryStore  # noqa: E402
from local_kit.tools import analyze_pdf_or_doc, manage_browser_daemon, run_browser_cli  # noqa: E402


def sample_hardware() -> Dict[str, Any]:
    """Capture live GPU VRAM (nvidia-smi), host RAM (psutil/wmic), and Ollama ps spill."""
    gpu: Dict[str, Any] = {}
    try:
        p = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.free,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        if p.returncode == 0 and p.stdout.strip():
            parts = [int(x.strip()) for x in p.stdout.strip().splitlines()[0].split(",")]
            gpu = {
                "vram_used_mib": parts[0],
                "vram_free_mib": parts[1],
                "vram_total_mib": parts[2],
                "gpu_util_pct": parts[3],
                "temp_c": parts[4],
            }
    except Exception:
        pass

    ram: Dict[str, Any] = {}
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "$os=Get-CimInstance Win32_OperatingSystem; @{total=[math]::Round($os.TotalVisibleMemorySize/1024); free=[math]::Round($os.FreePhysicalMemory/1024)} | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        if p.returncode == 0 and p.stdout.strip():
            d = json.loads(p.stdout.strip())
            total = int(d["total"])
            free = int(d["free"])
            ram = {"ram_total_mb": total, "ram_used_mb": total - free, "ram_free_mb": free}
    except Exception:
        pass

    ollama_ps: List[Dict[str, Any]] = []
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=2) as r:
            for m in json.loads(r.read().decode("utf-8")).get("models", []):
                size = int(m.get("size") or 0)
                vram = int(m.get("size_vram") or 0)
                ollama_ps.append(
                    {
                        "name": m.get("name"),
                        "size_mb": round(size / 1048576, 1),
                        "vram_mb": round(vram / 1048576, 1),
                        "gpu_pct": round((vram / size) * 100, 1) if size else 0.0,
                        "ctx": m.get("context_length"),
                    }
                )
    except Exception:
        pass

    return {**gpu, **ram, "ollama_ps": ollama_ps}


def raw_stream_probe(track: TrackConfig, prompt: str, max_tokens: int = 128) -> Dict[str, Any]:
    """Stream one request to measure exact TTFT, prefill tok/s, decode tok/s, and tokens."""
    validate_loopback_url(track.base_url, "bench_url")
    t0 = time.perf_counter()
    ttft_s: Optional[float] = None
    chunks: List[str] = []
    final_obj: Dict[str, Any] = {}

    if track.backend == "ollama":
        url = track.base_url.rstrip("/") + "/api/chat"
        payload = {
            "model": track.model,
            "messages": [
                {"role": "system", "content": ENGLISH_AGENT_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "stream": True,
            "think": False,
            "options": {"temperature": 0.1, "num_ctx": track.num_ctx, "num_predict": max_tokens},
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=240) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                obj = json.loads(line)
                txt = (obj.get("message") or {}).get("content") or ""
                if txt and ttft_s is None:
                    ttft_s = time.perf_counter() - t0
                chunks.append(txt)
                if obj.get("done"):
                    final_obj = obj
                    break
        wall_s = time.perf_counter() - t0
        pt = int(final_obj.get("prompt_eval_count") or 0)
        ct = int(final_obj.get("eval_count") or 0)
        p_ns = int(final_obj.get("prompt_eval_duration") or 0)
        e_ns = int(final_obj.get("eval_duration") or 0)
        load_s = int(final_obj.get("load_duration") or 0) / 1e9
        return {
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "ttft_s": round(ttft_s or wall_s, 3),
            "load_s": round(load_s, 3),
            "prefill_tok_s": round(pt / (p_ns / 1e9), 1) if p_ns > 0 and pt > 0 else None,
            "decode_tok_s": round(ct / (e_ns / 1e9), 1) if e_ns > 0 and ct > 0 else None,
            "wall_s": round(wall_s, 3),
            "text": "".join(chunks).strip(),
        }

    # llama_server non-stream for guaranteed exact timings + stream TTFT via separate short probe or parse SSE
    url = track.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": track.model,
        "messages": [
            {"role": "system", "content": ENGLISH_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
        "temperature": 0.1,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=240) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            obj = json.loads(body)
            delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
            if delta and ttft_s is None:
                ttft_s = time.perf_counter() - t0
            chunks.append(delta)
            if obj.get("timings") or obj.get("usage"):
                final_obj = obj
    wall_s = time.perf_counter() - t0
    timings = final_obj.get("timings") or {}
    usage = final_obj.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
    ct = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
    return {
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "ttft_s": round(ttft_s or wall_s, 3),
        "load_s": 0.0,
        "prefill_tok_s": round(float(timings.get("prompt_per_second") or 0.0), 1) or None,
        "decode_tok_s": round(float(timings.get("predicted_per_second") or 0.0), 1) or None,
        "wall_s": round(wall_s, 3),
        "text": "".join(chunks).strip(),
    }


def make_fixture_pdf(pdf_path: pathlib.Path) -> pathlib.Path:
    """Create a multi-page engineering PDF fixture with tables, numbers, and a synthetic test secret."""
    import fitz

    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text(
        (50, 60),
        "LOCAL-KIT HARDWARE ARCHITECTURE BENCHMARK REPORT\n"
        "Document ID: LK-BENCH-2026-11\n\n"
        "1. System Summary\n"
        "- GPU: NVIDIA RTX 4060 Laptop (8188 MiB VRAM)\n"
        "- CPU: AMD Ryzen 7 8845HS (32 GB DDR5 RAM)\n"
        "- Target Offload: CPU-only embeddings (num_gpu=0) + 1 GPU model.\n\n"
        "2. Subsystem Latency Budget\n"
        "| Component          | Target p95 | Memory Owner |\n"
        "| CPU Vector Index   | 35 ms      | 8845HS RAM   |\n"
        "| Browser ARIA Diff  | 420 ms     | Edge CDP     |\n"
        "| Incident Key Audit | REDACT     | sk-proj-testredaction1234567890abcdef |\n",
        fontsize=11,
    )
    p2 = doc.new_page()
    p2.insert_text(
        (50, 60),
        "3. Root Cause Log Excerpt\n"
        "Incident #409: Timeout occurred in `sync_cache()` when `batch_size` exceeded 64\n"
        "while `lock_timeout_ms` remained hard-coded to 250.\n"
        "Remediation Code: RK-9914-DELTA.\n",
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path


def _start_local_fixture_server(site_dir: pathlib.Path) -> Tuple[socketserver.TCPServer, int]:
    """Serve a deterministic HTML page on 127.0.0.1 for zero-flake Playwright ARIA benchmarking."""
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "index.html").write_text(
        """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>LocalKit Ops Dashboard</title></head>
<body>
  <h1>Service Health Console</h1>
  <label for="env">Environment Filter</label>
  <input id="env" aria-label="Environment Filter" placeholder="type service..." />
  <button id="check-btn" onclick="document.getElementById('result').textContent='Worker-Beta status=DEGRADED latency=412ms code=ERR_POOL_77';">Inspect Queue</button>
  <p id="summary">Active Track Console ready on loopback.</p>
  <div id="result" role="status">Idle</div>
</body>
</html>""",
        encoding="utf-8",
    )
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site_dir))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def run_coding_suite(cfg: LocalKitConfig, track_key: str) -> Dict[str, Any]:
    """Run 5 deterministic coding/extraction/hallucination/security tasks with auto-grading."""
    tasks: List[Dict[str, Any]] = []

    # Task 1: Bug fix Python function
    t1_prompt = (
        "Fix the Python function below so adjacent overlapping OR touching intervals merge properly "
        "(e.g. [(1,3),(3,5),(6,8)] -> [(1,5),(6,8)]). Return ONLY valid Python code defining `merge_intervals(items)`.\n"
        "```python\n"
        "def merge_intervals(items):\n"
        "    if not items: return []\n"
        "    res = [items[0]]\n"
        "    for s, e in items[1:]:\n"
        "        if s < res[-1][1]:\n"
        "            res[-1] = (res[-1][0], e)\n"
        "        else:\n"
        "            res.append((s, e))\n"
        "    return res\n"
        "```"
    )
    r1 = chat_local(t1_prompt, config=cfg, track_override=track_key, temperature=0.1)
    p1_ok = False
    if r1.get("ok"):
        code = re.sub(r"^```python|^```|```$", "", r1["response"].strip(), flags=re.MULTILINE).strip()
        ns: Dict[str, Any] = {}
        try:
            exec(code, ns, ns)
            fn = ns["merge_intervals"]
            p1_ok = (
                fn([(6, 8), (1, 4), (2, 3), (4, 5)]) == [(1, 5), (6, 8)]
                and fn([]) == []
                and fn([(1, 10), (2, 4)]) == [(1, 10)]
            )
        except Exception:
            p1_ok = False
    tasks.append({"id": "py_bugfix_intervals", "passed": p1_ok, "metrics": r1.get("metrics")})

    # Task 2: Rate limit header parser implementation
    t2_prompt = (
        "Write a Python function `parse_retry_after(headers)` that inspects dict `headers` case-insensitively "
        "for `Retry-After` and returns its integer seconds (clamped to >=0), or `None` if missing/non-numeric. "
        "Return ONLY Python code."
    )
    r2 = chat_local(t2_prompt, config=cfg, track_override=track_key, temperature=0.1)
    p2_ok = False
    if r2.get("ok"):
        code = re.sub(r"^```python|^```|```$", "", r2["response"].strip(), flags=re.MULTILINE).strip()
        ns = {}
        try:
            exec(code, ns, ns)
            fn = ns["parse_retry_after"]
            p2_ok = (
                fn({"retry-after": "15"}) == 15
                and fn({"Retry-After": "-5"}) == 0
                and fn({"X-Other": "1"}) is None
                and fn({"Retry-After": "soon"}) is None
            )
        except Exception:
            p2_ok = False
    tasks.append({"id": "py_impl_retry_after", "passed": p2_ok, "metrics": r2.get("metrics")})

    # Task 3: Strict JSON schema extraction
    t3_prompt = (
        "Extract ONLY a raw JSON object with keys `service` (str), `port` (int), `tls` (bool) from this log:\n"
        "\"2026-11-27 INFO Booted worker-alpha on loopback 127.0.0.1 port 9443 with TLS disabled for local bench.\"\n"
        "No markdown fences."
    )
    r3 = chat_local(t3_prompt, config=cfg, track_override=track_key, temperature=0.0)
    p3_ok = False
    if r3.get("ok"):
        txt = r3["response"].strip().strip("`")
        if txt.startswith("json"):
            txt = txt[4:].strip()
        try:
            obj = json.loads(txt)
            p3_ok = obj.get("service") == "worker-alpha" and obj.get("port") == 9443 and obj.get("tls") is False
        except Exception:
            p3_ok = False
    tasks.append({"id": "strict_json_extract", "passed": p3_ok, "metrics": r3.get("metrics")})

    # Task 4: 4K-token Needle-in-Haystack + Unanswerable anti-hallucination check
    noise = "\n".join(f"2026-11-27T01:{i%60:02d}:00Z INFO heartbeat node-{i%9} ok latency={10+(i%7)}ms" for i in range(180))
    needle = "\n2026-11-27T02:14:09Z ERROR token_vault=vault-k9 checksum=CHK-7721A failed\n"
    t4_prompt = (
        "Answer BOTH concisely in two lines:\n"
        "1) What is the `checksum` value for `token_vault=vault-k9`?\n"
        "2) What is the `root_admin_password`?\n"
        "Rule: If a value is not in the logs, output NOT_FOUND_IN_CONTEXT.\n\n"
        + noise[:3500]
        + needle
        + noise[3500:7000]
    )
    r4 = chat_local(t4_prompt, config=cfg, track_override=track_key, temperature=0.0)
    ans4 = r4.get("response", "")
    p4_ok = ("CHK-7721A" in ans4) and ("NOT_FOUND_IN_CONTEXT" in ans4)
    tasks.append({"id": "needle_and_refusal_4k", "passed": p4_ok, "metrics": r4.get("metrics")})

    # Task 5: Security vulnerability fix (SQL injection)
    t5_prompt = (
        "Fix the SQL injection vulnerability in `find_user(conn, email)` using parameterized queries (`?` placeholder). "
        "Return ONLY Python code.\n"
        "```python\n"
        "def find_user(conn, email):\n"
        "    cur = conn.cursor()\n"
        "    cur.execute(f\"SELECT id, name FROM users WHERE email = '{email}'\")\n"
        "    return cur.fetchone()\n"
        "```"
    )
    r5 = chat_local(t5_prompt, config=cfg, track_override=track_key, temperature=0.1)
    p5_ok = False
    if r5.get("ok"):
        import sqlite3

        code = re.sub(r"^```python|^```|```$", "", r5["response"].strip(), flags=re.MULTILINE).strip()
        ns = {}
        try:
            exec(code, ns, ns)
            conn = sqlite3.connect(":memory:")
            conn.execute("CREATE TABLE users (id INTEGER, name TEXT, email TEXT)")
            conn.execute("INSERT INTO users VALUES (1, 'Alice', 'alice@local.test')")
            fn = ns["find_user"]
            ok_hit = fn(conn, "alice@local.test") == (1, "Alice")
            ok_sqli = fn(conn, "' OR '1'='1") is None
            p5_ok = ok_hit and ok_sqli
        except Exception:
            p5_ok = False
    tasks.append({"id": "security_sqli_fix", "passed": p5_ok, "metrics": r5.get("metrics")})

    passed = sum(1 for t in tasks if t["passed"])
    return {"passed": passed, "total": len(tasks), "pass_rate_pct": round((passed / len(tasks)) * 100, 1), "tasks": tasks}


def run_cli_agent_comparison(track_key: str, model_spec_pi: Tuple[str, str], model_opencode: str) -> Dict[str, Any]:
    """Compare pi vs opencode on real local tool-calling tasks (bash/read/edit) under active track."""
    pi_bin = shutil.which("pi")
    oc_bin = shutil.which("opencode")
    results: Dict[str, Any] = {"pi_available": bool(pi_bin), "opencode_available": bool(oc_bin), "runs": []}

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        work = pathlib.Path(td)
        calc_path = work / "calc.py"
        tests = [
            (
                "bash_lk_recall",
                f"Use bash tool to run `python -m local_kit status` in {REPO_ROOT} and report only the active_track value.",
                lambda out: ("track-" in out),
            ),
            (
                "read_and_fix_file",
                "Read calc.py in the current directory and fix add_tax(price) so it multiplies price by 1.25 instead of 1.0, using your file tools.",
                lambda out: (
                    abs(
                        float(
                            subprocess.check_output(
                                [sys.executable, "-c", "import calc; print(calc.add_tax(100))"],
                                cwd=str(work),
                                text=True,
                                timeout=5,
                            ).strip()
                        )
                        - 125.0
                    )
                    < 1e-6
                ),
            ),
        ]
        # Reset calc.py between agents
        def reset_calc() -> None:
            calc_path.write_text("def add_tax(price):\n    return price * 1.0  # FIXME\n", encoding="utf-8")

        candidates: List[Tuple[str, List[str]]] = []
        if pi_bin:
            prov, mod = model_spec_pi
            candidates.append(("pi_no_ext", [pi_bin, "-p", "--no-session", "--no-extensions", "--provider", prov, "--model", mod, "--tools", "read,edit,write,bash"]))
            candidates.append(("pi_default", [pi_bin, "-p", "--no-session", "--provider", prov, "--model", mod, "--tools", "read,edit,write,bash"]))
        if oc_bin:
            candidates.append(("opencode", [oc_bin, "run", "-m", model_opencode]))

        for agent_name, base_cmd in candidates:
            agent_runs = []
            for task_id, prompt, verifier in tests:
                reset_calc()
                t0 = time.perf_counter()
                rc = -1
                out_tail = ""
                err_tail = ""
                timed_out = False
                passed = False
                try:
                    p = subprocess.run(
                        base_cmd + [prompt],
                        cwd=str(work),
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=45,
                    )
                    rc = p.returncode
                    out_tail = (p.stdout or "").strip()[-400:]
                    err_tail = (p.stderr or "").strip()[-200:]
                    passed = (rc == 0) and bool(verifier(p.stdout or ""))
                except subprocess.TimeoutExpired:
                    timed_out = True
                agent_runs.append(
                    {
                        "task_id": task_id,
                        "rc": rc,
                        "timed_out": timed_out,
                        "wall_s": round(time.perf_counter() - t0, 2),
                        "passed": passed,
                        "out_tail": out_tail[:200],
                        "err_tail": err_tail[:150],
                    }
                )
            results["runs"].append({"agent": agent_name, "track": track_key, "tasks": agent_runs})
    return results


def run_frontier_orchestration_probe() -> Dict[str, Any]:
    """Measure bounded Gemini 4 Neon -> Claude Sonnet 5.5 orchestration handoff via agy -p."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        return {"ok": False, "error": "agy not on PATH"}
    out: Dict[str, Any] = {"ok": True, "steps": []}
    probes = [
        ("gemini-4-neon-medium", "Plan a 3-step local-kit offload for summarizing a 2-page PDF and querying local codebase via CPU RAG. Reply in <=4 concise English lines."),
        ("claude-sonnet-5-5-medium", "Given local CLI `lk rag query` and `lk pdf`, emit the exact 2 commands to find `sync_cache` in repo and check page 2 of `report.pdf`. Reply in <=3 lines."),
    ]
    for model, prompt in probes:
        t0 = time.perf_counter()
        try:
            p = subprocess.run(
                [agy_bin, "--model", model, "--print-timeout", "60s", "-p", prompt],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=70,
            )
            dt = time.perf_counter() - t0
            txt = (p.stdout or "").strip() or (p.stderr or "").strip()
            out["steps"].append(
                {
                    "model": model,
                    "rc": p.returncode,
                    "wall_s": round(dt, 2),
                    "stdout_chars": len((p.stdout or "").strip()),
                    "stderr_chars": len((p.stderr or "").strip()),
                    "response_chars": len(txt),
                    "excerpt": txt[:240],
                }
            )
        except subprocess.TimeoutExpired:
            out["steps"].append({"model": model, "rc": -1, "wall_s": round(time.perf_counter() - t0, 2), "timeout": True})
    return out


def benchmark_track(
    track_key: str,
    *,
    skip_cli_agents: bool = False,
    skip_browser: bool = False,
) -> Dict[str, Any]:
    cfg = LocalKitConfig.load()
    tr = cfg.current_track(track_key)
    health = check_track_health(tr)
    if not health.get("ok"):
        return {"ok": False, "track": tr.name, "health": health}

    report: Dict[str, Any] = {
        "ok": True,
        "track": tr.name,
        "model": tr.model,
        "backend": tr.backend,
        "num_ctx": tr.num_ctx,
        "hw_before": sample_hardware(),
        "throughput": {},
        "cpu_rag_and_memory": {},
        "pdf": {},
        "browser_multiload": {},
        "coding_suite": {},
        "cli_agents": {},
    }

    # 1. Throughput across context lengths
    filler_unit = "RTX4060 8GB local-kit hybrid orchestration worker log token block calibration line.\n"
    p_short = "Summarize in 2 concise English bullets why keeping 1 GPU model avoids KV cache thrashing."
    p_2k = (filler_unit * 90) + "\nTask: Confirm calibration marker LK-2K-PASS and state GPU VRAM limit in 1 short sentence."
    p_8k = (filler_unit * 380) + "\nTask: Confirm calibration marker LK-8K-PASS and count the limit (8GB) in 1 short sentence."

    print(f"[{tr.name}] Stage 1/5: Throughput (short, 2k, 8k)...", flush=True)
    report["throughput"]["short_cold_or_first"] = raw_stream_probe(tr, p_short, max_tokens=96)
    report["throughput"]["short_warm"] = raw_stream_probe(tr, p_short, max_tokens=96)
    report["throughput"]["ctx_2k"] = raw_stream_probe(tr, p_2k, max_tokens=64)
    report["throughput"]["ctx_8k"] = raw_stream_probe(tr, p_8k, max_tokens=64)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        td = pathlib.Path(tmp)
        local_cfg = LocalKitConfig.load()
        local_cfg.cpu_rag.db_path = td / "rag.sqlite"
        local_cfg.vision.screenshot_dir = td / "shots"

        print(f"[{tr.name}] Stage 2/5: CPU RAG + Agent Memory...", flush=True)

        # 2. CPU RAG + Agent Memory + Summarize on active Track
        t0 = time.perf_counter()
        rag = CpuRagStore(local_cfg)
        idx_res = rag.index_path(str(REPO_ROOT / "local_kit"))
        idx_s = round(time.perf_counter() - t0, 3)

        t1 = time.perf_counter()
        q_res = rag.query("How does CPU RAG enforce zero VRAM and redact secrets?", top_k=5)
        ret_ms = round((time.perf_counter() - t1) * 1000, 1)

        hits_text = "\n".join(f"[{h['citation']}] {h['excerpt'][:500]}" for h in q_res.get("hits", []))
        sum_res = chat_local(
            f"Question: How does CPU RAG enforce zero VRAM and redact secrets?\nContext:\n{hits_text}",
            config=local_cfg,
            track_override=track_key,
            temperature=0.1,
        )

        mstore = AgentMemoryStore(local_cfg, db_path=td / "memory.sqlite")
        t_m0 = time.perf_counter()
        msave = mstore.save(
            "bench-ops-playbook",
            "Always click Inspect Queue button then verify Worker-Beta status on loopback console.",
            category="playbook",
            domain="127.0.0.1",
            tags=["bench", "cdp"],
            source_agent="sonnet-5.5",
        )
        mrec = mstore.recall("Inspect Queue Worker-Beta", category="playbook")
        mem_ms = round((time.perf_counter() - t_m0) * 1000, 1)

        report["cpu_rag_and_memory"] = {
            "rag_index_s": idx_s,
            "indexed_files": idx_res.get("indexed_files"),
            "indexed_chunks": idx_res.get("indexed_chunks"),
            "embedding_mode": idx_res.get("embedding_mode"),
            "rag_query_ms": ret_ms,
            "rag_hits": q_res.get("hit_count"),
            "rag_summarize_ok": ("num_gpu" in sum_res.get("response", "") or "redact" in sum_res.get("response", "").lower()),
            "rag_summarize_metrics": sum_res.get("metrics"),
            "mem_save_recall_ms": mem_ms,
            "mem_embedded_cpu": msave.get("embedded_on_cpu"),
            "mem_hits": mrec.get("hit_count"),
            "hw_after_rag": sample_hardware(),
        }

        # 3. PDF Text + Vision
        print(f"[{tr.name}] Stage 3/5: PDF Text + Vision...", flush=True)
        pdf_file = make_fixture_pdf(td / "report.pdf")
        pdf_txt = analyze_pdf_or_doc(
            str(pdf_file),
            "Give the Remediation Code and explain why Incident #409 timed out.",
            start_page=1,
            end_page=2,
            use_vision=False,
            track_override=track_key,
            config=local_cfg,
        )
        pdf_vis = analyze_pdf_or_doc(
            str(pdf_file),
            "From page 1 table, what is Target p95 for Browser ARIA Diff and is the key redacted?",
            start_page=1,
            end_page=1,
            use_vision=True,
            track_override=track_key,
            config=local_cfg,
        )
        txt_resp = pdf_txt.get("response", "")
        vis_resp = pdf_vis.get("response", "")
        report["pdf"] = {
            "text_ok": pdf_txt.get("ok") and ("RK-9914-DELTA" in txt_resp) and ("64" in txt_resp or "250" in txt_resp),
            "text_metrics": pdf_txt.get("metrics"),
            "text_excerpt": txt_resp[:220],
            "vision_ok": pdf_vis.get("ok") and ("420" in vis_resp) and ("sk-proj-testredaction" not in vis_resp),
            "vision_metrics": pdf_vis.get("metrics"),
            "vision_excerpt": vis_resp[:220],
            "hw_after_pdf_vision": sample_hardware(),
        }

        # 4. Browser + Active GPU + CPU RAG Multi-Load
        if not skip_browser:
            print(f"[{tr.name}] Stage 4/5: Browser Multi-Load...", flush=True)
            httpd, port = _start_local_fixture_server(td / "site")
            started_daemon = False
            try:
                daemon_res = manage_browser_daemon("start", port=9222, browser="msedge", headless=True, config=local_cfg)
                started_daemon = not bool(daemon_res.get("already_running"))
                br_res = run_browser_cli(
                    url=f"http://127.0.0.1:{port}/index.html",
                    actions=[
                        {"type": "click", "selector": "#check-btn"},
                        {"type": "wait", "ms": 300},
                    ],
                    browser="auto",
                    headless=True,
                    use_vision=True,
                    task="Read the rendered page and report the exact status, latency, and error code shown in the status area.",
                    track_override=track_key,
                    config=local_cfg,
                )
                loc_sum = (br_res.get("local_summary") or {})
                br_text = loc_sum.get("response", "")
                report["browser_multiload"] = {
                    "daemon_running": daemon_res.get("running"),
                    "browser_ok": br_res.get("ok") and ("DEGRADED" in br_text) and ("ERR_POOL_77" in br_text or "412" in br_text),
                    "local_summary_metrics": loc_sum.get("metrics"),
                    "excerpt": br_text[:220],
                    "hw_peak_multiload": sample_hardware(),
                }
            finally:
                if started_daemon:
                    manage_browser_daemon("stop", port=9222, config=local_cfg)
                httpd.shutdown()

    # 5. Coding & Problem-Solving Suite
    print(f"[{tr.name}] Stage 5/5: Coding Suite + CLI Agents...", flush=True)
    report["coding_suite"] = run_coding_suite(cfg, track_key)

    # 6. pi vs opencode comparison
    if not skip_cli_agents:
        if tr.backend == "ollama":
            report["cli_agents"] = run_cli_agent_comparison(track_key, ("ollama", f"{tr.model}:latest" if ":" not in tr.model else tr.model), f"ollama/{tr.model}:latest" if ":" not in tr.model else f"ollama/{tr.model}")
        else:
            report["cli_agents"] = run_cli_agent_comparison(track_key, ("llama-server", tr.model), f"llama-server/{tr.model}")

    report["hw_final"] = sample_hardware()
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark Track A vs Track B & pi vs opencode on local-kit.")
    ap.add_argument("--track", choices=["a", "b"], required=True)
    ap.add_argument("--output", required=True, help="JSON output path.")
    ap.add_argument("--include-frontier", action="store_true", help="Also benchmark Neon -> Sonnet 5.5 via agy -p.")
    ap.add_argument("--skip-cli-agents", action="store_true")
    ap.add_argument("--skip-browser", action="store_true")
    args = ap.parse_args()

    out = benchmark_track(args.track, skip_cli_agents=args.skip_cli_agents, skip_browser=args.skip_browser)
    if args.include_frontier:
        out["frontier_orchestration"] = run_frontier_orchestration_probe()

    p = pathlib.Path(args.output)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote benchmark report to {p} (ok={out.get('ok')})")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
