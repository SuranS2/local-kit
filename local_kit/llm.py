"""Unified loopback local LLM client for Track A (Ollama 4B) and Track B (llama-server Bonsai 27B)."""

from __future__ import annotations

import base64
import io
import json
import pathlib
import re
import subprocess
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from local_kit.config import LocalKitConfig, TrackConfig, redact_text, validate_loopback_url

ENGLISH_AGENT_SYSTEM_PROMPT = (
    "You are a local on-device support worker running inside an engineering orchestration pipeline.\n"
    "Respond IN CONCISE ENGLISH ONLY (unless the user explicitly requests Korean UI text) to save tokens and keep handoffs unambiguous.\n"
    "Never invent facts outside the provided context. If information is missing, output NOT_FOUND_IN_CONTEXT.\n"
    "Never echo raw API keys, passwords, tokens, private keys, or personal identifiers; replace them with [REDACTED]."
)

HttpPostFn = Callable[[str, Dict[str, Any], int], Dict[str, Any]]


def _default_http_post(url: str, payload: Dict[str, Any], timeout: int = 240) -> Dict[str, Any]:
    validate_loopback_url(url, "local_llm_url")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def encode_image_resized(image_path: str, *, max_dim: int = 1024, jpeg_quality: int = 80) -> str:
    """Downscale image to fit 8GB VRAM vision token budget cleanly and return base64 JPEG."""
    p = pathlib.Path(image_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"Image not found: {p}")
    try:
        from PIL import Image

        with Image.open(p) as img:
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            w, h = img.size
            if max(w, h) > max_dim:
                scale = max_dim / float(max(w, h))
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=jpeg_quality)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(p.read_bytes()).decode("ascii")


def apply_single_frame_sliding_window(
    messages: List[Dict[str, Any]],
    *,
    max_images: int = 1,
) -> List[Dict[str, Any]]:
    """Keep only the latest `max_images` screenshots in history to avoid 8GB VRAM KV explosion."""
    if max_images < 1:
        max_images = 1
    image_positions: List[int] = []
    for idx, msg in enumerate(messages):
        if msg.get("images") or (
            isinstance(msg.get("content"), list)
            and any(part.get("type") == "image_url" for part in msg["content"] if isinstance(part, dict))
        ):
            image_positions.append(idx)

    drop_indices = set(image_positions[:-max_images]) if len(image_positions) > max_images else set()
    cleaned: List[Dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        if idx not in drop_indices:
            cleaned.append(msg)
            continue
        cloned = dict(msg)
        if "images" in cloned:
            cloned.pop("images", None)
            cloned["content"] = f"{cloned.get('content', '')}\n[Earlier screenshot omitted to save 8GB VRAM]".strip()
        elif isinstance(cloned.get("content"), list):
            text_parts = [
                p.get("text", "")
                for p in cloned["content"]
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            text_parts.append("[Earlier screenshot omitted to save 8GB VRAM]")
            cloned["content"] = "\n".join(t for t in text_parts if t)
        cleaned.append(cloned)
    return cleaned


def check_track_health(track: TrackConfig) -> Dict[str, Any]:
    """Check readiness of the configured loopback track."""
    validate_loopback_url(track.base_url, f"{track.name}.base_url")
    if track.backend == "ollama":
        url = track.base_url.rstrip("/") + "/api/tags"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
            base_names = {m.split(":")[0] for m in models} | set(models)
            return {
                "ok": True,
                "track": track.name,
                "backend": "ollama",
                "url": track.base_url,
                "model": track.model,
                "model_installed": track.model in base_names,
                "installed_models": models,
            }
        except Exception as exc:
            safe_err, _ = redact_text(str(exc))
            return {"ok": False, "track": track.name, "backend": "ollama", "url": track.base_url, "error": safe_err}

    # OpenAI-compatible / Basalt-Ada / Magnitude / llama-server health
    base = track.base_url.rstrip("/")
    root_url = base[:-3] if base.endswith("/v1") else base
    probe_urls = [root_url + "/health", base + "/models"]
    last_err = ""
    for probe_url in probe_urls:
        try:
            with urllib.request.urlopen(urllib.request.Request(probe_url, method="GET"), timeout=3) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            return {
                "ok": True,
                "track": track.name,
                "backend": track.backend,
                "url": track.base_url,
                "model": track.model,
                "health": body[:200],
            }
        except Exception as exc:
            last_err = str(exc)
    safe_err, _ = redact_text(last_err)
    return {"ok": False, "track": track.name, "backend": track.backend, "url": track.base_url, "error": safe_err}


def _extract_metrics(backend: str, resp: Dict[str, Any], wall_s: float) -> Dict[str, Any]:
    """Normalize prompt/completion token counts and tok/s across Ollama and llama-server."""
    if backend == "ollama":
        pt = int(resp.get("prompt_eval_count") or 0)
        ct = int(resp.get("eval_count") or 0)
        p_ns = int(resp.get("prompt_eval_duration") or 0)
        e_ns = int(resp.get("eval_duration") or 0)
        load_ns = int(resp.get("load_duration") or 0)
        return {
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "prefill_tok_s": round(pt / (p_ns / 1e9), 1) if p_ns > 0 and pt > 0 else None,
            "decode_tok_s": round(ct / (e_ns / 1e9), 1) if e_ns > 0 and ct > 0 else None,
            "load_s": round(load_ns / 1e9, 3),
            "wall_s": round(wall_s, 3),
        }
    usage = resp.get("usage") or {}
    timings = resp.get("timings") or {}
    pt = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
    ct = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
    pt_details = usage.get("prompt_tokens_details") or {}
    cached = int(pt_details.get("cached_tokens") or timings.get("cache_n") or 0)
    cache_hit_pct = round(min(cached, pt) / pt * 100.0, 1) if pt > 0 and cached > 0 else 0.0
    p_ms = float(timings.get("prompt_ms") or 0.0)
    e_ms = float(timings.get("predicted_ms") or 0.0)
    out = {
        "prompt_tokens": pt,
        "cached_tokens": cached,
        "cache_hit_pct": cache_hit_pct,
        "completion_tokens": ct,
        "prefill_tok_s": round(timings["prompt_per_second"], 1) if timings.get("prompt_per_second") else (round(pt / (p_ms / 1000.0), 1) if p_ms > 0 and pt > 0 else None),
        "decode_tok_s": round(timings["predicted_per_second"], 1) if timings.get("predicted_per_second") else (round(ct / (e_ms / 1000.0), 1) if e_ms > 0 and ct > 0 else None),
        "load_s": 0.0,
        "wall_s": round(wall_s, 3),
    }
    if timings.get("read_ms") is not None:
        out["read_ms"] = timings["read_ms"]
    if timings.get("read_per_second") is not None:
        out["read_per_second"] = timings["read_per_second"]
    return out


def ensure_other_gpu_model_unloaded(target_track: TrackConfig, cfg: LocalKitConfig) -> List[str]:
    """Unload competing local GPU models without stopping any daemon server."""
    unloaded: List[str] = []
    for name, other in cfg.tracks.items():
        if name == target_track.name or other.base_url == target_track.base_url:
            continue
        validate_loopback_url(other.base_url, f"tracks.{name}.base_url")
        # Basalt-Ada / llama-server: check /health and POST /unload (server stays alive)
        if ":18080" in other.base_url or "basalt" in name.lower():
            root = other.base_url.rstrip("/")
            if root.endswith("/v1"):
                root = root[:-3]
            try:
                with urllib.request.urlopen(urllib.request.Request(root + "/health", method="GET"), timeout=2) as r:
                    health = json.loads(r.read().decode("utf-8", errors="replace"))
                if health.get("loaded") or health.get("loading"):
                    req = urllib.request.Request(
                        root + "/unload",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15):
                        pass
                    unloaded.append(name)
            except Exception:
                pass
        # Magnitude (:10100): unload active model via `magnitude models stop` (daemon stays alive)
        elif ":10100" in other.base_url or "magnitude" in name.lower():
            # Skip if target Basalt is already loaded (0ms fast path)
            if ":18080" in target_track.base_url or "basalt" in target_track.name.lower():
                troot = target_track.base_url.rstrip("/")
                if troot.endswith("/v1"):
                    troot = troot[:-3]
                try:
                    with urllib.request.urlopen(urllib.request.Request(troot + "/health", method="GET"), timeout=2) as r:
                        if json.loads(r.read().decode("utf-8", errors="replace")).get("loaded"):
                            continue
                except Exception:
                    pass
            try:
                p = subprocess.run(
                    ["magnitude.exe", "models", "stop"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if p.returncode == 0:
                    unloaded.append(name)
            except Exception:
                pass
    return unloaded


def get_free_ram_mib() -> Optional[int]:
    """Return available physical RAM in MiB (Windows GlobalMemoryStatusEx, Linux /proc/meminfo)."""
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if hasattr(ctypes, "windll"):
            ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            if ok:
                return int(stat.ullAvailPhys // 1048576)
    except Exception:
        pass
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1]) // 1024
    except Exception:
        pass
    return None


def _find_basalt_track(cfg: LocalKitConfig) -> TrackConfig:
    for name, tr in cfg.tracks.items():
        if ":18080" in tr.base_url or "basalt" in name.lower():
            return tr
    if "basalt-2.65" in cfg.tracks:
        return cfg.tracks["basalt-2.65"]
    return cfg.current_track()


def _response_status(status_code: Any) -> Optional[int]:
    if isinstance(status_code, int):
        return status_code
    if isinstance(status_code, dict):
        for key in ("status", "status_code", "code"):
            val = status_code.get(key)
            if isinstance(val, int):
                return val
    return None


def _exc_status(exc: Exception) -> Optional[int]:
    for attr in ("code", "status", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    return None


def trim_basalt_working_set(
    config: Optional[LocalKitConfig] = None,
    *,
    reason: str = "manual",
    http_post_fn: Optional[HttpPostFn] = None,
) -> Dict[str, Any]:
    """Best-effort request to trim Basalt/llama-server working set (404 fallback /trim, 409 busy)."""
    cfg = config or LocalKitConfig.load()
    track = _find_basalt_track(cfg)
    base = track.base_url.rstrip("/")
    root = base[:-3] if base.endswith("/v1") else base
    primary_url = validate_loopback_url(root + "/v1/trim", "basalt_trim_url")
    fallback_url = validate_loopback_url(root + "/trim", "basalt_trim_url")
    free_before = get_free_ram_mib()
    poster = http_post_fn or _default_http_post

    ok = True
    supported: Optional[bool] = None
    busy = False
    used_url = primary_url
    basalt_response: Any = None

    def _post(target_url: str) -> Any:
        return poster(target_url, {}, 30)

    try:
        basalt_response = _post(primary_url)
        status = _response_status(basalt_response)
        if status == 404:
            raise _TrimStatusError(404)
        if status == 409:
            supported, busy = True, True
            basalt_response = {"status": 409, "busy": True} if not isinstance(basalt_response, dict) else basalt_response
        else:
            supported = True
    except Exception as exc:
        code = _exc_status(exc)
        if code == 404:
            used_url = fallback_url
            try:
                basalt_response = _post(fallback_url)
                status2 = _response_status(basalt_response)
                if status2 == 404:
                    supported = False
                elif status2 == 409:
                    supported, busy = True, True
                    basalt_response = {"status": 409, "busy": True} if not isinstance(basalt_response, dict) else basalt_response
                else:
                    supported = True
            except Exception as exc2:
                code2 = _exc_status(exc2)
                if code2 == 404:
                    supported = False
                    basalt_response = {"status": 404, "error": "trim endpoint unsupported"}
                elif code2 == 409:
                    supported, busy = True, True
                    basalt_response = {"status": 409, "busy": True}
                else:
                    ok = False
                    safe_err, _ = redact_text(str(exc2))
                    basalt_response = {"error": safe_err}
        elif code == 409:
            supported, busy = True, True
            basalt_response = {"status": 409, "busy": True}
        else:
            ok = False
            safe_err, _ = redact_text(str(exc))
            basalt_response = {"error": safe_err}

    free_after = get_free_ram_mib()
    return {
        "ok": ok,
        "supported": supported,
        "reason": reason,
        "url": used_url,
        "free_ram_before_mib": free_before,
        "free_ram_after_mib": free_after,
        "basalt_response": basalt_response,
        "busy": busy,
    }


class _TrimStatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.code = status


def maybe_auto_trim_basalt(
    config: Optional[LocalKitConfig] = None,
    *,
    threshold_mib: int = 3072,
    free_ram_fn: Optional[Callable[[], Optional[int]]] = None,
    trim_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Trim Basalt working set when free physical RAM drops below threshold."""
    cfg = config or LocalKitConfig.load()
    free_fn = free_ram_fn or get_free_ram_mib
    trim = trim_fn or trim_basalt_working_set
    try:
        free = free_fn()
    except Exception:
        return None
    if free is None:
        return None
    if free < threshold_mib:
        return trim(cfg, reason="auto_low_ram")
    return None


def _concise_english_json(raw_text: str, max_chars: int = 800) -> tuple[str, bool]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()
    try:
        obj = json.loads(text)
    except Exception:
        return text[:max_chars], False
    compact = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact, True
    prefix = '{"truncated":true,"text":'
    suffix = "}"
    budget = max(0, max_chars - len(prefix) - len(suffix) - 2)
    trimmed = text[:budget]
    while trimmed:
        escaped = json.dumps(trimmed, ensure_ascii=False)
        candidate = prefix + escaped + suffix
        if len(candidate) <= max_chars:
            return candidate, True
        trimmed = trimmed[:-1]
    return prefix + '""' + suffix, True


def stateless_vision_extract(
    image_path: str,
    prompt: str,
    *,
    config: Optional[LocalKitConfig] = None,
    track_override: str = "basalt-2.65",
    json_mode: bool = True,
    http_post_fn: Optional[HttpPostFn] = None,
) -> Dict[str, Any]:
    """Single-turn stateless vision side-call returning concise English JSON (<=800 chars)."""
    system_prompt = (
        ENGLISH_AGENT_SYSTEM_PROMPT
        + "\nReturn ONLY one concise English JSON object (<=800 characters). No markdown fences or extra prose."
    )
    full_prompt = (
        f"{prompt}\n\nReturn ONLY a concise English JSON object (<=800 characters)."
    )
    res = chat_local(
        full_prompt,
        config=config,
        track_override=track_override,
        system_prompt=system_prompt,
        image_paths=[str(image_path)],
        think=False,
        temperature=0.1,
        json_mode=json_mode,
        http_post_fn=http_post_fn,
    )
    out = dict(res)
    out["stateless"] = True
    out["max_chars"] = 800
    if not out.get("ok"):
        return out
    concise, valid = _concise_english_json(str(out.get("response", "")), 800)
    out["response"] = concise
    out["json_valid"] = valid
    out["chars"] = len(concise)
    return out


def chat_local(
    prompt: str,
    *,
    config: Optional[LocalKitConfig] = None,
    track_override: Optional[str] = None,
    system_prompt: Optional[str] = None,
    image_paths: Optional[List[str]] = None,
    think: Optional[bool] = None,
    temperature: float = 0.3,
    json_mode: bool = False,
    response_format: Optional[Dict[str, Any]] = None,
    http_post_fn: Optional[HttpPostFn] = None,
) -> Dict[str, Any]:
    """Send a local chat/vision request to Track A (Ollama) or Track B (llama-server), fail-closed."""
    cfg = config or LocalKitConfig.load()
    track = cfg.current_track(track_override)
    use_think = track.default_think if think is None else bool(think)
    sys_msg = system_prompt or ENGLISH_AGENT_SYSTEM_PROMPT
    poster = http_post_fn or _default_http_post
    if http_post_fn is None:
        ensure_other_gpu_model_unloaded(track, cfg)
        if ":18080" in track.base_url or "basalt" in track.name.lower():
            try:
                maybe_auto_trim_basalt(cfg)
            except Exception:
                pass

    # Keep only latest max_images_in_context screenshots to protect 8GB VRAM
    limited_images = (image_paths or [])[-cfg.vision.max_images_in_context :] if image_paths else []
    encoded_images = [
        encode_image_resized(img, max_dim=cfg.vision.max_dim, jpeg_quality=cfg.vision.jpeg_quality)
        for img in limited_images
    ]

    t0 = time.perf_counter()
    try:
        if track.backend == "ollama":
            url = track.base_url.rstrip("/") + "/api/chat"
            user_msg: Dict[str, Any] = {"role": "user", "content": prompt}
            if encoded_images:
                user_msg["images"] = encoded_images
            messages = apply_single_frame_sliding_window(
                [{"role": "system", "content": sys_msg}, user_msg],
                max_images=cfg.vision.max_images_in_context,
            )
            payload: Dict[str, Any] = {
                "model": track.model,
                "messages": messages,
                "stream": False,
                "think": use_think,
                "options": {
                    "temperature": temperature,
                    "num_ctx": track.num_ctx,
                },
            }
            if response_format is not None or json_mode:
                payload["format"] = "json"
            resp = poster(url, payload, 240)
            raw_text = str(resp.get("message", {}).get("content", "")).strip()
        else:
            url = track.base_url.rstrip("/") + "/chat/completions"
            if encoded_images:
                content: Any = [{"type": "text", "text": prompt}] + [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                    for b64 in encoded_images
                ]
            else:
                content = prompt
            messages = apply_single_frame_sliding_window(
                [{"role": "system", "content": sys_msg}, {"role": "user", "content": content}],
                max_images=cfg.vision.max_images_in_context,
            )
            eff_temp = 1.0 if use_think else temperature
            payload = {
                "model": track.model,
                "messages": messages,
                "temperature": eff_temp,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": track.min_p if eff_temp > 0 else 0.0,
                "chat_template_kwargs": {"enable_thinking": use_think},
            }
            if track.logit_bias:
                payload["logit_bias"] = dict(track.logit_bias)
            if response_format is not None:
                payload["response_format"] = dict(response_format)
            elif json_mode:
                payload["response_format"] = {"type": "json_object"}
            resp = poster(url, payload, 240)
            choices = resp.get("choices") or []
            raw_text = str((choices[0].get("message") or {}).get("content", "")).strip() if choices else ""

        wall_s = time.perf_counter() - t0
        metrics = _extract_metrics(track.backend, resp, wall_s)
        if not raw_text:
            return {
                "ok": False,
                "error_code": "ERR_LOCAL_EMPTY_RESPONSE",
                "track": track.name,
                "backend": track.backend,
                "model": track.model,
                "metrics": metrics,
                "error": "Local model returned an empty response.",
            }
        safe_text, redacted = redact_text(raw_text)
        return {
            "ok": True,
            "track": track.name,
            "backend": track.backend,
            "model": track.model,
            "think": use_think,
            "images_sent": len(encoded_images),
            "metrics": metrics,
            "response": safe_text,
            "redacted_rules": redacted,
        }
    except Exception as exc:
        safe_err, _ = redact_text(str(exc))
        return {
            "ok": False,
            "error_code": "ERR_LOCAL_PROVIDER_UNAVAILABLE",
            "track": track.name,
            "backend": track.backend,
            "model": track.model,
            "error": f"Local backend unavailable (fail-closed, zero cloud calls): {safe_err}",
        }
