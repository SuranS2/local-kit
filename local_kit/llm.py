"""Unified loopback local LLM client for Track A (Ollama 4B) and Track B (llama-server Bonsai 27B)."""

from __future__ import annotations

import base64
import io
import json
import pathlib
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


def _default_http_post(url: str, payload: Dict[str, Any], timeout: int = 180) -> Dict[str, Any]:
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
    return {
        "prompt_tokens": pt,
        "cached_tokens": cached,
        "cache_hit_pct": cache_hit_pct,
        "completion_tokens": ct,
        "prefill_tok_s": round(timings["prompt_per_second"], 1) if timings.get("prompt_per_second") else (round(pt / (p_ms / 1000.0), 1) if p_ms > 0 and pt > 0 else None),
        "decode_tok_s": round(timings["predicted_per_second"], 1) if timings.get("predicted_per_second") else (round(ct / (e_ms / 1000.0), 1) if e_ms > 0 and ct > 0 else None),
        "load_s": 0.0,
        "wall_s": round(wall_s, 3),
    }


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
            resp = poster(url, payload, 180)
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
            resp = poster(url, payload, 180)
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
