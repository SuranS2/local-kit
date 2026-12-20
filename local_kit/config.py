"""Configuration, loopback validation, sensitivity classification, and secret/PII redaction."""

from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

REDACTION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("PEM_PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("JWT_TOKEN", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("BEARER_TOKEN", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{12,}=*")),
    ("INLINE_SECRET", re.compile(r"(?i)\b(?:api[_-]?key|secret|password|passwd|access[_-]?token)\s*[:=]\s*['\"]?[^\s'\",;]{6,}")),
    ("KR_RRN", re.compile(r"\b\d{6}[- ]?[1-4]\d{6}\b")),
    ("KR_PHONE", re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b")),
    ("EMAIL_ADDRESS", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
]


def validate_loopback_url(url: str, field_name: str = "url") -> str:
    """Strictly require loopback hosts so local payloads never leave this machine."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"{field_name} must use http or https, got {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"{field_name} must target loopback ({sorted(LOOPBACK_HOSTS)}), got {host!r}")
    return url


def redact_text(text: str) -> Tuple[str, List[str]]:
    """Deterministically redact credentials and PII from text."""
    if not text:
        return text, []
    applied: List[str] = []
    out = text
    for name, pattern in REDACTION_PATTERNS:
        if pattern.search(out):
            out = pattern.sub(f"[REDACTED:{name}]", out)
            applied.append(name)
    return out, applied


@dataclass
class TrackConfig:
    name: str
    backend: str  # "ollama" | "llama_server" | "openai"
    base_url: str
    model: str
    num_ctx: int = 114688
    vision_supported: bool = True
    mmproj_cpu_only: bool = False
    default_think: bool = False
    min_p: float = 0.05
    logit_bias: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        validate_loopback_url(self.base_url, f"tracks.{self.name}.base_url")
        if self.backend not in ("ollama", "llama_server", "openai"):
            raise ValueError(f"Unsupported backend {self.backend!r}")


@dataclass
class CpuRagConfig:
    embed_url: str = "http://127.0.0.1:11434/api/embed"
    embed_model: str = "qwen3-embedding:0.6b"
    num_gpu: int = 0
    chunk_lines: int = 60
    overlap_lines: int = 12
    db_path: pathlib.Path = field(default_factory=lambda: PROJECT_ROOT / ".lk_state" / "rag_index.sqlite")

    def __post_init__(self) -> None:
        validate_loopback_url(self.embed_url, "cpu_rag.embed_url")
        if self.num_gpu != 0:
            raise ValueError("cpu_rag.num_gpu MUST be 0 so 4060 VRAM usage remains 0 MB.")
        self.db_path = pathlib.Path(self.db_path)


@dataclass
class VisionConfig:
    max_dim: int = 1024
    jpeg_quality: int = 80
    max_images_in_context: int = 1
    screenshot_dir: pathlib.Path = field(default_factory=lambda: PROJECT_ROOT / ".lk_state" / "screenshots")

    def __post_init__(self) -> None:
        self.screenshot_dir = pathlib.Path(self.screenshot_dir)


@dataclass
class DecisionConfig:
    model: str = "gemini-decision-2"
    endpoint: str = "https://generativelanguage.googleapis.com/v1beta/decisions"
    daily_limit: int = 200
    max_input_chars: int = 200_000
    max_images: int = 1
    max_image_bytes: int = 10 * 1024 * 1024
    timeout_sec: int = 30
    usage_path: pathlib.Path = field(default_factory=lambda: PROJECT_ROOT / ".lk_state" / "decision_usage.json")

    def __post_init__(self) -> None:
        parsed = urlparse(self.endpoint)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"decision.endpoint must use https, got {self.endpoint!r}")
        self.usage_path = pathlib.Path(self.usage_path)
        self.daily_limit = max(1, int(self.daily_limit))
        self.max_input_chars = max(1000, int(self.max_input_chars))
        self.max_images = max(1, int(self.max_images))
        self.max_image_bytes = max(1024, int(self.max_image_bytes))
        self.timeout_sec = max(1, int(self.timeout_sec))


@dataclass
class LocalKitConfig:
    active_track: str
    tracks: Dict[str, TrackConfig]
    cpu_rag: CpuRagConfig
    vision: VisionConfig
    decision: DecisionConfig = field(default_factory=DecisionConfig)
    agent_handoff_language: str = "en"
    sensitive_extensions: List[str] = field(default_factory=list)
    sensitive_path_keywords: List[str] = field(default_factory=list)
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH

    def current_track(self, override: Optional[str] = None) -> TrackConfig:
        key = (override or self.active_track).strip()
        aliases = {
            "2.65": "basalt-2.65",
            "265": "basalt-2.65",
            "basalt": "basalt-2.65",
            "default": "basalt-2.65",
            "4b": "magnitude-4b" if "magnitude-4b" in self.tracks else "track-a-4b",
            "a": "magnitude-4b" if "magnitude-4b" in self.tracks else "track-a-4b",
            "fast": "magnitude-4b" if "magnitude-4b" in self.tracks else "track-a-4b",
            "magnitude": "magnitude-4b" if "magnitude-4b" in self.tracks else "track-a-4b",
            "b": "track-b-bonsai27b",
            "bonsai": "track-b-bonsai27b",
            "27b": "track-b-bonsai27b",
        }
        key = aliases.get(key.lower(), key)
        if key not in self.tracks:
            raise ValueError(f"Unknown track {key!r}; available: {sorted(self.tracks.keys())}")
        return self.tracks[key]

    def is_sensitive_path(self, path_str: str) -> Tuple[bool, List[str]]:
        p = pathlib.Path(path_str)
        low = str(p).lower().replace("\\", "/")
        name_low = p.name.lower()
        reasons: List[str] = []
        if name_low == ".env" or name_low.startswith(".env.") or p.suffix.lower() in self.sensitive_extensions:
            reasons.append(f"sensitive_extension:{p.suffix.lower() or name_low}")
        for kw in self.sensitive_path_keywords:
            if kw in low:
                reasons.append(f"sensitive_path:{kw}")
                break
        return bool(reasons), reasons

    def is_sensitive_text(self, text: str) -> Tuple[bool, List[str]]:
        _, matched = redact_text(text)
        return bool(matched), [f"secret_or_pii:{m}" for m in matched]

    def set_active_track(self, track_key: str) -> TrackConfig:
        tr = self.current_track(track_key)
        self.active_track = tr.name
        if self.config_path.exists():
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            raw["active_track"] = tr.name
            self.config_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return tr

    @classmethod
    def load(cls, path: Optional[str | pathlib.Path] = None) -> "LocalKitConfig":
        cfg_path = pathlib.Path(path) if path else DEFAULT_CONFIG_PATH
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        base_dir = cfg_path.parent

        raw_tracks = data.get("tracks") or {
            "track-a-4b": {
                "backend": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "model": "qwen4b-agent",
                "num_ctx": 65536,
                "vision_supported": True,
                "default_think": False,
            },
            "track-b-bonsai27b": {
                "backend": "llama_server",
                "base_url": "http://127.0.0.1:8080/v1",
                "model": "bonsai-2.5-27b",
                "num_ctx": 16384,
                "vision_supported": True,
                "mmproj_cpu_only": True,
                "default_think": False,
            },
        }
        tracks = {
            name: TrackConfig(name=name, **tdict)
            for name, tdict in raw_tracks.items()
        }

        rag_data = dict(data.get("cpu_rag") or {})
        raw_db = rag_data.get("db_path", ".lk_state/rag_index.sqlite")
        db_path = pathlib.Path(raw_db)
        if not db_path.is_absolute():
            db_path = base_dir / db_path
        rag_data["db_path"] = db_path
        cpu_rag = CpuRagConfig(**rag_data)

        vis_data = dict(data.get("vision") or {})
        raw_ss = vis_data.get("screenshot_dir", ".lk_state/screenshots")
        ss_dir = pathlib.Path(raw_ss)
        if not ss_dir.is_absolute():
            ss_dir = base_dir / ss_dir
        vis_data["screenshot_dir"] = ss_dir
        vision = VisionConfig(**vis_data)

        dec_data = dict(data.get("decision") or {})
        raw_usage = dec_data.get("usage_path", ".lk_state/decision_usage.json")
        usage_path = pathlib.Path(raw_usage)
        if not usage_path.is_absolute():
            usage_path = base_dir / usage_path
        dec_data["usage_path"] = usage_path
        decision = DecisionConfig(**dec_data)

        sens_exts = {e.lower() for e in data.get("sensitive_extensions", [])}
        sens_exts.add(".dpapi")

        return cls(
            active_track=str(data.get("active_track", "track-a-4b")),
            tracks=tracks,
            cpu_rag=cpu_rag,
            vision=vision,
            decision=decision,
            agent_handoff_language=str(data.get("agent_handoff_language", "en")),
            sensitive_extensions=sorted(sens_exts),
            sensitive_path_keywords=[k.lower() for k in data.get("sensitive_path_keywords", [])],
            config_path=cfg_path,
        )
