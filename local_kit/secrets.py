"""Windows DPAPI-only secret storage for external API keys (no env-var fallback)."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import pathlib
from ctypes import wintypes
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from local_kit.config import redact_text

_DPAPI_ENTROPY = b"local-kit.dpapi.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_MIN_KEY_LEN = 20


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def default_secret_store_dir() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
    return pathlib.Path(base) / "local-kit"


def _secret_paths(store_dir: Optional[pathlib.Path] = None) -> Tuple[pathlib.Path, pathlib.Path]:
    root = pathlib.Path(store_dir) if store_dir is not None else default_secret_store_dir()
    return root / "gemini.dpapi", root / "gemini.meta.json"


def _require_windows_dpapi() -> Tuple[Any, Any, Any]:
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        raise RuntimeError("Windows DPAPI is required for local-kit secret storage.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    return crypt32, kernel32, crypt32


def _make_blob(raw: bytes) -> Tuple[_DATA_BLOB, Any]:
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def dpapi_protect(raw: bytes) -> bytes:
    """Encrypt bytes using the current Windows user's DPAPI credentials."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("Secret bytes must be non-empty.")
    crypt32, kernel32, _ = _require_windows_dpapi()
    in_blob, _in_buf = _make_blob(bytes(raw))
    ent_blob, _ent_buf = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "local-kit:gemini",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError(f"CryptProtectData failed with Win32 error {ctypes.GetLastError()}.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(cipher: bytes) -> bytes:
    """Decrypt DPAPI bytes protected by the current Windows user."""
    if not isinstance(cipher, (bytes, bytearray)) or not cipher:
        raise ValueError("Encrypted secret bytes must be non-empty.")
    crypt32, kernel32, _ = _require_windows_dpapi()
    in_blob, _in_buf = _make_blob(bytes(cipher))
    ent_blob, _ent_buf = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError(f"CryptUnprotectData failed with Win32 error {ctypes.GetLastError()}.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _read_meta(meta_path: pathlib.Path) -> Dict[str, Any]:
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def store_gemini_key(
    api_key: str,
    *,
    tier: str,
    store_dir: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    """Encrypt and store Gemini API key via Windows DPAPI; return non-secret metadata only."""
    clean_tier = str(tier or "").strip().lower()
    if clean_tier not in ("paid", "free"):
        raise ValueError(f"tier must be 'paid' or 'free', got {tier!r}")
    clean_key = str(api_key or "").strip()
    if not clean_key or len(clean_key) < _MIN_KEY_LEN or any(ch.isspace() for ch in clean_key):
        raise ValueError("Invalid API key format (must be >= 20 chars with no whitespace).")

    dpapi_path, meta_path = _secret_paths(store_dir)
    dpapi_path.parent.mkdir(parents=True, exist_ok=True)
    protected = dpapi_protect(clean_key.encode("utf-8"))
    dpapi_path.write_bytes(protected)

    meta = {
        "provider": "gemini",
        "tier": clean_tier,
        "last4": clean_key[-4:],
        "sha256_prefix": hashlib.sha256(clean_key.encode("utf-8")).hexdigest()[:12],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"ok": True, "configured": True, "path": str(dpapi_path), **meta}


def load_gemini_key(*, store_dir: Optional[pathlib.Path] = None) -> Tuple[str, Dict[str, Any]]:
    """Load Gemini API key strictly from DPAPI storage (never from environment variables)."""
    dpapi_path, meta_path = _secret_paths(store_dir)
    if not dpapi_path.is_file():
        raise FileNotFoundError(
            "Gemini DPAPI key not configured. Run `lk key set gemini --tier paid` (or `free`) in an interactive terminal."
        )
    cipher = dpapi_path.read_bytes()
    secret = dpapi_unprotect(cipher).decode("utf-8").strip()
    if not secret:
        raise RuntimeError("Decrypted Gemini DPAPI key is empty.")
    meta = _read_meta(meta_path)
    tier = str(meta.get("tier") or "").strip().lower()
    if tier not in ("paid", "free"):
        # Fail closed when tier metadata is missing or corrupted.
        tier = "free"
    normalized_meta = {
        "provider": "gemini",
        "tier": tier,
        "last4": meta.get("last4") or secret[-4:],
        "sha256_prefix": meta.get("sha256_prefix") or hashlib.sha256(secret.encode("utf-8")).hexdigest()[:12],
        "updated_at": meta.get("updated_at"),
    }
    return secret, normalized_meta


def get_gemini_key_status(*, store_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    """Return key metadata without decrypting DPAPI storage."""
    dpapi_path, meta_path = _secret_paths(store_dir)
    configured = dpapi_path.is_file() and dpapi_path.stat().st_size > 0
    meta = _read_meta(meta_path)
    tier = str(meta.get("tier") or "").strip().lower()
    if tier not in ("paid", "free"):
        tier = "free" if configured else None
    return {
        "ok": True,
        "provider": "gemini",
        "configured": configured,
        "storage": "windows_dpapi",
        "tier": tier,
        "last4": meta.get("last4") if configured else None,
        "sha256_prefix": meta.get("sha256_prefix") if configured else None,
        "updated_at": meta.get("updated_at") if configured else None,
        "path": str(dpapi_path),
    }


def delete_gemini_key(*, store_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    """Overwrite and delete stored DPAPI key and metadata."""
    dpapi_path, meta_path = _secret_paths(store_dir)
    deleted = False
    if dpapi_path.is_file():
        size = dpapi_path.stat().st_size
        if size > 0:
            dpapi_path.write_bytes(b"\x00" * size)
        dpapi_path.unlink()
        deleted = True
    if meta_path.is_file():
        meta_path.unlink()
        deleted = True
    return {"ok": True, "provider": "gemini", "deleted": deleted, "path": str(dpapi_path)}


def scrub_secret(text: str, secret: Optional[str] = None) -> str:
    """Ensure raw API key literals and PII/secrets never appear in logs or errors."""
    out = str(text or "")
    if secret:
        out = out.replace(secret, "[REDACTED:SECRET]")
    cleaned, _ = redact_text(out)
    return cleaned
